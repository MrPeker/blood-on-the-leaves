"""Run generated HTTPS applications with a PostgreSQL 15 physical standby."""

import json
import secrets
import ssl
import subprocess
import tempfile
import time
from contextlib import contextmanager
from http.client import HTTPSConnection
from pathlib import Path
from urllib.parse import urlencode

from integration import CLI, ENV, png_size, sample_png
from libpq import GATEWAY, local_port, monitor, psql, service
from postgres import cluster

import examples


def caught_up(writer, replica):
    target = psql(writer, "SELECT pg_current_wal_flush_lsn()")
    for _ in range(150):
        if (
            psql(replica, f"SELECT pg_last_wal_replay_lsn() >= '{target}'::pg_lsn")
            == "t"
        ):
            return
        time.sleep(0.03)
    raise TimeoutError("standby did not replay the test writes")


@contextmanager
def standby(base, databases, *, additional=()):
    primary = {**ENV, **databases["journal"]}
    password = secrets.token_urlsafe(24)
    subprocess.run(
        ["psql", "-XAtw", "-v", "ON_ERROR_STOP=1"],
        input=f"CREATE USER leaf_reader PASSWORD '{password}';\n",
        text=True,
        env=primary,
        check=True,
        capture_output=True,
        timeout=10,
    )
    for name, database in (("journal", "journal"), ("board", "board"), *additional):
        tables = ["leaves_revision", "leaves_streams", "leaves_cache"]
        for model in (base / name / "app/models").glob("*.blood"):
            tables.extend([model.stem, "leaves_files_" + model.stem])
        tables.append(
            "leaves_live_comments" if name == "journal" else "leaves_live_tasks"
        )
        env = {**ENV, **databases[database]}
        psql(
            env,
            "GRANT EXECUTE ON FUNCTION pg_catalog.pg_control_system() TO leaf_reader",
        )
        psql(env, "GRANT SELECT ON " + ",".join(tables) + " TO leaf_reader")
    data = base / "standby"
    port = str(local_port())
    secret = Path(primary["PGPASSFILE"])
    row = secret.read_text()
    with secret.open("a") as stream:
        stream.write(row.replace(primary["PGPORT"], port, 1))
        for number in [port, primary["PGPORT"]]:
            stream.write(f"*:{number}:*:leaf_reader:{password}\n")
    subprocess.run(
        ["pg_basebackup", "-D", data, "--checkpoint=fast", "-R", "-w"],
        env=primary,
        check=True,
        timeout=60,
    )
    replica = {**primary, "PGPORT": port}
    settings = {
        "LEAVES_REPLICA_HOST": "localhost",
        "LEAVES_REPLICA_HOSTADDR": "127.0.0.1",
        "LEAVES_REPLICA_PORT": port,
        "LEAVES_REPLICA_USER": "leaf_reader",
    }
    control = ["pg_ctl", "-D", data, "-w"]
    start = [
        *control,
        "-l",
        base / "reader.log",
        "-o",
        f"-h 127.0.0.1 -p {port} -c unix_socket_directories= -c ssl=on",
        "start",
    ]
    stop = [*control, "-m", "fast", "stop"]

    def switch(running):
        subprocess.run(start if running else stop, check=True, timeout=60, env=primary)

    switch(True)
    try:
        assert psql(replica, "SELECT pg_is_in_recovery()") == "t"
        caught_up(primary, replica)
        yield settings, replica, switch
    finally:
        if (data / "postmaster.pid").exists():
            switch(False)


def verify(base, databases, settings, replica, switch, name):
    app = base / name
    journal = name == "journal"
    parent, child, page, field, seed = (
        ("posts", "comments", "/read", "title", "The first frost")
        if journal
        else ("projects", "tasks", "/board", "name", "Field guide")
    )
    path = f"/{parent}"
    password = secrets.token_urlsafe(24)
    key = base / f"{name}.key"
    key.write_text(secrets.token_hex(32))
    key.chmod(0o600)
    users = base / f"{name}.users"
    with users.open("wb") as out:
        for role in ["editor", "reader"]:
            subprocess.run(
                [GATEWAY, "user", role, role],
                input=password + "\n",
                text=True,
                stdout=out,
                check=True,
                env=ENV,
            )
    users.chmod(0o600)
    port, backend, stats = local_port(), local_port(), local_port()
    while len({port, backend, stats}) < 3:
        backend, stats = local_port(), local_port()
    cert = Path(databases[name]["PGSSLROOTCERT"])
    ctx = ssl.create_default_context(cafile=cert)
    origin = f"https://localhost:{port}"
    primary = {**ENV, **databases[name]}
    secondary = {**replica, "PGDATABASE": name}
    config = {
        **primary,
        **settings,
        "LEAVES_ENV": "production",
        "LEAVES_DB_POOL": "1",
        "LEAVES_TIME_ZONES": "America/New_York,Asia/Kathmandu",
        "LEAVES_GATE_FILE": str(key),
        "LEAVES_USERS": str(users),
        "LEAVES_CERT": str(cert),
        "LEAVES_KEY": str(cert.with_suffix(".key")),
        "LEAVES_ORIGIN": origin,
        "LEAVES_LISTEN": f"127.0.0.1:{port}",
        "PORT": str(backend),
        "LEAVES_MONITOR_PORT": str(stats),
        "LEAVES_ACCESS_LOG": "json",
        "LEAVES_SESSION_STORE": "database",
    }

    def run(task="db:replica:check", ok=True, cli=False, **changes):
        result = subprocess.run(
            [CLI if cli else "./app-server", task],
            cwd=app,
            check=False,
            capture_output=True,
            text=True,
            env={**config, **changes},
            timeout=60,
        )
        assert (result.returncode == 0) == ok, (task, result.stderr)
        if ok and task == "db:replica:check":
            assert "standby read checks passed" in result.stdout
        return result.stderr

    def call(method, path, status, cookie="", data=None, html=False):
        client = HTTPSConnection("localhost", port, timeout=10, context=ctx)
        try:
            login = method == "POST" and path == "/session"
            form = login or (path == "/_leaves/time-zone" and method == "POST")
            mime = "application/x-www-form-urlencoded" if form else "application/json"
            if method == "PUT" and path.endswith("/attachment"):
                mime, body = "application/octet-stream", data
            else:
                body = urlencode(data) if form else json.dumps(data) if data else None
            client.request(
                method,
                path,
                body,
                {
                    "Content-Type": mime,
                    "Origin": origin,
                    "Cookie": cookie,
                    "Accept": "text/html" if html else "application/json",
                    "X-Leaves-Read-Source": "replica",
                },
            )
            res = client.getresponse()
            raw = res.read()
            assert res.getheader("X-Leaves-Read-Source") is None
            if isinstance(status, tuple):
                assert res.status in status, (method, path, res.status)
                return res.status
            assert res.status == status, (method, path, res.status, raw[:120])
            if login:
                return res.getheader("Set-Cookie").split(";")[0]
            if html:
                return raw.decode()
            if path.partition("?")[0].endswith("/attachment"):
                return raw
            return json.loads(raw) if raw and status < 300 else None
        finally:
            client.close()

    def count(source):
        prefix = f'leaves_database_reads_total{{source="{source}"}} '
        return int(monitor(stats, "/metrics").split(prefix)[1].splitlines()[0])

    def check_read(path, source="replica", html=False):
        before = count(source)
        # Concurrent workers can advance WAL while the test runs. Require an
        # actual replica dispatch for every eligible route. During a forced
        # outage or pause, assert the first request immediately uses the writer.
        for _ in range(12 if source == "replica" else 1):
            result = call("GET", path, 200, reader, html=html)
            if count(source) == before + 1:
                return result
            time.sleep(0.05)
        raise AssertionError((path, source, count("lag"), count("unavailable")))

    run(cli=True)
    if journal:
        for invalid in [
            {"LEAVES_REPLICA_PORT": "0"},
            {"LEAVES_REPLICA_HOSTADDR": ""},
            {"LEAVES_REPLICA_USER": config["PGUSER"]},
            {"LEAVES_REPLICA_HOST": "a,b"},
            {"LEAVES_REPLICA_HOST": "wrong.example"},
            {"LEAVES_REPLICA_PORT": primary["PGPORT"]},
        ]:
            run(ok=False, **invalid)
        run("server", ok=False, LEAVES_REPLICA_PORT=primary["PGPORT"])
        run("db:verify", LEAVES_REPLICA_PORT="0")
        psql(primary, "REVOKE SELECT ON comments FROM leaf_reader")
        caught_up(primary, secondary)
        run(ok=False)
        psql(primary, "GRANT SELECT ON comments TO leaf_reader")
        caught_up(primary, secondary)
        run()
    log = base / f"{name}.log"
    with (
        log.open("w") as output,
        service(app, config, call, stderr=output, jobs=not journal),
    ):
        reader, editor = [
            call("POST", "/session", 303, data={"user": role, "password": password})
            for role in ("reader", "editor")
        ]
        caught_up(primary, secondary)
        assert (
            psql(
                secondary,
                """SELECT count(*) FROM pg_stat_activity JOIN pg_stat_ssl USING(pid)
            WHERE datname=current_database() AND application_name='leaves-reader' AND ssl
            AND usename='leaf_reader'""",
            )
            == "1"
        )
        assert count("replica") == 0
        call("GET", "/up", 200, reader)
        call("GET", "/_leaves/channels", 200, reader)
        call("POST", path, 403, reader, {field: "Denied"})
        assert count("replica") == 0
        settings_url = "/_leaves/time-zone"
        assert call("GET", settings_url, 200, reader)["time_zone"] == ""
        call("POST", settings_url, 303, reader, {"time_zone": "America/New_York"})
        call("POST", settings_url, 303, editor, {"time_zone": "Asia/Kathmandu"})
        assert call("GET", settings_url, 200, reader)["time_zone"] == "America/New_York"
        assert call("GET", settings_url, 200, editor)["time_zone"] == "Asia/Kathmandu"
        assert count("replica") == 0
        assert (
            psql(
                secondary,
                "SELECT has_table_privilege('leaf_reader','leaves_time_zones','SELECT')",
            )
            == "f"
        )
        caught_up(primary, secondary)
        assert "21:15:30 UTC-05:00" in check_read(page, html=True)
        assert "08:00:30 UTC+05:45" in call("GET", page, 200, editor, html=True)
        assert seed in check_read(page, html=True)
        assert seed in [item[field] for item in check_read(path)]
        assert seed in [item["title"] for item in check_read("/review")]
        assert check_read(f"/review/{parent}/1/{child}")
        (daily,) = check_read("/spending?min=1234.50&max=1234.50")
        assert daily["stats"]["sum"] == "123450"
        assert "1,234.50" in check_read("/spending", html=True)
        table, day, amount = (
            ("visits", "visited_on", "cost")
            if journal
            else ("expenses", "spent_on", "amount")
        )
        totals = f"{path}/1/{table}?group={day}&stats={amount}&sort=_sum"
        assert check_read(totals + "&min_sum=123450") == [daily]
        assert check_read(totals + "&max_sum=123449") == []
        logs, category, metric, report = (
            ("outings", "trail", "distance", "/outing-totals")
            if journal
            else ("shifts", "activity", "cost", "/shift-totals")
        )
        (row,) = check_read(report + "?min=60")
        assert row["stats"]["sum"] == ("5.375" if journal else "5375")
        assert check_read(
            f"{path}/1/{logs}?group={category}&stats={metric}&min_sum%5Bminutes%5D=60"
        ) == [row]
        assert "<form" in check_read(path + "/1/edit", html=True)
        batch = check_read(path + "?batch=1")
        assert [row["id"] for row in batch["records"]] == [1]
        assert "data-live=" in check_read(f"/{child}/1", html=True)
        attachment = path + "/1/attachment"
        call("PUT", attachment, 204, editor, b"\x00file\xff")
        caught_up(primary, secondary)
        assert check_read(attachment) == b"\x00file\xff"
        picture = sample_png(900, 600)
        call("PUT", attachment, 204, editor, picture)
        caught_up(primary, secondary)
        assert png_size(check_read(attachment + "?variant=preview")) == (540, 360)
        assert png_size(check_read(attachment + "?variant=thumb")) == (160, 107)
        assert check_read(attachment) == picture
        # A reader permission error after dispatch must never retry as the writer.
        psql(primary, f"REVOKE SELECT ON {parent} FROM leaf_reader")
        caught_up(primary, secondary)
        # Reading only the IDs must work without access to titles or bodies.
        psql(primary, f"GRANT SELECT(id) ON {parent} TO leaf_reader")
        caught_up(primary, secondary)
        ids = check_read(path + "?result=ids")
        assert ids and ids[0] == 1
        assert check_read(path + "?pluck=id") == ids
        assert check_read(path + "?pick=id") == 1
        # Allow real fallback while unrelated commits are still in transit.
        before = count("replica")
        for _ in range(12):
            status = call("GET", path, (200, 500), reader)
            if count("replica") > before:
                assert status == 500
                break
            assert status == 200
            time.sleep(0.05)
        else:
            raise AssertionError("no read reached the restricted role")
        psql(primary, f"REVOKE SELECT(id) ON {parent} FROM leaf_reader")
        psql(primary, f"GRANT SELECT ON {parent} TO leaf_reader")
        caught_up(primary, secondary)
        check_read(path)
        psql(secondary, "SELECT pg_wal_replay_pause()")
        for _ in range(50):
            if psql(secondary, "SELECT pg_get_wal_replay_pause_state()") == "paused":
                break
            time.sleep(0.05)
        else:
            raise AssertionError("standby did not pause")
        data = {field: "Saved during delay"}
        if journal:
            data["body"] = "New body"
        saved = call("POST", path, 201, editor, data)
        member = f"{path}/{saved['id']}"
        assert (
            psql(secondary, f"SELECT count(*) FROM {parent} WHERE id={saved['id']}")
            == "0"
        )
        assert check_read(member, "lag") == saved
        assert check_read(path + "?result=last", "lag") == saved
        assert call("GET", member, 200, editor) == saved
        assert "behind" in run(ok=False)
        changed = call("PATCH", member, 200, editor, {field: "Changed during delay"})
        assert check_read(member, "lag") == changed
        call("DELETE", "/session", 204, reader)
        call("GET", member, 401, reader)
        reader = editor
        psql(secondary, "SELECT pg_wal_replay_resume()")
        caught_up(primary, secondary)
        assert check_read(member) == changed
        switch(False)
        try:
            assert check_read(member, "unavailable") == changed
            call("DELETE", member, 204, editor)
            call("GET", member, 404, reader)
            monitor(stats, "/ready")
        finally:
            switch(True)
        caught_up(primary, secondary)
        assert changed not in check_read(path)
        call("GET", member, 404, reader)
        run()
    # Cross-check the gateway counter against table scans on the standby.
    for _ in range(20):
        if (
            int(
                psql(
                    secondary,
                    f"SELECT seq_scan+coalesce(idx_scan,0) FROM pg_stat_user_tables WHERE relname='{parent}'",
                )
            )
            > 0
        ):
            break
        time.sleep(0.1)
    else:
        raise AssertionError("no parent table scans on the standby")
    events = [
        json.loads(line)
        for line in log.read_text().splitlines()
        if line.startswith("{")
    ]
    assert {e["read_source"] for e in events if "read_source" in e} == {
        "replica",
        "lag",
        "unavailable",
    }
    assert all(e["method"] == "GET" for e in events if "read_source" in e)
    assert not any(
        e.get("read_source")
        for e in events
        if e["route"] in ("/up", "/_leaves/channels")
    )
    assert password not in log.read_text()
    print(
        f"{name} HTTPS replica reads, lag, session revocation, fallback and recovery passed"
    )


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        with cluster(base, native=True) as dbs:
            examples.build(base, dbs)
            with standby(base, dbs) as options:
                for name in ("journal", "board"):
                    verify(base, dbs, *options, name)

"""Run two HTTPS origins against separate databases in one PostgreSQL cluster."""

import json
import secrets
import ssl
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPSConnection
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from integration import ENV, request, server
from libpq import GATEWAY, local_port, monitor, psql, service
from postgres import cluster
from replica import caught_up, standby

import examples

HOSTS = ("north.localhost", "south.localhost")
PAIRS = (("journal", "blog"), ("board", "gateway"))


def shard_env(databases, pair):
    env = databases[pair[0]].copy()
    del env["PGDATABASE"]
    env["LEAVES_SHARDS"] = ",".join(f"{host}={db}" for host, db in zip(HOSTS, pair))
    return env


def task(app, env, *args, ok=True, stdin=""):
    result = subprocess.run(
        ["./app-server", *args],
        cwd=app,
        env={**ENV, **env},
        input=stdin,
        check=False,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert (result.returncode == 0) == ok, (args, result.stderr)
    return result.stdout if ok else result.stderr


def prepare(base, databases, pair):
    app = base / pair[0]
    opts = shard_env(databases, pair)
    first, second = HOSTS
    for changes in (
        {},
        {"LEAVES_SHARD": "unknown"},
        {"PGDATABASE": pair[0], "LEAVES_SHARD": first},
        {"LEAVES_SHARD": first, "LEAVES_SHARDS": f"{first}=blog,{second}=blog"},
        {"LEAVES_SHARD": first, "LEAVES_SHARDS": f"{first}=blog,{first}=restore"},
        {"LEAVES_SHARD": first, "LEAVES_SHARDS": f"{first}=blog,other=bad/name"},
    ):
        assert "LEAVES_SHARD" in task(app, {**opts, **changes}, "db:migrate", ok=False)
    assert "LEAVES_SHARD" in task(
        app, {**databases[pair[0]], "LEAVES_SHARD": first}, "db:verify", ok=False
    )
    assert "LEAVES_SHARD" in task(
        app, {**opts, "LEAVES_SHARD": second}, "server", ok=False
    )
    south = {**opts, "LEAVES_SHARD": second}
    task(app, south, "db:verify", ok=False)
    task(app, south, "db:migrate")
    task(app, south, "db:seed")
    journal = pair[0] == "journal"
    path, field = ("/posts/1", "title") if journal else ("/projects/1", "name")
    for host, name in zip(HOSTS, pair):
        env = {**opts, "LEAVES_SHARD": host}
        task(app, env, "db:verify")
        assert (
            name
            in task(app, env, "dbconsole", stdin="SELECT current_database();\n").split()
        )
        task(app, env, "db:schema:dump")
        assert (
            "CREATE TABLE public." + path.split("/")[1] + " "
            in (app / f"db/schema-{host}.sql").read_text()
        )
    assert not (app / "db/schema.sql").exists()
    with server(app, **opts, LEAVES_DB_POOL="1") as port:
        request(port, "GET", path, 421, **{"X-Leaves-Host": first})
        request(port, "GET", path, 421, Host="other.localhost")
        for host in HOSTS:
            row = request(port, "PATCH", path, 200, {field: host}, Host=host)
            assert row[field] == host
        assert (
            request(
                port,
                "GET",
                path,
                200,
                Host=first.upper() + ".:3000",
                **{"X-Leaves-Host": second},
            )[field]
            == first
        )
        assert (
            psql(
                {**ENV, **databases[pair[0]]},
                "SELECT pg_terminate_backend(pid,1000) FROM pg_stat_activity WHERE datname=current_database() AND application_name='leaves'",
            )
            == "t"
        )
        request(port, "GET", path, 503, Host=first)
        for host in reversed(HOSTS):
            assert request(port, "GET", path, 200, Host=host)[field] == host
    print(f"{pair[0]} targeted tasks, host selection and reconnect passed")


def secret(path):
    path.write_text(secrets.token_hex(32))
    path.chmod(0o600)
    return str(path)


def gateways(base, name, options):
    app = base / name
    cert, key = base / "gateway.crt", base / "gateway.key"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-noenc",
            "-days",
            "1",
            "-subj",
            "/CN=localhost",
            "-addext",
            "subjectAltName=DNS:localhost,DNS:north.localhost,DNS:south.localhost",
            "-keyout",
            key,
            "-out",
            cert,
        ],
        check=True,
        capture_output=True,
        env=ENV,
    )
    key.chmod(0o600)
    ports = set()
    while len(ports) < 5:
        ports.add(local_port())
    env = {
        **ENV,
        **options,
        "LEAVES_ENV": "production",
        "LEAVES_SESSION_STORE": "database",
        "LEAVES_DB_POOL": "2",
        "LEAVES_GATE_FILE": secret(base / "gate"),
        "PORT": str(ports.pop()),
        "LEAVES_ORIGIN": "https://ignored.localhost",
        "LEAVES_USERS": "/absent",
    }
    profiles = []
    passwords = {}
    for host in HOSTS:
        port = ports.pop()
        users = base / f"{host}.users"
        passwords[host] = secrets.token_urlsafe(24)
        with users.open("wb") as output:
            for role in ("reader", "editor"):
                subprocess.run(
                    [GATEWAY, "user", role, role],
                    input=passwords[host] + "\n",
                    text=True,
                    stdout=output,
                    env=ENV,
                    check=True,
                )
        users.chmod(0o600)
        profiles.append(
            {
                "LEAVES_ORIGIN": f"https://{host}:{port}",
                "LEAVES_LISTEN": f"127.0.0.1:{port}",
                "LEAVES_USERS": str(users),
                "LEAVES_CERT": str(cert),
                "LEAVES_KEY": str(key),
                "LEAVES_MONITOR_PORT": str(ports.pop()),
                "LEAVES_MAILBOX_KEY_FILE": secret(base / f"{host}.mail"),
                "LEAVES_MAILBOX_DOMAIN": "inbox.example.invalid",
                "LEAVES_MAILBOX_SENDERS": "ada@example.invalid",
                "LEAVES_MAILBOX_RECEIPTS": "1" if host == HOSTS[0] else "0",
            }
        )
    manifest = base / "gateways.json"
    manifest.write_text(json.dumps(profiles))
    return app, env, profiles, manifest, passwords


def verify_service(base, name, options, connections):
    app, env, profiles, manifest, passwords = gateways(base, name, options)
    journal = name == "journal"
    zones = ("Asia/Kathmandu", "America/New_York")
    env["LEAVES_TIME_ZONES"] = ",".join(zones)
    menu = "/_leaves/time-zone"
    path, field, child, content = (
        ("/posts", "title", "comments", "body")
        if journal
        else ("/projects", "name", "tasks", "title")
    )
    first, second = profiles
    for invalid in (
        [first],
        [first, {**second, "LEAVES_ORIGIN": first["LEAVES_ORIGIN"]}],
        [first, {**second, "PGDATABASE": "restore"}],
    ):
        manifest.write_text(json.dumps(invalid))
        result = subprocess.run(
            [
                sys.executable,
                "scripts/serve.py",
                "--gateways",
                manifest,
                "--gateway",
                GATEWAY,
            ],
            check=False,
            cwd=app,
            env=env,
            capture_output=True,
            timeout=5,
        )
        assert result.returncode == 2 and b"error:" in result.stderr
    manifest.write_text(json.dumps(profiles))
    if journal:
        result = subprocess.run(
            [
                sys.executable,
                "scripts/serve.py",
                "--gateways",
                manifest,
                "--gateway",
                GATEWAY,
                "--worker-seconds",
                "1",
            ],
            check=False,
            cwd=app,
            env=env,
            capture_output=True,
            timeout=5,
        )
        assert result.returncode and b"jobs:status failed" in result.stderr
    for host in HOSTS:
        task(app, {**env, "LEAVES_SHARD": host}, "db:replica:check")
    ctx = ssl.create_default_context(cafile=first["LEAVES_CERT"])

    def call(i, method, url, status, cookie="", data=None, **headers):
        profile = profiles[i]
        origin = profile["LEAVES_ORIGIN"]
        authority = urlsplit(origin)
        client = HTTPSConnection("localhost", authority.port, timeout=10, context=ctx)
        try:
            login = method == "POST" and url == "/session"
            form = login or (method == "POST" and url == menu)
            if url == "/_leaves/relay":
                body = data
                default = {"Content-Type": "message/rfc822"}
            else:
                body = urlencode(data) if form else json.dumps(data) if data else None
                default = {
                    "Content-Type": "application/x-www-form-urlencoded"
                    if form
                    else "application/json",
                    "Origin": origin,
                    "Cookie": cookie,
                    "Accept": "application/json",
                }
            client.request(
                method,
                url,
                body,
                {
                    "Host": authority.netloc,
                    "X-Leaves-Host": HOSTS[1 - i],
                    **default,
                    **headers,
                },
            )
            response = client.getresponse()
            raw = response.read()
            assert response.status == status, (
                i,
                method,
                url,
                response.status,
                status,
                raw[:100],
            )
            if login and status == 303:
                return response.getheader("Set-Cookie").split(";")[0]
            return json.loads(raw) if raw and status < 300 else None
        finally:
            client.close()

    def ready(*args):
        for i in range(2):
            call(i, *args)

    def metrics(i):
        return monitor(int(profiles[i]["LEAVES_MONITOR_PORT"]), "/metrics")

    def reads(i, source):
        prefix = f'leaves_database_reads_total{{source="{source}"}} '
        return int(metrics(i).split(prefix)[1].splitlines()[0])

    def login(i, role):
        return call(
            i,
            "POST",
            "/session",
            303,
            data={"user": role, "password": passwords[HOSTS[i]]},
        )

    with service(app, env, ready, gateways=manifest, jobs=not journal):
        backend = int(env["PORT"])
        request(backend, "GET", path, 401, Host=HOSTS[0], **{"X-Leaves-Host": HOSTS[1]})
        request(
            backend,
            "GET",
            path,
            421,
            Host=HOSTS[0],
            Authorization="Gateway " + Path(env["LEAVES_GATE_FILE"]).read_text(),
        )
        call(0, "GET", path, 421, Host=urlsplit(second["LEAVES_ORIGIN"]).netloc)
        call(
            0,
            "POST",
            "/session",
            401,
            data={"user": "editor", "password": passwords[HOSTS[1]]},
        )
        editors = [login(i, "editor") for i in range(2)]
        readers = [login(i, "reader") for i in range(2)]
        for i in range(2):
            call(i, "GET", path, 401, editors[1 - i])
            call(i, "PATCH", path + "/1", 403, readers[i], {field: "Denied"})
            monitor(int(profiles[i]["LEAVES_MONITOR_PORT"]), "/ready")
            assert "leaves_queue_scrape_success 1" in metrics(i)
            assert call(i, "GET", path + "/1", 200, readers[i])[field] == HOSTS[i]

        for i in range(2):
            call(i, "POST", menu, 303, readers[i], {"time_zone": zones[i]})
            assert call(i, "GET", menu, 200, editors[i])["time_zone"] == ""
        for i, (writer, _) in enumerate(connections):
            assert call(i, "GET", menu, 200, readers[i])["time_zone"] == zones[i]
            assert psql(writer, "SELECT zone_name FROM leaves_time_zones") == zones[i]

        def create(i):
            data = {field: f"Saved {HOSTS[i]}"}
            if journal:
                data["body"] = "Shard test"
            return call(i, "POST", path, 201, editors[i], data)

        with ThreadPoolExecutor(max_workers=2) as clients:
            saved = list(clients.map(create, range(2)))
        assert saved[0]["id"] == saved[1]["id"]
        member = f"{path}/{saved[0]['id']}"
        for i in range(2):
            primary, replica = connections[i]
            caught_up(primary, replica)
            before = reads(i, "replica")
            for _ in range(30):
                assert call(i, "GET", member, 200, readers[i]) == saved[i]
                if reads(i, "replica") > before:
                    break
                time.sleep(0.05)
            else:
                raise AssertionError("No replica reads")
            assert (
                psql(
                    replica,
                    "SELECT count(*) FROM pg_stat_activity JOIN pg_stat_ssl USING(pid) WHERE datname=current_database() AND application_name='leaves-reader' AND ssl AND usename='leaf_reader'",
                )
                != "0"
            )
        logs, category, metric = (
            ("outings", "trail", "distance")
            if journal
            else ("shifts", "activity", "cost")
        )
        rows = []
        for i in range(2):
            data = {
                category: "Shared label",
                "minutes": 50 + 10 * i,
                metric: "3.5" if journal else 350,
            }
            rows.append(call(i, "POST", f"{path}/1/{logs}", 201, editors[i], data))
        query = f"{path}/1/{logs}?q=Shared&group={category}&stats={metric}&min_sum%5Bminutes%5D=60"
        for i, (primary, replica) in enumerate(connections):
            caught_up(primary, replica)
            selected = call(i, "GET", query, 200, readers[i])
            batch = f"{path}/1/{logs}?q=Shared&batch=1"
            assert call(i, "GET", batch, 200, readers[i]) == {
                "records": [rows[i]],
                "next": None,
            }
            projection = f"{path}/1/{logs}?q=Shared&pluck={category},minutes"
            assert call(i, "GET", projection, 200, readers[i]) == [
                ["Shared label", 50 + 10 * i]
            ]
            if i == 0:
                assert selected == []
            else:
                assert len(selected) == 1 and selected[0]["stats"]["count"] == 1
                assert selected[0]["stats"]["sum"] == ("3.500" if journal else "350")
            call(
                i,
                "DELETE",
                f"{path}/1/{logs}/{rows[i]['id']}?lock_version=0",
                204,
                editors[i],
            )
            caught_up(primary, replica)
        for i, (primary, replica) in enumerate(connections):
            psql(replica, "SELECT pg_wal_replay_pause()")
            try:
                for _ in range(50):
                    if (
                        psql(replica, "SELECT pg_get_wal_replay_pause_state()")
                        == "paused"
                    ):
                        break
                    time.sleep(0.05)
                else:
                    raise TimeoutError("standby replay did not pause")
                before = reads(i, "lag")
                label = f"During lag {HOSTS[i]}"
                call(i, "PATCH", member, 200, editors[i], {field: label})
                assert call(i, "GET", member, 200, readers[i])[field] == label
                assert reads(i, "lag") == before + 1
            finally:
                psql(replica, "SELECT pg_wal_replay_resume()")
            caught_up(primary, replica)
        for i in range(2):
            sender = profiles[i]["LEAVES_MAILBOX_SENDERS"]
            raw = (
                f"From: {sender}\r\nSubject: Letter {HOSTS[i]}\r\nMessage-ID: <same@example.invalid>\r\n\r\nLetter {HOSTS[i]}\r\n"
            ).encode()
            for index, status in ((1 - i, 401), (i, 202)):
                key = Path(profiles[index]["LEAVES_MAILBOX_KEY_FILE"]).read_text()
                call(
                    i,
                    "POST",
                    "/_leaves/relay",
                    status,
                    data=raw,
                    Authorization="Bearer " + key,
                    **{
                        "X-Leaves-Envelope-From": sender,
                        "X-Leaves-Envelope-To": f"{child}+1@inbox.example.invalid",
                    },
                )
        for i in range(2):
            for _ in range(80):
                rows = call(i, "GET", "/" + child, 200, editors[i])
                values = [
                    row[content].strip()
                    for row in rows
                    if row[content].startswith("Letter ")
                ]
                if values:
                    assert values == [f"Letter {HOSTS[i]}"]
                    break
                time.sleep(0.1)
            else:
                raise AssertionError("Mailbox worker did not deliver the letter")
            pending = task(app, {**env, "LEAVES_SHARD": HOSTS[i]}, "mail:status")
            assert pending.splitlines()[1:] == (["1 pending"] if i == 0 else [])
        if not journal:
            task(
                app,
                {**env, "LEAVES_SHARD": HOSTS[1]},
                "jobs:enqueue",
                "close_project",
                "1",
            )
            for _ in range(80):
                if all(x["done"] for x in call(1, "GET", "/tasks", 200, editors[1])):
                    break
                time.sleep(0.1)
            else:
                raise AssertionError("South worker did not close the project")
            assert any(not x["done"] for x in call(0, "GET", "/tasks", 200, editors[0]))
    task(app, {**env, "LEAVES_SHARD": HOSTS[1]}, "sessions:clear")
    for primary, replica in connections:
        caught_up(primary, replica)
    with service(app, env, ready, gateways=manifest, jobs=not journal):
        assert (
            call(0, "GET", member, 200, editors[0])[field] == "During lag " + HOSTS[0]
        )
        call(1, "GET", member, 401, editors[1])
        assert call(1, "GET", menu, 200, login(1, "reader"))["time_zone"] == zones[1]
        assert (
            call(1, "GET", member, 200, login(1, "reader"))[field]
            == "During lag " + HOSTS[1]
        )
    print(f"{name} HTTPS shards, sessions, writes, standby, mail and restart passed")


def verify(base, databases):
    for pair in PAIRS:
        prepare(base, databases, pair)
    with standby(base, databases, additional=PAIRS) as (settings, replica, _):
        for pair in PAIRS:
            options = {**shard_env(databases, pair), **settings}
            connections = [
                ({**ENV, **databases[db]}, {**replica, "PGDATABASE": db}) for db in pair
            ]
            verify_service(base, pair[0], options, connections)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        with cluster(base, native=True) as dbs:
            examples.build(base, dbs)
            verify(base, dbs)

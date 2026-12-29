"""Run the CLI, HTTP suite and both examples against an isolated PostgreSQL cluster."""

import secrets
import socket
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

from integration import (
    CLI,
    ENV,
    build_app,
    exercise,
    session_checks,
    verify_migration_commands,
)

import examples


@contextmanager
def cluster(root, native=False):
    # Never run migrations or seed scripts against a developer's configured server.
    env = {k: v for k, v in ENV.items() if not k.startswith("PG")}
    password = secrets.token_urlsafe(24)
    secret = root / "password"
    secret.write_text(password + "\n")
    secret.chmod(0o600)
    data = root / "data"
    subprocess.run(
        [
            "initdb",
            "-D",
            data,
            "-U",
            "leaves",
            "--pwfile",
            secret,
            "-A",
            "scram-sha-256",
            "--no-locale",
            "-E",
            "UTF8",
        ],
        env=env,
        check=True,
        stdout=subprocess.DEVNULL,
    )
    secret.unlink()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    tls = ""
    if native:
        cert = data / "server.crt"
        key = data / "server.key"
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
                "subjectAltName=DNS:localhost",
                "-keyout",
                key,
                "-out",
                cert,
            ],
            check=True,
            capture_output=True,
            env=env,
        )
        key.chmod(0o600)
        tls = " -c ssl=on"
        secret.write_text(f"*:{port}:*:leaves:{password}\n")
        secret.chmod(0o600)
    control = ["pg_ctl", "-D", data, "-w"]
    subprocess.run(
        [
            *control,
            "-l",
            root / "pg.log",
            "-o",
            f"-h 127.0.0.1 -p {port} -c unix_socket_directories={tls}",
            "start",
        ],
        env=env,
        check=True,
    )
    try:
        databases = {}
        names = ["blog", "journal", "board"]
        if native:
            names.extend(["gateway", "restore"])
        for name in names:
            subprocess.run(
                [
                    "createdb",
                    "-h",
                    "127.0.0.1",
                    "-p",
                    str(port),
                    "-U",
                    "leaves",
                    "--no-password",
                    name,
                ],
                env={**env, "PGPASSWORD": password},
                check=True,
            )
            if native:
                databases[name] = {
                    "LEAVES_ENV": "test",
                    "PGHOST": "localhost",
                    "PGHOSTADDR": "127.0.0.1",
                    "PGPORT": str(port),
                    "PGUSER": "leaves",
                    "PGDATABASE": name,
                    "PGSSLMODE": "verify-full",
                    "PGSSLROOTCERT": str(cert),
                    "PGPASSFILE": str(secret),
                }
                continue
            databases[name] = {
                "LEAVES_ENV": "test",
                "LEAVES_DATABASE_URL": f"postgres://leaves:{password}@127.0.0.1:{port}/{name}?sslmode=disable",
            }
        yield databases
    finally:
        subprocess.run([*control, "-m", "fast", "stop"], env=env, check=True)


def verify_blog(app, options):
    def task(*args, ok=True, **overrides):
        config = {**options, **overrides}
        result = subprocess.run(
            ["./app-server", *args],
            cwd=app,
            env={**ENV, **config},
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        if (
            config.get("LEAVES_DATABASE_URL")
            and config["LEAVES_DATABASE_URL"] in result.stdout + result.stderr
        ):
            raise AssertionError("Task printed its database URL")
        if "PGPASSFILE" in options:
            password = Path(options["PGPASSFILE"]).read_text().strip().split(":")[-1]
            if password in result.stdout + result.stderr:
                raise AssertionError("Task printed the database password")
        assert (result.returncode == 0) == ok, args
        return result.stdout

    assert "PostgreSQL" in task("about")
    if "PGDATABASE" in options:
        for invalid in [
            {"PGSSLMODE": "disable"},
            {"PGSSLMODE": "require"},
            {"PGSSLMODE": "verify-ca"},
            {"PGHOST": "127.0.0.1"},
            {"PGHOST": "/tmp"},
            {"PGPASSWORD": "plain"},
            {"PGSSLROOTCERT": ""},
            {"PGSSLROOTCERT": options["PGPASSFILE"]},
            {"PGPASSFILE": ""},
            {"PGDATABASE": ""},
            {"PGSERVICE": "unexpected"},
        ]:
            task("db:migrate", LEAVES_ENV="production", ok=False, **invalid)
        task("jobs:status", LEAVES_ENV="production", ok=False)
    else:
        task("db:migrate", LEAVES_ENV="production", ok=False)
    task("db:migrate", LEAVES_DATABASE_URL="", ok=False)
    task("db:verify", ok=False)
    with ThreadPoolExecutor(max_workers=4) as pool:
        migrations = list(pool.map(task, ["db:migrate"] * 4))
    assert sorted(migrations) == ["Applied 0 migration(s)\n"] * 3 + [
        "Applied 4 migration(s)\n"
    ]
    verify_migration_commands(task)
    assert "Applied 0" in task("db:migrate")
    task("db:verify")
    assert "index_views" in task("db:rollback")
    assert "create_replies" in task("db:rollback")
    assert "down  3" in task("db:migrate:status")
    task("db:schema:dump")
    partial = (app / "db/schema.sql").read_text()
    assert "leaves_live_replies" not in partial and "leaves_tick_replies" not in partial
    assert "Applied 2" in task("db:migrate")
    task("db:schema:dump")
    schema = (app / "db/schema.sql").read_text()
    assert "idx_views" in schema and "leaves_change" in schema
    assert "leaves_live_replies" in schema and "leaves_tick_replies" in schema
    task("db:schema:dump", LEAVES_DATABASE_URL="postgres://invalid", ok=False)
    assert (app / "db/schema.sql").read_text() == schema

    exercise(app, **options)
    session_checks(app, **options)
    task("cache:write", "key", "first", "60")
    task("cache:write", "key", "second", "60")
    assert task("cache:read", "key").strip() == "second"
    task("cache:delete", "key")
    task("cache:read", "key", ok=False)
    task("mail:queue", "reader@example.invalid", "Hi", "From PostgreSQL")
    task("mail:export")
    assert b"From PostgreSQL" in (app / "tmp/mail/1.eml").read_bytes()
    task(
        "mail:queue",
        "first@example.invalid,second@example.invalid",
        "Team",
        "Hello",
        "--cc=cc@example.invalid",
        "--bcc=archive@example.invalid",
    )
    task(
        "mail:queue",
        "first@example.invalid",
        "Reject",
        "Hello",
        "--bcc=FIRST@example.invalid",
        ok=False,
    )
    task("mail:export")
    visible = (app / "tmp/mail/2.eml").read_bytes()
    assert (
        b"Cc: cc@example.invalid" in visible
        and b"archive@example.invalid" not in visible
    )
    assert task("mail:status").splitlines() == ["ID State", "1 pending", "2 pending"]
    spool = app / "mail-spool"
    spool.write_text("#!/bin/sh\ncat >/dev/null || exit 1\necho sent >> sent.log\n")
    spool.chmod(0o700)
    task("cache:write", "callback_test", "after", "600")
    task("mail:work", LEAVES_SENDMAIL=str(spool), LEAVES_TEST_ROUTE="review", ok=False)
    assert task("mail:status").splitlines() == ["ID State", "1 callback", "2 callback"]
    task("cache:read", "accepted", ok=False)
    task("cache:read", "observer_1", ok=False)
    task("cache:write", "callback_test", "ok", "600")
    task("mail:work", LEAVES_SENDMAIL=str(spool))
    with ThreadPoolExecutor(max_workers=4) as pool:
        completions = list(
            pool.map(
                lambda _: (
                    subprocess.run(
                        ["./app-server", "mail:finish", "1"],
                        check=False,
                        cwd=app,
                        env={**ENV, **options},
                        capture_output=True,
                        timeout=20,
                    ).returncode
                ),
                range(4),
            )
        )
    assert completions.count(0) == 1, completions
    task("mail:finish", "2")
    assert (
        task("cache:read", "observer_1").strip() == "Check Hi - From PostgreSQL edited"
    )
    assert task("cache:read", "observer_2").strip() == "Check Team - Hello edited"
    assert task("cache:read", "accepted").strip() == "/direct-1/direct-2"
    assert (app / "sent.log").read_text().splitlines() == ["sent", "sent"]
    assert task("mail:status").splitlines() == ["ID State"]
    print("Concurrent delivery callback recovery passed")
    task("jobs:every", "rename_comment", "regular", "3600")
    task("jobs:every", "rename_comment", "updated", "60")
    assert "Recurring: 1" in task("jobs:status")
    task("jobs:cancel", "rename_comment")
    for index in range(12):
        task("jobs:enqueue", "rename_comment", f"batch-{index}")
    with ThreadPoolExecutor(max_workers=4) as pool:
        totals = list(pool.map(task, ["jobs:work"] * 4))
    assert sum(int(line.split()[1]) for line in totals) == 12
    assert "Pending: 0" in task("jobs:status")
    task("jobs:enqueue", "broken", "fail")
    task("jobs:enqueue", "rename_comment", "done")
    task("jobs:work", ok=False)
    assert "Delayed: 1" in task("jobs:status")
    sql = "SELECT body FROM comments WHERE id=1;\n"
    result = subprocess.run(
        [CLI, "dbconsole"],
        cwd=app,
        env={**ENV, **options},
        input=sql,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "done" in result.stdout
    assert not list(app.glob("*.sqlite3"))
    print("PostgreSQL migrations, HTTP, sessions, cache, mail and jobs passed")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        build_app(base / "blog", "--database=postgresql")
        with cluster(base) as dbs:
            verify_blog(base / "blog", dbs["blog"])
            examples.build(base, dbs)
            examples.verify(base, dbs)

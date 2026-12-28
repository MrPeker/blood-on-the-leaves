"""Run the CLI, HTTP suite and both examples against an isolated PostgreSQL cluster."""

import secrets
import socket
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

from integration import CLI, ENV, build_app, exercise, session_checks

import examples


@contextmanager
def cluster(root):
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
    control = ["pg_ctl", "-D", data, "-w"]
    subprocess.run(
        [
            *control,
            "-l",
            root / "pg.log",
            "-o",
            f"-h 127.0.0.1 -p {port} -c unix_socket_directories=",
            "start",
        ],
        env=env,
        check=True,
    )
    try:
        databases = {}
        for name in ("blog", "journal", "board"):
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
            config["LEAVES_DATABASE_URL"]
            and config["LEAVES_DATABASE_URL"] in result.stdout + result.stderr
        ):
            raise AssertionError("Task printed its database URL")
        assert (result.returncode == 0) == ok, args
        return result.stdout

    assert "PostgreSQL" in task("about")
    task("db:migrate", LEAVES_ENV="production", ok=False)
    task("db:migrate", LEAVES_DATABASE_URL="", ok=False)
    task("db:verify", ok=False)
    with ThreadPoolExecutor(max_workers=4) as pool:
        migrations = list(pool.map(task, ["db:migrate"] * 4))
    assert sorted(migrations) == ["Applied 0 migration(s)\n"] * 3 + [
        "Applied 4 migration(s)\n"
    ]
    assert "Applied 0" in task("db:migrate")
    task("db:verify")
    assert "index_views" in task("db:rollback")
    assert "create_replies" in task("db:rollback")
    assert "down  3" in task("db:migrate:status")
    assert "Applied 2" in task("db:migrate")
    task("db:schema:dump")
    schema = (app / "db/schema.sql").read_text()
    assert "idx_views" in schema and "leaves_change" in schema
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

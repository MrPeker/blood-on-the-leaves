"""Exercise same-named databases on separate PostgreSQL systems."""

import secrets
import subprocess
import tempfile
from contextlib import ExitStack, contextmanager
from pathlib import Path

from integration import ENV, request, server
from libpq import psql
from postgres import cluster
from replica import caught_up, standby
from shards import HOSTS, task, verify_service

import examples

APPS = ("journal", "board")
NAMES = ("NORTH", "SOUTH")


def configure(root, databases, name):
    # Only the test harness needs administrator credentials. Migrations and
    # live requests use an ordinary login with access to its own cluster.
    primary = {**ENV, **databases["journal"]}
    system = psql(primary, "SELECT system_identifier FROM pg_control_system()")
    user = name.lower() + "_app"
    password = secrets.token_urlsafe(24)
    subprocess.run(
        ["psql", "-XAtw", "-v", "ON_ERROR_STOP=1"],
        input=f"CREATE USER {user} PASSWORD '{password}';\n",
        env=primary,
        check=True,
        text=True,
        capture_output=True,
        timeout=10,
    )
    for app in APPS:
        db = {**ENV, **databases[app]}
        psql(db, f"GRANT USAGE, CREATE ON SCHEMA public TO {user}")
        psql(
            db, "REVOKE EXECUTE ON FUNCTION pg_catalog.pg_control_system() FROM PUBLIC"
        )
        psql(db, f"GRANT EXECUTE ON FUNCTION pg_catalog.pg_control_system() TO {user}")
    passwords = root / "runtime.pgpass"
    passwords.write_text(f"*:{primary['PGPORT']}:*:{user}:{password}\n")
    passwords.chmod(0o600)
    prefix = f"LEAVES_CLUSTER_{name}_"
    settings = {
        prefix + key: primary["PG" + key]
        for key in ("HOST", "HOSTADDR", "PORT", "SSLROOTCERT")
    }
    settings.update(
        {
            prefix + "USER": user,
            prefix + "PASSFILE": str(passwords),
            prefix + "SYSTEM_ID": system,
        }
    )
    return settings


@contextmanager
def systems(base):
    roots = [base / name for name in NAMES]
    settings = {"LEAVES_ENV": "test"}
    with ExitStack() as stack:
        databases = []
        for root, name in zip(roots, NAMES):
            root.mkdir()
            dbs = stack.enter_context(cluster(root, native=True))
            databases.append(dbs)
            settings.update(configure(root, dbs, name))
        assert (
            settings["LEAVES_CLUSTER_NORTH_SYSTEM_ID"]
            != settings["LEAVES_CLUSTER_SOUTH_SYSTEM_ID"]
        )
        yield roots, databases, settings


def mapped(settings, app):
    pairs = ",".join(f"{host}={name}:{app}" for host, name in zip(HOSTS, NAMES))
    return {**settings, "LEAVES_SHARDS": pairs}


def prepare(base, databases, settings, name):
    app = base / name
    env = mapped(settings, name)
    primary = {**ENV, **databases[0][name]}
    north = {**env, "LEAVES_SHARD": HOSTS[0]}
    wrong = {**north, "LEAVES_CLUSTER_NORTH_SYSTEM_ID": "1"}
    for command in ("db:migrate", "dbconsole", "db:schema:dump"):
        assert "system identifier" in task(app, wrong, command, ok=False)
    assert (
        psql(primary, "SELECT count(*) FROM pg_tables WHERE schemaname='public'") == "0"
    )
    for invalid in (
        {"PGHOST": "localhost"},
        {"PGPASSFILE": env["LEAVES_CLUSTER_NORTH_PASSFILE"]},
        {"LEAVES_REPLICA_USER": "leaf_reader"},
        {"LEAVES_CLUSTER_NORTH_HOST": "localhost,other"},
        {"LEAVES_CLUSTER_NORTH_PORT": "0"},
        {"LEAVES_CLUSTER_NORTH_USER": ""},
        {"LEAVES_CLUSTER_NORTH_PASSWORD": "unused"},
        {"LEAVES_CLUSTER_NORTH_SYSTEM_ID": env["LEAVES_CLUSTER_SOUTH_SYSTEM_ID"]},
        {"LEAVES_CLUSTER_NORTH_SYSTEM_ID": ""},
        {"LEAVES_CLUSTER_NORTH_SSLROOTCERT": env["LEAVES_CLUSTER_SOUTH_SSLROOTCERT"]},
        {"LEAVES_CLUSTER_NORTH_PASSFILE": env["LEAVES_CLUSTER_SOUTH_PASSFILE"]},
        {"LEAVES_SHARDS": f"{HOSTS[0]}=NORTH:{name},{HOSTS[1]}=board"},
    ):
        task(app, {**north, **invalid}, "db:migrate", ok=False)
    assert (
        psql(primary, "SELECT count(*) FROM pg_tables WHERE schemaname='public'") == "0"
    )
    table, field = ("posts", "title") if name == "journal" else ("projects", "name")
    for host, cluster_name in zip(HOSTS, NAMES):
        selected = {**env, "LEAVES_SHARD": host}
        task(app, selected, "db:prepare")
        task(app, selected, "db:verify")
        task(app, selected, "db:prepare")
        task(app, selected, "db:abort_if_pending_migrations")
        identity = task(
            app,
            selected,
            "dbconsole",
            stdin="SELECT current_user, current_database(), system_identifier FROM pg_control_system();\n",
        )
        for term in (
            cluster_name.lower() + "_app",
            name,
            env[f"LEAVES_CLUSTER_{cluster_name}_SYSTEM_ID"],
        ):
            assert term in identity.split()
        marker = cluster_name.lower() + "_only"
        task(app, selected, "dbconsole", stdin=f"CREATE TABLE {marker} (id bigint);\n")
        task(app, selected, "db:schema:dump")
        dump = (app / f"db/schema-{host}.sql").read_text()
        assert f"CREATE TABLE public.{marker} " in dump
        assert dump.count("_only (") == 1
    path = f"/{table}/1"
    with server(app, **env, LEAVES_DB_POOL="1") as port:
        for host in HOSTS:
            assert (
                request(port, "PATCH", path, 200, {field: host}, Host=host)[field]
                == host
            )
        # A new primary connection must prove its identity before serving.
        psql(
            primary,
            "REVOKE EXECUTE ON FUNCTION pg_catalog.pg_control_system() FROM north_app",
        )
        assert (
            psql(
                primary,
                "SELECT has_function_privilege('north_app','pg_catalog.pg_control_system()','execute')",
            )
            == "f"
        )
        assert (
            psql(
                primary,
                "SELECT pg_terminate_backend(pid,1000) FROM pg_stat_activity WHERE datname=current_database() AND application_name='leaves'",
            )
            == "t"
        )
        request(port, "GET", path, 503, Host=HOSTS[0])
        request(port, "PATCH", path, 503, {field: "refused"}, Host=HOSTS[0])
        assert request(port, "GET", path, 200, Host=HOSTS[1])[field] == HOSTS[1]
        psql(
            primary,
            "GRANT EXECUTE ON FUNCTION pg_catalog.pg_control_system() TO north_app",
        )
        assert request(port, "GET", path, 200, Host=HOSTS[0])[field] == HOSTS[0]
    print(
        name,
        "independent migrations, consoles, schema dumps and reconnect checks passed",
    )


@contextmanager
def replicated(base, roots, databases, settings):
    options = settings.copy()
    with ExitStack() as stack:
        readers = []
        for root, dbs, alias in zip(roots, databases, NAMES):
            for name in APPS:
                (root / name).symlink_to(base / name)
            reader, secondary, _ = stack.enter_context(standby(root, dbs))
            readers.append(secondary)
            prefix = f"LEAVES_CLUSTER_{alias}_"
            for key, value in reader.items():
                options[prefix + key.removeprefix("LEAVES_")] = value
            lines = Path(dbs["journal"]["PGPASSFILE"]).read_text().splitlines()
            with Path(settings[prefix + "PASSFILE"]).open("a") as dest:
                for line in lines:
                    if ":leaf_reader:" in line:
                        dest.write(line + "\n")
        yield options, readers


def verify(base, roots, databases, settings):
    for name in APPS:
        prepare(base, databases, settings, name)
    with replicated(base, roots, databases, settings) as (options, readers):
        for name in APPS:
            env = mapped(options, name)
            app = base / name
            for host in HOSTS:
                task(app, {**env, "LEAVES_SHARD": host}, "db:replica:check")
            mixed = {
                k: v
                for k, v in env.items()
                if not k.startswith("LEAVES_CLUSTER_SOUTH_REPLICA_")
            }
            task(app, {**mixed, "LEAVES_SHARD": HOSTS[1]}, "db:replica:check", ok=False)
            connections = [
                ({**ENV, **dbs[name]}, {**reader, "PGDATABASE": name})
                for dbs, reader in zip(databases, readers)
            ]
            for writer, reader in connections:
                caught_up(writer, reader)
            with server(app, **mixed) as port:
                for host in HOSTS:
                    request(port, "GET", "/up", 200, Host=host)
                for i, (_, reader) in enumerate(connections):
                    count = psql(
                        reader,
                        "SELECT count(*) FROM pg_stat_activity WHERE datname=current_database() AND application_name='leaves-reader'",
                    )
                    assert count == ("1" if i == 0 else "0")
            verify_service(base, name, env, connections)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        with systems(base) as (roots, databases, settings):
            examples.build(base, databases[0], seed=False)
            verify(base, roots, databases, settings)

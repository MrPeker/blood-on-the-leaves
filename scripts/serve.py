"""Run one Blood application and its HTTPS gateways under a process manager."""

import argparse
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

MAIL_KEYS = (
    "LEAVES_SENDMAIL",
    "LEAVES_SMTP_GATEWAY",
    "LEAVES_SMTP_ADDR",
    "LEAVES_SMTP_TLS",
    "LEAVES_SMTP_CA_FILE",
    "LEAVES_SMTP_FROM",
    "LEAVES_SMTP_USER",
    "LEAVES_SMTP_PASSWORD_FILE",
)

PROFILE_KEYS = (
    *MAIL_KEYS,
    "LEAVES_ORIGIN",
    "LEAVES_LISTEN",
    "LEAVES_USERS",
    "LEAVES_CERT",
    "LEAVES_KEY",
    "LEAVES_MONITOR_PORT",
    "LEAVES_MAILBOX_KEY_FILE",
    "LEAVES_MAILBOX_DOMAIN",
    "LEAVES_MAILBOX_SENDERS",
    "LEAVES_MAILBOX_RECEIPTS",
)


def check_path(parser, env, key):
    path = Path(env.get(key, ""))
    if not path.is_absolute() or not path.is_file():
        parser.error(f"Set {key} to an absolute file path")


def unique_settings(entries):
    values = dict(entries)
    if len(values) != len(entries):
        raise ValueError("Duplicate gateway setting")
    return values


def profiles(parser, adapter, path):
    shards = os.environ.get("LEAVES_SHARDS")
    if "LEAVES_SHARD" in os.environ:
        parser.error("Unset LEAVES_SHARD when starting the server")
    if shards is None:
        if path is not None:
            parser.error("--gateways requires LEAVES_SHARDS")
        items = [{k: os.environ[k] for k in PROFILE_KEYS if os.environ.get(k)}]
    else:
        if adapter != "libpq" or not path or "PGDATABASE" in os.environ:
            parser.error("LEAVES_SHARDS requires libpq, --gateways and no PGDATABASE")
        try:
            items = Path(path).read_text(encoding="utf-8")
            items = json.loads(items, object_pairs_hook=unique_settings)
        except (OSError, ValueError):
            parser.error("Cannot read the gateway JSON file")
        if not isinstance(items, list) or not items:
            parser.error("Supply a nonempty list of gateway settings")
    targets = {}
    listeners = set()
    for item in items:
        if not isinstance(item, dict) or any(
            k not in PROFILE_KEYS or not isinstance(v, str) or not v or "\0" in v
            for k, v in item.items()
        ):
            parser.error("Invalid gateway settings")
        for key in ("LEAVES_USERS", "LEAVES_CERT", "LEAVES_KEY"):
            check_path(parser, item, key)
        if "LEAVES_MAILBOX_KEY_FILE" in item:
            check_path(parser, item, "LEAVES_MAILBOX_KEY_FILE")
        listen = item.get("LEAVES_LISTEN")
        if not listen or listen in listeners:
            parser.error("Set a distinct LEAVES_LISTEN for each gateway")
        listeners.add(listen)
        raw = item.get("LEAVES_ORIGIN", "")
        try:
            origin = urlsplit(raw)
            host = origin.hostname
            port = origin.port
        except ValueError:
            parser.error("Invalid LEAVES_ORIGIN")
        if not host or raw != "https://" + origin.netloc or origin.username is not None:
            parser.error("Set LEAVES_ORIGIN to an HTTPS origin")
        if shards is not None:
            if (
                port == 0
                or origin.netloc != host + (f":{port}" if port else "")
                or host in targets
            ):
                parser.error("Each shard requires a unique lowercase origin host")
            targets[host] = item
        else:
            targets[""] = item
    if shards is not None and sorted(targets) != sorted(
        pair.partition("=")[0] for pair in shards.split(",")
    ):
        parser.error("Supply one gateway for each host in LEAVES_SHARDS")
    return targets


def database_prefixes(parser, adapter, targets):
    if adapter == "sqlite":
        check_path(parser, os.environ, "LEAVES_DATABASE")
        return {}
    prefixes = {}
    for pair in os.environ.get("LEAVES_SHARDS", "").split(","):
        host, _, target = pair.partition("=")
        cluster, colon, _ = target.partition(":")
        if colon:
            prefixes[host] = f"LEAVES_CLUSTER_{cluster}_"
    if prefixes and prefixes.keys() != targets.keys():
        parser.error(
            "Use named clusters for every host or use a single PostgreSQL server"
        )
    for prefix in set(prefixes.values()) or {"PG"}:
        for field in ("SSLROOTCERT", "PASSFILE"):
            check_path(parser, os.environ, prefix + field)
    return prefixes


def task_environment(env, host, prefixes):
    if not host:
        return env
    # Only connection settings for the selected cluster reach the worker.
    # Every identifier is needed to detect two hosts mapped to the same database.
    settings = {
        k: v
        for k, v in env.items()
        if not prefixes
        or not k.startswith("LEAVES_CLUSTER_")
        or k.startswith(prefixes[host])
        or k.endswith("_SYSTEM_ID")
    }
    return {**settings, "LEAVES_SHARD": host}


def delivery_settings(parser, profile):
    settings = {k: v for k, v in profile.items() if k in MAIL_KEYS}
    sendmail = "LEAVES_SENDMAIL" in settings
    if sendmail and len(settings) != 1:
        parser.error("Choose one delivery adapter per host")
    key = "LEAVES_SENDMAIL" if sendmail else "LEAVES_SMTP_GATEWAY"
    check_path(parser, settings, key)
    if not os.access(settings[key], os.X_OK):
        parser.error(f"Set {key} to an executable")
    if not sendmail:
        try:
            check = subprocess.run(
                [settings[key], "smtp-check"],
                env=settings,
                check=False,
                timeout=10,
            )
        except (OSError, subprocess.TimeoutExpired):
            parser.error("Cannot run the SMTP configuration check")
        if check.returncode:
            parser.error("Check the SMTP configuration")
    return settings


def stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=20)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gateway", default="leaves-gateway")
    parser.add_argument(
        "--gateways", metavar="FILE", help="JSON list of HTTPS settings for each shard"
    )
    parser.add_argument("--worker-seconds", type=int)
    parser.add_argument("--mailbox-seconds", type=int)
    parser.add_argument("--mail-seconds", type=int)
    args = parser.parse_args()
    schedules = {
        "jobs": args.worker_seconds,
        "mailbox": args.mailbox_seconds,
        "mail": args.mail_seconds,
    }
    if any(seconds is not None and seconds < 1 for seconds in schedules.values()):
        parser.error("Worker interval must be positive")
    os.umask(0o077)
    if os.environ.get("LEAVES_ENV") != "production":
        parser.error("Set LEAVES_ENV=production")
    if os.environ.get("LEAVES_SESSION_STORE", "memory") not in ("memory", "database"):
        parser.error("Set LEAVES_SESSION_STORE to memory or database")
    adapter = Path("config/database").read_text().strip()
    if adapter not in ("sqlite", "libpq"):
        parser.error("Use a SQLite or libpq build in production")
    check_path(parser, os.environ, "LEAVES_GATE_FILE")
    if not os.environ.get("PORT"):
        parser.error("Set PORT")
    targets = profiles(parser, adapter, args.gateways)
    prefixes = database_prefixes(parser, adapter, targets)
    shared = {
        k: v
        for k, v in os.environ.items()
        if k not in PROFILE_KEYS
        and not k.startswith(("LEAVES_MAILBOX_", "LEAVES_SMTP_"))
    }
    if adapter == "sqlite":
        subprocess.run(
            [
                sys.executable,
                str(Path(__file__).with_name("database.py")),
                "check",
                os.environ["LEAVES_DATABASE"],
            ],
            check=True,
            env=shared,
        )
    app_env = {
        k: v
        for k, v in shared.items()
        if k not in ("LEAVES_SESSION_STORE", "LEAVES_ACCESS_LOG")
    }
    tasks = {}
    for host, profile in targets.items():
        env = task_environment(app_env, host, prefixes)
        checks = ["db:verify"]
        if args.mail_seconds:
            delivery = delivery_settings(parser, profile)
            checks.append("mail:status")
        if args.worker_seconds:
            checks.append("jobs:status")
        if args.mailbox_seconds or profile.get("LEAVES_MAILBOX_KEY_FILE"):
            checks.append("mailbox:status")
        for command in checks:
            result = subprocess.run(
                ["./app-server", command],
                env=env,
                check=False,
                stdout=subprocess.DEVNULL,
            )
            if result.returncode:
                sys.exit(f"{host or 'default'} {command} failed. Stopping startup.")
        for name, seconds in schedules.items():
            if seconds is not None:
                worker_env = {**env, **delivery} if name == "mail" else env
                tasks[host, name] = (worker_env, seconds)
    stopping = False

    def shutdown(*_):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    children = []
    workers = {}
    try:
        # Only the child that bound the expected port can report startup here.
        with tempfile.TemporaryDirectory(prefix="leaves-") as directory:
            marker = Path(directory) / "listener"
            app = subprocess.Popen(
                ["./app-server"], env={**app_env, "LEAVES_READY_DIR": directory}
            )
            children.append(app)
            deadline = time.monotonic() + 30
            while True:
                if stopping:
                    return
                if app.poll() is not None:
                    sys.exit("Application exited before gateway startup.")
                if marker.is_file():
                    if marker.read_text() != os.environ["PORT"]:
                        sys.exit("Application bound an unexpected port.")
                    break
                if time.monotonic() >= deadline:
                    sys.exit("Application did not report its port within 30 seconds.")
                time.sleep(0.05)
        gateway_env = {
            k: v
            for k, v in shared.items()
            if not k.startswith(
                (
                    "PG",
                    "LEAVES_DATABASE",
                    "LEAVES_DB_POOL",
                    "LEAVES_REPLICA_",
                    "LEAVES_READY_DIR",
                    "LEAVES_SHARD",
                    "LEAVES_CLUSTER_",
                )
            )
        }
        for profile in targets.values():
            inbound = {k: v for k, v in profile.items() if k not in MAIL_KEYS}
            children.append(
                subprocess.Popen([args.gateway], env={**gateway_env, **inbound})
            )
        due = dict.fromkeys(tasks, time.monotonic())
        while not stopping:
            if any(child.poll() is not None for child in children):
                sys.exit("A server exited. Stopping the service.")
            for key, (env, seconds) in tasks.items():
                host, name = key
                worker = workers.get(key)
                if worker is not None and worker.poll() is not None:
                    if worker.returncode:
                        print(
                            f"{host or 'default'} {name}:work failed. Check {name}:status.",
                            file=sys.stderr,
                        )
                    del workers[key]
                    due[key] = time.monotonic() + seconds
                if key not in workers and time.monotonic() >= due[key]:
                    workers[key] = subprocess.Popen(
                        ["./app-server", f"{name}:work"], env=env
                    )
            time.sleep(0.25)
    finally:
        for worker in workers.values():
            stop(worker)
        for child in reversed(children):
            stop(child)


if __name__ == "__main__":
    main()

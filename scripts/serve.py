"""Run one Blood application and its HTTPS gateway under a process manager."""

import argparse
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path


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
    parser.add_argument("--worker-seconds", type=int)
    args = parser.parse_args()
    if args.worker_seconds is not None and args.worker_seconds < 1:
        parser.error("Worker interval must be positive")
    os.umask(0o077)
    if os.environ.get("LEAVES_ENV") != "production":
        parser.error("Set LEAVES_ENV=production")
    if os.environ.get("LEAVES_SESSION_STORE", "memory") not in ("memory", "database"):
        parser.error("Set LEAVES_SESSION_STORE to memory or database")
    adapter = Path("config/database").read_text().strip()
    if adapter not in ("sqlite", "libpq"):
        parser.error("Use a SQLite or libpq build in production")
    database_files = (
        ("LEAVES_DATABASE",) if adapter == "sqlite" else ("PGSSLROOTCERT", "PGPASSFILE")
    )
    for key in (
        *database_files,
        "LEAVES_GATE_FILE",
        "LEAVES_USERS",
        "LEAVES_CERT",
        "LEAVES_KEY",
    ):
        path = Path(os.environ.get(key, ""))
        if not path.is_absolute() or not path.is_file():
            parser.error(f"Set {key} to an absolute file path")
    if not all(os.environ.get(k) for k in ("LEAVES_LISTEN", "LEAVES_ORIGIN", "PORT")):
        parser.error("Set LEAVES_LISTEN, LEAVES_ORIGIN and PORT")
    if adapter == "sqlite":
        subprocess.run(
            [
                sys.executable,
                str(Path(__file__).with_name("database.py")),
                "check",
                os.environ["LEAVES_DATABASE"],
            ],
            check=True,
        )
    subprocess.run(["./app-server", "db:verify"], check=True)
    stopping = False

    def shutdown(*_):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    children = []
    worker = None
    try:
        # Only the child that bound the expected port can report startup here.
        with tempfile.TemporaryDirectory(prefix="leaves-") as directory:
            marker = Path(directory) / "listener"
            app = subprocess.Popen(
                ["./app-server"], env={**os.environ, "LEAVES_READY_DIR": directory}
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
            for k, v in os.environ.items()
            if not k.startswith(
                ("PG", "LEAVES_DATABASE", "LEAVES_DB_POOL", "LEAVES_READY_DIR")
            )
        }
        children.append(subprocess.Popen([args.gateway], env=gateway_env))
        due = time.monotonic()
        while not stopping:
            if any(child.poll() is not None for child in children):
                sys.exit("A server exited. Stopping the service.")
            if worker is not None and worker.poll() is not None:
                if worker.returncode:
                    print("Job worker failed. Check jobs:status.", file=sys.stderr)
                worker = None
                due = time.monotonic() + args.worker_seconds
            if args.worker_seconds and worker is None and time.monotonic() >= due:
                worker = subprocess.Popen(["./app-server", "jobs:work"])
            time.sleep(0.25)
    finally:
        if worker is not None:
            stop(worker)
        for child in reversed(children):
            stop(child)


if __name__ == "__main__":
    main()

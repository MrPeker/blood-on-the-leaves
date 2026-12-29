"""Check a SQLite database or create a verified, private copy without overwriting data."""

import argparse
import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path


def check(db):
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ValueError("Database integrity check failed")
    if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise ValueError("Foreign key check failed")
    if db.execute("SELECT COUNT(*) FROM leaves_revision WHERE id=1").fetchone() != (1,):
        raise ValueError("Missing Leaves revision table")


def copy_database(source, destination, *, restore):
    if any(
        os.path.lexists(str(destination) + suffix)
        for suffix in ("", "-wal", "-shm", "-journal")
    ):
        raise FileExistsError("Choose a new destination without SQLite sidecar files")
    with tempfile.TemporaryDirectory(dir=destination.parent) as folder:
        tmp = Path(folder) / "snapshot.sqlite3"
        with closing(sqlite3.connect(tmp)) as snapshot:
            source.backup(snapshot)
            snapshot.execute("PRAGMA trusted_schema=OFF")
            snapshot.execute("PRAGMA journal_mode=DELETE")
            if restore:
                # A backup can predate sign-out. Only change the new copy.
                with snapshot:
                    for table in ("leaves_gateway_sessions", "leaves_sessions"):
                        if snapshot.execute(
                            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                            (table,),
                        ).fetchone():
                            snapshot.execute(f"DELETE FROM {table}")
            check(snapshot)
        tmp.chmod(0o600)
        with tmp.open("rb") as stream:
            os.fsync(stream.fileno())
        os.link(tmp, destination)
        directory = os.open(destination.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["check", "backup", "restore"])
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path, nargs="?")
    args = parser.parse_args()
    if (args.action == "check") != (args.destination is None):
        parser.error("Only backup and restore take a destination")
    try:
        uri = args.source.resolve(strict=True).as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            if args.action == "check":
                check(db)
            else:
                copy_database(db, args.destination, restore=args.action == "restore")
    except (sqlite3.Error, OSError, ValueError) as exc:
        parser.exit(1, f"{args.action} failed: {exc}\n")
    print(f"{args.action} verified")


if __name__ == "__main__":
    main()

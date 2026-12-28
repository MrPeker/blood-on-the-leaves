"""Exercise both example projects in clean directories."""

import subprocess
import sys
import tempfile
from http.client import HTTPConnection
from pathlib import Path

from integration import CLI, ENV, request, server


def page(port, path):
    client = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        client.request("GET", path, headers={"Accept": "text/html"})
        response = client.getresponse()
        assert response.status == 200
        return response.read().decode()
    finally:
        client.close()


def verify(base, databases=None):
    journal_options = databases["journal"] if databases else {}
    options = databases["board"] if databases else {}
    with server(base / "journal", **journal_options) as port:
        feed = page(port, "/read")
        assert "<strong>twelve</strong>" in feed
        assert "/comments/new?post_id=2" in feed
        assert "value='2'" in page(port, "/comments/new?post_id=2")
        assert "<img" not in page(port, "/comments/new?author=%3Cimg%3E")
        assert "The first frost" in feed and "north shore" in feed
        request(
            port,
            "POST",
            "/comments",
            201,
            {"post_id": 2, "author": "A", "body": "<b>Hi</b>"},
        )
        assert "&lt;b&gt;Hi&lt;/b&gt;" in page(port, "/read")
        assert len(request(port, "GET", "/posts?q=frost", 200)) == 1
        rows = request(port, "GET", "/posts?sort=title&direction=desc", 200)
        assert [row["id"] for row in rows] == [1, 2]
        request(port, "DELETE", "/posts/2", 409)
        request(port, "PATCH", "/posts/2", 200, {"body": "**bold** and `<example>`"})
        assert "<strong>bold</strong> and <code>&lt;example&gt;</code>" in page(
            port, "/read"
        )

    board = base / "board"
    with server(board, **options) as port:
        assert "Proofread" in page(port, "/board").split("<h3>Done")[0]
        assert "/tasks/new?project_id=1" in page(port, "/board")
        assert "value='1'" in page(port, "/tasks/new?project_id=1")
        for args in (["jobs:enqueue", "close_project", "1"], ["jobs:work"]):
            subprocess.run(
                ["./app-server", *args], cwd=board, check=True, env={**ENV, **options}
            )
        assert "Proofread" in page(port, "/board").split("<h3>Done")[1]
        empty = request(port, "POST", "/projects", 201, {"name": "Empty"})
        sections = page(port, "/board").split("<section>")[1:]
        assert len(sections) == 2
        assert "Empty" in sections[0] and "Proofread" not in sections[0]
        assert "Open (0)" in sections[0] and "Proofread" in sections[1]
        request(port, "DELETE", f"/projects/{empty['id']}", 204)
    with server(board, **options) as port:
        assert all(row["done"] for row in request(port, "GET", "/tasks", 200))
    if "LEAVES_DATABASE_URL" in options:
        print("Both PostgreSQL example applications passed")
        return
    with tempfile.TemporaryDirectory() as folder:
        backup = Path(folder) / "saved.sqlite3"
        restored = Path(folder) / "restored.sqlite3"
        source = board / "development.sqlite3"
        tool = [sys.executable, str(board / "scripts/database.py")]
        subprocess.run([*tool, "backup", source, backup], check=True)
        subprocess.run([*tool, "restore", backup, restored], check=True)
        assert (
            subprocess.run(
                [*tool, "restore", backup, restored], check=False, capture_output=True
            ).returncode
            != 0
        )
        with server(board, LEAVES_DATABASE=str(restored)) as port:
            assert all(row["done"] for row in request(port, "GET", "/tasks", 200))
    print("Both example applications passed")


def build(base, databases=None):
    flags = ["--database=postgresql"] if databases else []
    for name in ("journal", "board"):
        options = databases[name] if databases else {}
        env = {**ENV, **options, "PATH": f"{CLI.parent}:{ENV['PATH']}"}
        directory = base / name
        subprocess.run(
            [CLI.parent / "examples/build.sh", name, directory, *flags],
            env=env,
            check=True,
        )
        for notice in ("LICENSE", ".github/PULL_REQUEST_TEMPLATE.md"):
            assert (directory / notice).read_bytes() == (
                CLI.parent / notice
            ).read_bytes()
        assert (directory / "CONTRIBUTING.md").read_bytes() == (
            CLI.parent / "examples/CONTRIBUTING.md"
        ).read_bytes()
        for args in (
            ["blood", "test"],
            ["blood", "build", "--dev", "-o", "app-server"],
            ["./app-server", "db:seed"],
        ):
            subprocess.run(args, cwd=directory, check=True, env=env)


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] != "--production":
        verify(Path(sys.argv[1]))
    else:
        with tempfile.TemporaryDirectory() as tmp:
            build(Path(tmp))
            verify(Path(tmp))
            if "--production" in sys.argv:
                subprocess.run(
                    ["go", "test", "-race", "-count=1", "./..."],
                    cwd=CLI.parent / "gateway",
                    env={**ENV, "LEAVES_TEST_BOARD": str(Path(tmp) / "board")},
                    check=True,
                )

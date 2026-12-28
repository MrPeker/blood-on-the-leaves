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


def verify(base):
    with server(base / "journal") as port:
        feed = page(port, "/read")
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

    board = base / "board"
    with server(board) as port:
        assert "Proofread" in page(port, "/board").split("<h3>Done")[0]
        for args in (["jobs:enqueue", "close_project", "1"], ["jobs:work"]):
            subprocess.run(["./app-server", *args], cwd=board, check=True, env=ENV)
        assert "Proofread" in page(port, "/board").split("<h3>Done")[1]
    with server(board) as port:
        assert all(row["done"] for row in request(port, "GET", "/tasks", 200))
    print("Both example applications passed")


def build(base):
    env = {**ENV, "PATH": f"{CLI.parent}:{ENV['PATH']}"}
    for name in ("journal", "board"):
        directory = base / name
        subprocess.run(
            [CLI.parent / "examples/build.sh", name, directory], env=env, check=True
        )
        for args in (
            ["blood", "test"],
            ["blood", "build", "--dev", "-o", "app-server"],
            ["./app-server", "db:seed"],
        ):
            subprocess.run(args, cwd=directory, check=True, env=env)


if __name__ == "__main__":
    if len(sys.argv) == 2:
        verify(Path(sys.argv[1]))
    else:
        with tempfile.TemporaryDirectory() as tmp:
            build(Path(tmp))
            verify(Path(tmp))

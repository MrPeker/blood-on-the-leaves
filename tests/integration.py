"""Exercise an application created by the local leaves binary."""

import base64
import json
import os
import secrets
import socket
import sqlite3
import struct
import subprocess
import tempfile
import time
import zlib
from contextlib import contextmanager
from email import policy
from email.parser import BytesParser
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlencode

from asset_pipeline import build_assets, check_assets

ENV = {
    key: value
    for key, value in os.environ.items()
    if not key.startswith(("LEAVES_", "PG"))
}
CLI = Path(__file__).resolve().parents[1] / "leaves"


@contextmanager
def server(directory, **options):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    process = subprocess.Popen(
        ["./app-server"],
        cwd=directory,
        env={**ENV, "PORT": str(port), **options},
    )
    try:
        for _ in range(100):
            if process.poll() is not None:
                raise RuntimeError("Server exited during startup")
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=1):
                    break
            except ConnectionRefusedError:
                time.sleep(0.05)
        else:
            raise TimeoutError("Server did not start")
        yield port
    finally:
        if process.poll() is None:
            process.terminate()
        status = process.wait(timeout=10)
        assert status == 0, status


def request(
    port,
    method,
    path,
    expected,
    data=None,
    media="application/json",
    *,
    location=None,
    **headers,
):
    client = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        body = json.dumps(data) if data is not None else None
        client.request(method, path, body, {"Content-Type": media, **headers})
        response = client.getresponse()
        raw = response.read()
        assert response.status == expected, (method, path, response.status, raw)
        if expected == 201:
            assert response.getheader("Location") == (
                location if location is not None else f"{path}/{json.loads(raw)['id']}"
            )
        if expected == 204:
            assert not raw
        return json.loads(raw) if raw and expected < 300 else None
    finally:
        client.close()


def validation_errors(port, path, payload, method="POST", language="en", problem=False):
    client = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        client.request(
            method,
            path,
            json.dumps(payload),
            {
                "Content-Type": "application/json",
                "Accept-Language": language,
            },
        )
        response = client.getresponse()
        raw = response.read()
        assert response.status == 422, (path, response.status, raw)
        assert "Accept-Language" in response.getheader("Vary", ""), raw
        data = json.loads(raw)
        if problem:
            assert response.getheader("Content-Type") == "application/problem+json"
            assert data["status"] == 422
            assert all(
                key in data
                for key in ("title", "detail", "at", "field", "expected", "found")
            )
        else:
            assert response.getheader("Content-Type") == "application/json"
            assert data["code"] == "unprocessable_content" and data["message"]
        errors = data["errors"]
        result = {(e["field"], e["code"]): e["message"] for e in errors}
        assert len(result) == len(errors) and all(result.values()), data
        return result
    finally:
        client.close()


def check_forms(port):
    client = HTTPConnection("127.0.0.1", port, timeout=5)
    origin = f"http://127.0.0.1:{port}"
    headers = {
        "Accept": "text/html",
        "Origin": origin,
        "Content-Type": "application/x-www-form-urlencoded",
    }

    def submit(path, status, payload=None):
        body = None if payload is None else urlencode(payload)
        client.request("GET" if payload is None else "POST", path, body, headers)
        response = client.getresponse()
        html = response.read().decode()
        assert response.status == status, (path, response.status, html)
        return html, response.getheader("Location")

    try:
        page, _ = submit("/comments/new", 200)
        css = page.split("href='/assets/")[1].split("'")[0]
        assert "box-sizing" in submit("/assets/" + css, 200)[0]
        error, _ = submit("/comments", 422, {"body": "   "})
        assert "role='alert'" in error and "aria-errormessage='invalid-body'" in error
        error, _ = submit(
            "/posts", 422, {"title": "   ", "views": "<missing>", "published": "true"}
        )
        assert error.count("aria-invalid='true'") == 2
        assert "name='views'" in error and "value='&lt;missing&gt;'" in error
        assert "value='true' selected" in error and "<missing>" not in error
        _, location = submit("/comments", 303, {"body": "<i>hello</i>"})
        assert "&lt;i&gt;hello&lt;/i&gt;" in submit(location, 200)[0]
        submit(location, 303, {"_method": "patch", "body": "edited"})
        assert "edited" in submit(location + "/edit", 200)[0]
        submit(location, 303, {"_method": "delete"})
        submit(location, 404)
    finally:
        client.close()


def sample_png(width, height):
    """Create an RGBA image with a valid checksum for every chunk."""

    def chunk(kind, payload):
        return (
            struct.pack(">I", len(payload))
            + kind
            + payload
            + struct.pack(">I", zlib.crc32(kind + payload))
        )

    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    row = b"\0" + b"\x1c\x75\xbf\x80" * width
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(row * height))
        + chunk(b"IEND", b"")
    )


def png_size(raw):
    assert raw.startswith(b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR")
    return struct.unpack(">II", raw[16:24])


def check_variants(port):
    path = "/posts/1/attachment?variant="
    file_request(port, "GET", 415, path=path + "thumb")
    for choice in ("", "crop", "thumb&variant=preview", "thumb&width=1"):
        file_request(port, "GET", 400, path=path + choice)
    file_request(port, "PUT", 400, b"wrong", path=path + "thumb")
    file_request(port, "DELETE", 400, path=path + "preview")
    assert file_request(port, "GET", 200)[0] == b"saved"

    picture = sample_png(1200, 600)
    file_request(port, "PUT", 204, picture)
    before = channel_revisions(port)
    original, full_tag = file_request(port, "GET", 200)
    assert original == picture
    thumb, tag = file_request(
        port, "GET", 200, path=path + "thumb", **{"If-None-Match": full_tag}
    )
    assert tag and tag != full_tag and png_size(thumb) == (160, 80)
    assert thumb[25] == 6  # preserve transparency
    assert file_request(
        port, "GET", 304, path=path + "thumb", **{"If-None-Match": tag}
    ) == (b"", tag)
    preview, other = file_request(
        port, "GET", 200, path=path + "preview", **{"If-None-Match": tag}
    )
    assert png_size(preview) == (720, 360) and other and other != tag
    assert file_request(port, "GET", 200) == (picture, full_tag)
    assert channel_revisions(port) == before
    for replacement, size in [
        ((450, 900), (80, 160)),
        ((1, 8192), (1, 160)),
        ((3, 1), (3, 1)),
    ]:
        file_request(port, "PUT", 204, sample_png(*replacement))
        result, updated = file_request(
            port, "GET", 200, path=path + "thumb", **{"If-None-Match": tag}
        )
        assert png_size(result) == size and updated != tag
    for raw, status in (
        (picture[:50], 422),
        (sample_png(8193, 1), 413),
        (sample_png(2049, 2048), 413),
    ):
        file_request(port, "PUT", 204, raw)
        file_request(port, "GET", status, path=path + "preview")
        assert file_request(port, "GET", 200)[0] == raw
    print(
        "Image sizes, validation, conditional reads, replacement and original bytes passed"
    )


def file_request(
    port, method, expected, data=None, *, path="/posts/1/attachment", **headers
):
    client = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        client.request(
            method,
            path,
            data,
            {"Content-Type": "application/octet-stream", **headers},
        )
        response = client.getresponse()
        raw = response.read()
        assert response.status == expected, (method, response.status, raw[:100])
        if method == "GET" and expected == 200 and path.startswith("/_leaves/embeds/"):
            assert response.getheader("X-Content-Type-Options") == "nosniff"
            assert response.getheader("Cache-Control") == "private, no-store"
            assert (
                response.getheader("Content-Security-Policy")
                == "default-src 'none'; sandbox"
            )
        if method == "GET" and expected == 200 and "?variant=" in path:
            assert response.getheader("Content-Type") == "image/png"
            assert response.getheader("Content-Disposition").startswith("inline;")
            assert response.getheader("X-Content-Type-Options") == "nosniff"
            assert (
                response.getheader("Content-Security-Policy")
                == "default-src 'none'; sandbox"
            )
            if not path.startswith("/_leaves/embeds/"):
                assert response.getheader("Cache-Control") == "private, no-cache"
        return raw, response.getheader("ETag")
    finally:
        client.close()


def session_checks(directory, **options):
    options["LEAVES_BASIC_AUTH"] = "user:test"
    token = base64.b64encode(b"user:test").decode()
    with server(directory, **options) as port:
        request(port, "GET", "/posts", 401)
        request(port, "POST", "/session", 401)
        request(
            port,
            "POST",
            "/session",
            403,
            Authorization="Basic " + token,
            Origin="http://example.com",
        )
        client = HTTPConnection("127.0.0.1", port, timeout=5)
        client.request("POST", "/session", headers={"Authorization": "Basic " + token})
        response = client.getresponse()
        assert response.status == 204
        header = response.getheader("Set-Cookie")
        assert "HttpOnly" in header and "SameSite=Strict" in header
        cookie = header.split(";")[0]
        client.close()
        assert request(port, "GET", "/posts", 200, Authorization="Basic " + token) == []
        if "LEAVES_DATABASE_URL" in options or "PGDATABASE" in options:
            result = subprocess.run(
                [CLI, "dbconsole"],
                cwd=directory,
                env={**ENV, **options},
                input="SELECT digest FROM leaves_sessions;\n",
                capture_output=True,
                text=True,
                check=True,
            )
            digest = result.stdout.splitlines()[2].strip()
        else:
            with sqlite3.connect(directory / "development.sqlite3") as db:
                digest = db.execute("SELECT digest FROM leaves_sessions").fetchone()[0]
        assert len(digest) == 64 and digest != cookie.split("=")[1]
    with server(directory, **options) as port:
        request(port, "GET", "/posts", 401, Cookie=cookie[:-2])
        request(port, "GET", "/posts", 200, Cookie=cookie)
        request(port, "DELETE", "/session", 403, Cookie=cookie)
        request(
            port,
            "DELETE",
            "/session",
            204,
            Cookie=cookie,
            Origin=f"http://127.0.0.1:{port}",
        )
        request(port, "GET", "/posts", 401, Cookie=cookie)


def channel_revisions(port):
    rows = request(port, "GET", "/_leaves/channels", 200)
    assert all(row["editor"] is False for row in rows)
    return {row["name"]: row["revision"] for row in rows}


def record_revision(port, path, channel, item):
    client = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        client.request("GET", path, headers={"Accept": "text/html"})
        response = client.getresponse()
        assert response.status == 200, (path, response.status)
        html = response.read().decode()
        prefix = f"data-live='{channel}' data-record='{item}' data-revisions='"
        assert html.count(prefix) == 1, (path, prefix, html)
        return int(html.split(prefix)[1].split("'")[0])
    finally:
        client.close()


def exercise(directory, **options):
    post = {"title": "İlk 'yaprak' 🍂", "views": 0, "published": False}
    with server(directory, **options) as port:
        check_assets(directory, port)
        request(port, "GET", "/_leaves/development", 404)
        request(port, "GET", "/_leaves/development.js", 404)
        request(port, "GET", "/_leaves/metrics", 404, **{"X-Leaves-Poll": "metrics"})
        request(
            port,
            "POST",
            "/_leaves/sessions",
            404,
            ["a" * 64],
            **{"X-Leaves-Store": "attempt", "X-Leaves-Role": "editor"},
        )
        request(
            port,
            "POST",
            "/_leaves/actions",
            404,
            {},
            **{"X-Leaves-Role": "editor", "X-Leaves-Action": "receive"},
        )
        assert request(port, "GET", "/", 200) == [
            "/comments",
            "/posts",
            "/replies",
            "/about",
        ]
        request(port, "POST", "/posts", 415, post, "text/plain")
        request(port, "POST", "/posts", 422, {"title": "missing fields"})
        request(port, "POST", "/posts", 422, {**post, "views": "bad"})
        errors = validation_errors(
            port,
            "/posts",
            {"title": "   ", "views": "bad", "published": None},
            language="tr",
            problem=True,
        )
        assert errors == {
            ("title", "blank"): "Bir değer girin.",
            ("views", "type"): "Değer türünü kontrol edin.",
            ("published", "blank"): "Bir değer girin.",
        }, errors
        assert set(
            validation_errors(port, "/posts", {"title": "only"}, problem=True)
        ) == {("views", "blank"), ("published", "blank")}
        assert request(port, "GET", "/posts", 200) == []
        # Unregistered collections cannot silently lose child data or create a parent.
        request(
            port,
            "POST",
            "/posts",
            422,
            {**post, "replies_attributes": [{"body": "disabled"}]},
        )
        assert request(port, "GET", "/posts", 200) == []
        revision = request(port, "GET", "/_leaves/revision", 200)
        start = channel_revisions(port)
        assert set(start) == {"PostsChannel", "ActivityChannel", "ManualChannel"}
        created = request(port, "POST", "/posts", 201, post)
        assert channel_revisions(port) == {
            **start,
            "PostsChannel": start["PostsChannel"] + 1,
            "ActivityChannel": start["ActivityChannel"] + 1,
        }
        assert request(port, "GET", "/_leaves/revision", 200) == revision + 1
        assert created == {"id": 1, **post}
        first = record_revision(port, "/posts/1", "PostsChannel", 1)
        request(port, "POST", "/session", 404)
        file_request(port, "GET", 404)
        file_request(port, "PUT", 415, b"test", **{"Content-Type": "text/plain"})
        file_request(port, "PUT", 422, b"")
        file_request(port, "PUT", 413, b"x" * 524289)
        file_request(port, "PUT", 204, b"\x00\xff\x01")
        raw, tag = file_request(port, "GET", 200)
        assert raw == b"\x00\xff\x01" and tag
        file_request(port, "GET", 304, **{"If-None-Match": tag})
        file_request(port, "DELETE", 204)
        file_request(port, "GET", 404)
        file_request(port, "PUT", 204, b"saved")
        assert channel_revisions(port)["PostsChannel"] == start["PostsChannel"] + 4
        assert record_revision(port, "/posts/1", "PostsChannel", 1) == first + 3
        assert request(
            port, "GET", "/posts?q=YaPrAk&sort=title&direction=desc", 200
        ) == [created]
        assert request(port, "GET", "/posts?q=%25", 200) == []
        request(port, "GET", "/posts?sort=title%5D", 400)
        request(port, "GET", "/posts?direction=reverse", 400)
        assert request(port, "GET", "/posts", 200) == [created]
        assert request(port, "GET", "/comments", 200) == []
        request(port, "POST", "/comments", 201, {"body": "hello"})
        post.update(published=True, views=7)
        updated = request(port, "PUT", "/posts/1", 200, post)
        assert updated == {"id": 1, **post}
        request(port, "PUT", "/posts/1", 422, {})
        request(port, "PUT", "/posts/9", 404, post)
        errors = validation_errors(
            port, "/posts/1", {"title": " ", "views": None}, "PATCH"
        )
        assert errors == {
            ("title", "blank"): "Enter a value.",
            ("views", "blank"): "Enter a value.",
        }, errors
        assert validation_errors(port, "/posts/1", {"title": " "}, "PATCH") == {
            ("title", "blank"): "Enter a value."
        }
        request(port, "PATCH", "/posts/1", 422, {"views": 1, "replies_attributes": []})
        assert request(port, "GET", "/posts/1", 200) == updated
        request(port, "GET", "/posts/9223372036854775808", 404)
        request(port, "PATCH", "/posts", 405, post)
        request(port, "PATCH", "/posts/1", 422, {"title": " "})
        request(port, "PATCH", "/posts/1", 422, {"title": None})
        updated["views"] = 41
        assert request(port, "PATCH", "/posts/1", 200, {"views": 41}) == updated
        revision = request(port, "GET", "/_leaves/revision", 200)
        current = channel_revisions(port)
        before_rollback = record_revision(port, "/posts/1", "PostsChannel", 1)
        request(port, "PATCH", "/posts/1", 409, {"views": 13})
        assert record_revision(port, "/posts/1", "PostsChannel", 1) == before_rollback
        assert channel_revisions(port) == current
        assert current["ManualChannel"] == start["ManualChannel"] + 2
        assert request(port, "GET", "/posts/1", 200) == updated
        assert request(port, "PATCH", "/posts/1", 200, {}) == updated
        assert request(port, "GET", "/_leaves/revision", 200) == revision
        assert request(port, "GET", "/posts?limit=1&offset=1", 200) == []
        request(port, "GET", "/posts?limit=1001", 400)
        request(port, "POST", "/posts", 409, post)
        request(port, "POST", "/replies", 409, {"post_id": 44, "body": "not found"})
        reply = request(
            port, "POST", "/replies", 201, {"post_id": 1, "body": "related"}
        )
        request(port, "DELETE", "/posts/1", 409)
        request(port, "DELETE", f"/replies/{reply['id']}", 204)
        check_reply_routes(port)
        request(
            port,
            "POST",
            "/posts",
            403,
            post,
            "application/x-www-form-urlencoded",
            Origin="http://example.com",
        )
    with server(directory, **options) as port:
        assert request(port, "GET", "/posts/1", 200) == updated
        assert file_request(port, "GET", 200)[0] == b"saved"
        check_variants(port)
        request(port, "DELETE", "/posts/1", 204)
        file_request(port, "GET", 404, path="/posts/1/attachment?variant=preview")
        file_request(port, "GET", 404)
        file_request(port, "PUT", 404, b"missing")
        request(port, "DELETE", "/posts/1", 404)
        request(port, "GET", "/posts/1", 404)
        assert request(port, "GET", "/comments/1", 200)["body"] == "hello"
        check_forms(port)

    def cached(key):
        return subprocess.run(
            ["./app-server", "cache:read", key],
            cwd=directory,
            env={**ENV, **options},
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    events = cached("events")
    assert events == (
        "save create created saved "
        "save update updated saved "
        "save update updated saved "
        "destroy destroyed"
    ), events
    expected = "commit-create-0 commit-update-7 commit-update-41 rollback-update-13 commit-destroy-41"
    assert cached("outcomes") == expected, cached("outcomes")
    with server(directory, **options) as port:
        request(port, "POST", "/cancel", 500)
        assert request(port, "GET", "/posts", 200) == []
        assert cached("events") == events
        assert cached("outcomes") == expected + " rollback-create-9"
        request(port, "POST", "/batch", 204)
        (row,) = request(port, "GET", "/posts", 200)
        assert row["views"] == 9
        expected += " rollback-create-9 commit-create-9"
        assert cached("outcomes") == expected
        absent = subprocess.run(
            ["./app-server", "cache:read", "events"],
            check=False,
            cwd=directory,
            env={**ENV, **options},
            capture_output=True,
        )
        assert absent.returncode != 0 and not absent.stdout
        request(port, "PATCH", f"/posts/{row['id']}", 500, {"views": 14})
        assert cached("outcomes") == expected
    with server(directory, **options) as port:
        path = f"/posts/{row['id']}"
        assert request(port, "GET", path, 200)["views"] == 14
        request(port, "DELETE", path, 204)
    expected += " commit-destroy-14"
    assert cached("outcomes") == expected
    with server(directory, **options) as port:
        request(port, "POST", "/savepoints/broken", 500)
        assert request(port, "GET", "/posts", 200) == []
        expected += " rollback-create-20"
        assert cached("outcomes") == expected
        request(port, "POST", "/savepoints/cancel", 500)
        assert request(port, "GET", "/posts", 200) == []
        expected += " rollback-create-21 rollback-create-23"
        assert cached("outcomes") == expected, cached("outcomes")
        assert cached("drop") == "original"
        request(port, "POST", "/savepoints", 204)
        expected += " rollback-update-13 rollback-update-25 rollback-destroy-23 commit-create-21 commit-create-23"
        assert cached("outcomes") == expected, cached("outcomes")
        assert cached("keep") == "original"
        absent = subprocess.run(
            ["./app-server", "cache:read", "drop"],
            check=False,
            cwd=directory,
            env={**ENV, **options},
            capture_output=True,
        )
        assert absent.returncode != 0 and not absent.stdout
    with server(directory, **options) as port:
        rows = request(port, "GET", "/posts", 200)
        assert [(row["title"], row["views"]) for row in rows] == [
            ("Outer", 21),
            ("Released", 23),
        ]
        for row in rows:
            request(port, "DELETE", f"/posts/{row['id']}", 204)
        assert request(port, "GET", "/posts", 200) == []
    print("Savepoint release, rollback, callbacks, cache expiration and restart passed")
    with server(directory, **options) as port:
        original = [
            request(
                port,
                "POST",
                "/posts",
                201,
                {"title": f"Bulk {n}", "published": False, "views": n},
            )
            for n in range(31, 36)
        ]
        events, outcomes = cached("events"), cached("outcomes")
        request(port, "POST", "/bulk/duplicate", 409)
        assert request(port, "GET", "/posts", 200) == original
        assert request(port, "POST", "/bulk/update", 200) == 2
        expected = [
            {**r, "published": True, "views": 13} if r["views"] in (33, 34) else r
            for r in original
        ]
        assert request(port, "GET", "/posts", 200) == expected
        assert request(port, "POST", "/bulk/delete-page", 200) == 1
        del expected[1]
        assert request(port, "GET", "/posts", 200) == expected
        assert cached("events") == events and cached("outcomes") == outcomes
        request(port, "POST", "/bulk/reject", 409)
        assert request(port, "GET", "/posts", 200) == expected
        assert cached("events") == events
        assert cached("outcomes") == outcomes + " rollback-destroy-31"
    with server(directory, **options) as port:
        assert request(port, "GET", "/posts", 200) == expected
        assert request(port, "POST", "/bulk/destroy", 200) == expected[2:0:-1]
        assert cached("events") == events + " destroy destroyed destroy destroyed"
        assert (
            cached("outcomes")
            == outcomes + " rollback-destroy-31 commit-destroy-13 commit-destroy-13"
        )
        assert request(port, "POST", "/bulk/clear", 200) == 2
        assert request(port, "POST", "/bulk/clear", 200) == 0
        assert request(port, "GET", "/posts", 200) == []
    print("Scoped updates, direct deletes, callback order and atomic rollback passed")
    with server(directory, **options) as port:
        events, outcomes = cached("events"), cached("outcomes")
        first = {"title": "First ' ?1", "views": 11, "published": False}
        change = {**first, "views": 13, "published": True}
        second = {**first, "title": "Second"}
        assert request(port, "POST", "/bulk/insert", 200, []) == []
        saved = request(port, "POST", "/bulk/insert", 200, [first, change])
        assert len(saved) == 1 and saved[0] == dict(first, id=saved[0]["id"])
        assert request(port, "POST", "/bulk/insert", 200, [change]) == []
        many = [{**first, "title": f"Chunk {n}"} for n in range(250)]
        request(port, "POST", "/bulk/strict", 409, [*many, first])
        request(port, "POST", "/bulk/upsert", 409, [*many, many[0]])
        assert request(port, "GET", "/posts", 200) == saved
        result = request(port, "POST", "/bulk/upsert", 200, [change, second])
        changed = next(row for row in result if row["title"] == first["title"])
        assert changed == {**saved[0], "views": 13}
        assert len(result) == 2 and any(
            row == dict(second, id=row["id"]) for row in result
        )
        assert cached("events") == events and cached("outcomes") == outcomes
    with server(directory, **options) as port:
        assert request(port, "GET", "/posts", 200) == sorted(
            result, key=lambda row: row["id"]
        )
        assert request(port, "POST", "/bulk/clear", 200) == 2
        assert request(port, "GET", "/posts", 200) == []
    print(
        "Bulk insert, strict rollback across batches, selective upsert, callback bypass and restart passed"
    )
    if "LEAVES_DATABASE_URL" not in options:
        check_actions(directory, options)


def check_actions(directory, options):
    # Invoke the private gateway route with a disposable key and the real server.
    key = secrets.token_hex(32)
    gate = directory / "test-gateway.key"
    gate.write_text(key)
    gate.chmod(0o600)
    env = {**options, "LEAVES_ENV": "production", "LEAVES_GATE_FILE": str(gate)}
    if "PGDATABASE" not in options:
        env["LEAVES_DATABASE"] = str(directory / "development.sqlite3")
    headers = {
        "Authorization": f"Gateway {key}",
        "X-Leaves-Role": "editor",
        "X-Leaves-User": "Ada",
    }
    action = {
        **headers,
        "X-Leaves-Channel": "ManualChannel",
        "X-Leaves-Action": "receive",
        "X-Leaves-Record": "0",
    }
    endpoint = "/_leaves/actions"
    with server(directory, **env) as port:
        store = "/_leaves/sessions"
        request(port, "POST", store, 401, [])
        request(port, "POST", store, 404, [], **headers)
        request(
            port,
            "POST",
            store,
            400,
            ["invalid"],
            **{**headers, "X-Leaves-Store": "lookup"},
        )
        request(
            port,
            "POST",
            store,
            403,
            ["a" * 64],
            **{**headers, "X-Leaves-Store": "lookup", "X-Leaves-Role": "reader"},
        )

        def revisions():
            return request(port, "GET", "/_leaves/channels", 200, **headers)

        def messages(after, status=200):
            return request(
                port,
                "GET",
                "/_leaves/channels",
                status,
                **{
                    **headers,
                    "X-Leaves-Poll": "messages",
                    "X-Leaves-After": str(after),
                },
            )

        messages(-1, 400)
        start = messages(0)
        cursor = start["head"]
        assert messages(cursor) == {"head": cursor, "rows": []}
        initial = revisions()
        before = request(port, "GET", "/comments", 200, **headers)
        request(port, "POST", endpoint, 401, {})
        request(port, "POST", endpoint, 404, {}, **headers)
        for role, code in [("reader", 403), ("editor", 422)]:
            request(
                port,
                "POST",
                endpoint,
                code,
                {"user": "Eve"},
                **{**action, "X-Leaves-Role": role},
            )
        for text, status in [("abort", 422), ("invalid", 500)]:
            request(port, "POST", endpoint, status, {"body": text}, **action)
            assert request(port, "GET", "/comments", 200, **headers) == before
            assert revisions() == initial
            assert messages(0) == start
        saved = request(port, "POST", endpoint, 200, {"body": "Signed"}, **action)
        assert saved["body"] == "Ada Signed"
        assert revisions() != initial
        committed = messages(cursor)
        assert committed["head"] == cursor + 2
        rows = committed["rows"]
        assert [
            (row["seq"], row["channel"], row["item"], json.loads(row["payload"]))
            for row in rows
        ] == [
            (cursor + 1, "ManualChannel", 0, saved),
            (cursor + 2, "StaffChannel", 0, "confirmed"),
        ]
        assert messages(cursor + 1)["rows"] == rows[1:]
        assert messages(cursor + 2)["rows"] == []
    with server(directory, **env) as port:
        assert messages(cursor) == committed
        path = f"/comments/{saved['id']}"
        assert request(port, "GET", path, 200, **headers) == saved
        request(port, "DELETE", path, 204, **headers)
    print(
        "Channel actions, rollback on handler failure or malformed result, and restart passed"
    )


def check_reply_routes(port):
    nested = "/posts/1/replies"
    request(port, "GET", "/replies/new", 404)
    assert request(port, "GET", nested, 200) == []
    request(port, "POST", nested, 422, {"post_id": 1, "body": "duplicate owner"})
    request(port, "POST", "/posts/998/replies", 404, {"body": "unbound"})
    client = HTTPConnection("127.0.0.1", port, timeout=5)
    headers = {
        "Content-Type": "application/x-www-form-urlencoded",
        "Origin": f"http://127.0.0.1:{port}",
    }
    try:
        client.request("GET", nested + "/new", headers={"Accept": "text/html"})
        response = client.getresponse()
        assert (
            response.status == 200 and "name='post_id'" not in response.read().decode()
        )
        client.request("POST", nested, urlencode({"body": "A reply"}), headers)
        response = client.getresponse()
        response.read()
        location = response.getheader("Location")
        assert response.status == 303 and location.startswith("/replies/")
        created = request(port, "GET", location, 200)
        assert created["post_id"] == 1 and created["body"] == "A reply"
        child = f"{nested}/{created['id']}"
        links = request(port, "GET", f"/reply-links/{created['id']}", 200)
        assert links == [
            location,
            location,
            "/review" + child,
            nested,
            "/review" + nested,
            nested + "/new",
            "/review" + child + "/edit",
            "https://example.org:8443/review" + child,
            "http://localhost:3000" + nested + "/new",
            "https://example.org:8443/review" + child + "/edit",
            "/posts?q=a%20%26%20b%2F%C3%A7%3F&q=%23&a%3Db=#top%20%231",
            "/posts/1/attachment",
        ]
        assert request(port, "GET", links[2], 200) == created
        assert request(port, "GET", links[4], 200) == [created]
        assert request(port, "GET", links[10].split("#")[0], 200) == []
        request(port, "GET", child, 404)
        request(port, "GET", location + "/edit", 404)
        request(port, "DELETE", "/review" + child, 405)
        client.request(
            "POST", "/review" + child, urlencode({"_method": "delete"}), headers
        )
        response = client.getresponse()
        response.read()
        assert response.status == 405
        assert request(port, "GET", "/review" + child, 200) == created
        request(port, "PATCH", "/review" + child, 200, {"body": "Edited"})
        assert request(port, "GET", location, 200)["body"] == "Edited"
        request(port, "DELETE", location, 204)
        request(port, "GET", f"/reply-links/{created['id']}", 404)
    finally:
        client.close()


def verify_mail_actions(app):
    db_path = app / "actions.sqlite3"
    env = {**ENV, "LEAVES_DATABASE": str(db_path)}

    def call(*args, ok=True, data=None):
        result = subprocess.run(
            ["./app-server", *args],
            cwd=app,
            env=env,
            check=False,
            capture_output=True,
            timeout=20,
            input=data,
        )
        assert (result.returncode == 0) == ok, (args, result.stderr)
        return result.stdout

    action = "notice_mailer/greeting"
    address = "reader@example.invalid"
    preview = call("mail:preview", action, "Ada")
    parsed = BytesParser(policy=policy.default).parsebytes(preview)
    assert (
        parsed.get_body(("plain",)).get_content()
        == "Hello, Ada before enter. after leave"
    )
    other = call("mail:preview", "notice_mailer/plain", "Ada")
    plain = BytesParser(policy=policy.default).parsebytes(other)
    assert plain["Subject"] == "Preview"
    assert (
        plain["To"] == "sample@example.invalid"
        and plain["Cc"] == "copy@example.invalid"
    )
    assert "Bcc" not in plain and b"private@example.invalid" not in other
    call("mail:preview", "notice_mailer/plain", "invalid", ok=False)
    assert plain.get_body(("plain",)).get_content() == "Hello, Ada."
    assert "before" not in plain.get_body(("html",)).get_content()
    assert not db_path.exists()
    call("db:migrate")
    for value in ("reject", "skip", "twice", "exit", "invalid", "stop"):
        call("mail:preview", action, value, ok=False)
        call("mail:enqueue", action, address, value, ok=False)
    assert call("mail:status") == b"ID State\n"
    call("mail:enqueue", action, address, "Ada")
    call("mail:export")
    assert (app / "tmp/mail/1.eml").read_bytes() == preview
    # An action failure must undo the new comment and its receipt together.
    envelope = {
        "sender": address,
        "recipient": "comments@inbox.example.invalid",
        "subject": "Reply",
        "body": "One comment",
        "digest": "1" * 64,
        "source": base64.b64encode(b"Subject: Reply\r\n\r\nOne comment").decode(),
        "reply_id": "<1@example.invalid>",
    }
    call("mailbox:receive", data=json.dumps(envelope).encode())
    assert call("mailbox:work") == b"1 rejected\n"
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT body FROM comments").fetchall() == []
    del envelope["reply_id"]
    envelope["digest"] = "2" * 64
    call("mailbox:receive", data=json.dumps(envelope).encode())
    assert call("mailbox:work") == b"2 delivered\n"
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT body FROM comments").fetchall() == [("One comment",)]
    assert call("mail:status") == b"ID State\n1 pending\n"
    call("mail:enqueue", "notice_mailer/plain", address, "Ada")
    call("mail:export")
    original = (app / "tmp/mail/2.eml").read_bytes()
    assert b"example.invalid" in original and b"sample@example.invalid" not in original
    assert BytesParser(policy=policy.default).parsebytes(original)["Subject"] == "Plain"
    print(
        "Mailer action order, halting, validation, isolation and receipt rollback passed"
    )


def verify_interception(app, run):
    db_path = app / "interception.sqlite3"
    spool = app / "collect-mail"
    spool.write_text(
        '#!/bin/sh\nprintf "%s\\n" "$@" >> envelope.log\ncat > reviewed.eml\n'
    )
    spool.chmod(0o700)
    sent = app / "reviewed.eml"

    def call(*args, **opts):
        return run(
            *args, LEAVES_DATABASE=str(db_path), LEAVES_SENDMAIL=str(spool), **opts
        )

    call("mail:queue", "a@example.invalid", "Request", "Body")
    for mode in ("stop", "duplicate", "header", "identity"):
        call("mail:work", LEAVES_TEST_ROUTE=mode, success=False)
        assert call("mail:status") == "ID State\n1 failed\n"
        call("mail:retry", "1")
    assert not sent.exists()
    call("cache:write", "callback_test", "observer", "600")
    call("mail:work", LEAVES_TEST_ROUTE="review", success=False)
    assert call("mail:status") == "ID State\n1 callback\n"
    call("cache:read", "observer_1", success=False)
    call("cache:read", "accepted", success=False)
    raw = sent.read_bytes()
    msg = BytesParser(policy=policy.default).parsebytes(raw)
    assert msg["Subject"] == "Check Request"
    assert msg["To"] == "review@example.invalid" and msg["Cc"] == "copy@example.invalid"
    assert b"private@example.invalid" not in raw and "Bcc" not in msg
    assert msg.get_body(("plain",)).get_content() == "Body edited"
    assert msg.get_body(("html",)).get_content() == "<p>Review</p>"
    (file,) = msg.iter_attachments()
    assert (
        file.get_filename() == "copy.txt" and file.get_payload(decode=True) == b"file"
    )
    call("mail:export")
    original = (app / "tmp/mail/1.eml").read_bytes()
    assert (
        original.startswith(b"To: a@example.invalid\r\n") and b"edited" not in original
    )
    call("cache:write", "callback_test", "ok", "600")
    call("mail:work")
    call("mail:finish", "1")
    assert call("cache:read", "observer_1").strip() == "Check Request - Body edited"
    assert call("cache:read", "accepted").strip() == "/direct-1"
    assert (app / "envelope.log").read_text().splitlines() == [
        "-i",
        "--",
        "review@example.invalid",
        "copy@example.invalid",
        "private@example.invalid",
    ]
    # An automatic reply is bound to the original sender. Also reject damaged rows.
    reply = original.replace(
        b"MIME-Version:",
        b"Auto-Submitted: auto-replied\r\nX-Auto-Response-Suppress: All\r\nIn-Reply-To: <id@example.invalid>\r\nMIME-Version:",
    )
    with sqlite3.connect(db_path) as db:
        db.execute(
            "INSERT INTO leaves_mail(message, mailer) VALUES (?, 'receipt')",
            (reply.decode(),),
        )
        db.execute(
            "INSERT INTO leaves_mail(message) VALUES (?)",
            (original.decode().replace("Subject:", "Bad:"),),
        )
    call("mail:work", LEAVES_TEST_ROUTE="review", success=False)
    assert call("mail:status") == "ID State\n2 failed\n3 failed\n"
    call("mail:retry", "2")
    call("mail:work", LEAVES_TEST_ROUTE="blind", success=False)
    assert sent.read_bytes() == raw
    call("mail:retry", "2")
    call("mail:work")
    assert sent.read_bytes() == reply
    print(
        "Preview isolation, delivery changes, observer recovery and receipt restrictions passed"
    )


def verify_callbacks(app, run):
    spool = app / "count-sends"
    spool.write_text("#!/bin/sh\ncat >/dev/null || exit 1\necho sent >> sent.log\n")
    spool.chmod(0o700)
    sent = app / "sent.log"
    options = {"LEAVES_DATABASE": str(app / "callbacks.sqlite3")}

    def call(*args, **kwargs):
        return run(*args, **options, **kwargs)

    def deliver(mode, success=False):
        call("cache:write", "callback_test", mode, "600")
        call("mail:work", LEAVES_SENDMAIL=str(spool), success=success)

    call("mail:queue", "a@example.invalid", "Report", "Hello")
    for mode in ("before", "skip"):
        deliver(mode)
        assert call("mail:status") == "ID State\n1 failed\n"
        call("mail:retry", "1")
    deliver("suppress", success=True)
    assert call("mail:status") == "ID State\n1 suppressed\n"
    for command in ("mail:confirm", "mail:finish"):
        call(command, "1", success=False)
    deliver("ok", success=True)
    assert not sent.exists()
    call("mail:retry", "1")
    deliver("after")
    assert call("mail:status") == "ID State\n1 callback\n"
    call("mail:finish", "1", success=False)
    call("cache:read", "accepted", success=False)
    for command in ("mail:confirm", "mail:retry", "mail:discard"):
        call(command, "1", success=False)
    deliver("ok", success=True)
    assert sent.read_text() == "sent\n"
    call("mail:finish", "1")
    call("mail:finish", "1", success=False)
    assert call("cache:read", "accepted").strip() == "/direct-1"
    for mode in ("around", "repeat"):
        call("mail:queue", "a@example.invalid", "Report", "Hello")
        deliver(mode)
        assert call("mail:status") == "ID State\n"
    assert call("cache:read", "accepted").strip() == "/direct-1/direct-2/direct-3"
    assert sent.read_text().splitlines() == ["sent"] * 3
    call("mail:queue", "b@example.invalid", "Report", "Hello")
    call("mail:discard", "4", success=False)
    deliver("suppress", success=True)
    call("mail:discard", "4")
    call("mail:discard", "4", success=False)
    assert call("mail:status") == "ID State\n"
    assert sent.read_text().splitlines() == ["sent"] * 3
    print(
        "Delivery callback failures, rollback and recovery without resubmission passed"
    )


def verify_migration_commands(task):
    """Use the four registered blog migrations on all three adapters."""
    assert task("db:version").strip() == "Current version: 4"
    task("db:abort_if_pending_migrations")
    for command in [
        ("db:rollback", "STEP=0"),
        ("db:rollback", "STEP=5"),
        ("db:rollback", "STEP=2", "STEP=1"),
        ("db:forward", "STEP=1"),
        ("db:migrate", "VERSION=5"),
        ("db:migrate", "VERSION=-1"),
        ("db:migrate", "STEP=1"),
        ("db:migrate", ""),
        ("db:migrate:down", "VERSION=3"),
        ("db:migrate:down", "VERSION=0"),
        ("db:migrate:up",),
        ("db:migrate:redo", "VERSION=1"),
        ("db:migrate:redo", "STEP=99999999999999999999999"),
    ]:
        task(*command, ok=False)
    task("db:verify")
    assert "Applied 1" in task("db:migrate:redo", "VERSION=4")
    assert "Applied 2" in task("db:migrate:redo", "STEP=2")
    assert "index_views" in task("db:migrate:down", "VERSION=4")
    assert "Already rolled back" in task("db:migrate:down", "VERSION=4")
    assert "create_replies" in task("db:migrate", "VERSION=1")
    assert task("db:version").strip() == "Current version: 1"
    task("db:abort_if_pending_migrations", ok=False)
    task("db:verify", ok=False)
    task("db:migrate:up", "VERSION=4", ok=False)
    assert "Applied 1" in task("db:forward")
    assert "Already applied" in task("db:migrate:up", "VERSION=2")
    assert "Applied 1" in task("db:migrate:up", "VERSION=3")
    assert "Applied 1" in task("db:migrate", "VERSION=4")
    task("db:verify")
    assert "create_replies" in task("db:rollback", "STEP=2")
    assert "Applied 2" in task("db:forward", "STEP=2")
    task("db:migrate", "VERSION=0")
    assert task("db:version").strip() == "Current version: 0"
    assert "No applied migrations" in task("db:rollback")
    assert "Applied 4" in task("db:prepare")
    task("db:abort_if_pending_migrations")
    task("db:verify")
    print("Target versions, ordered steps, redo and pending checks passed")


def verify_preparation(app):
    database = app / "setup.sqlite3"
    file = app / "db/seeds.sql"
    original = file.read_text()

    def task(*args, ok=True, production=False, cli=False):
        result = subprocess.run(
            [CLI if cli else "./app-server", *args],
            check=False,
            env={
                **ENV,
                "LEAVES_ENV": "production" if production else "test",
                "LEAVES_DATABASE": str(database),
            },
            cwd=app,
            capture_output=True,
            text=True,
            timeout=180,
        )
        assert (result.returncode == 0) == ok, (args, result.stdout, result.stderr)
        return result.stdout

    try:
        insert = "INSERT INTO comments(body) VALUES ('Ice; water');"
        for sql in [
            insert + " INSERT INTO missing_table VALUES (1);",
            "BEGIN;" + insert + "COMMIT; BEGIN; ROLLBACK;",
        ]:
            file.write_text(sql)
            task("db:prepare", ok=False)
            with sqlite3.connect(database) as db:
                assert not db.execute(
                    "SELECT name FROM sqlite_master WHERE name IN ('comments','schema_migrations','leaves_revision')"
                ).fetchall()
        file.write_text("BEGIN;\n" + insert + "\nCOMMIT;\n")
        assert "Applied 4" in task("db:prepare", cli=True)
        file.write_text("INSERT INTO missing_table VALUES (1);")
        assert "Applied 0" in task("db:prepare")
        with sqlite3.connect(database) as db:
            assert db.execute("SELECT body FROM comments").fetchall() == [
                ("Ice; water",)
            ]
            assert db.execute("SELECT count(*) FROM schema_migrations").fetchone() == (
                4,
            )
            db.execute("""CREATE TRIGGER refuse_second_step BEFORE DELETE ON schema_migrations
                          WHEN OLD.version=3 BEGIN SELECT RAISE(ABORT,'blocked'); END""")
        task("db:rollback", "STEP=2", ok=False)
        with sqlite3.connect(database) as db:
            assert db.execute(
                "SELECT name FROM sqlite_master WHERE name='idx_views'"
            ).fetchone()
            assert db.execute(
                "SELECT max(version) FROM schema_migrations"
            ).fetchone() == (4,)
            db.execute("DROP TRIGGER refuse_second_step")
        for args in [
            ("db:migrate", "VERSION=0"),
            ("db:migrate:down", "VERSION=4"),
            ("db:migrate:redo",),
            ("db:rollback", "STEP=2"),
        ]:
            task(*args, production=True, ok=False)
        task("db:verify", production=True)
        assert "index_views" in task("db:migrate", "VERSION=3", cli=True)
        assert "Applied 1" in task("db:prepare")
        with sqlite3.connect(database) as db:
            assert db.execute("SELECT body FROM comments").fetchall() == [
                ("Ice; water",)
            ]
        verify_migration_commands(task)
        database = app / "production-setup.sqlite3"
        assert "Applied 4" in task("db:prepare", production=True)
        with sqlite3.connect(database) as db:
            assert db.execute("SELECT count(*) FROM comments").fetchone() == (0,)
        print(
            "Fresh setup, failed seeds, retry, atomic rollback and production restrictions passed"
        )
    finally:
        file.write_text(original)


def verify_tasks(app, project):
    def run(*args, success=True, **options):
        result = subprocess.run(
            ["./app-server", *args],
            cwd=app,
            text=True,
            capture_output=True,
            check=False,
            env={**ENV, **options},
        )
        assert (result.returncode == 0) == success, (args, result.stdout, result.stderr)
        return result.stdout

    run(
        "mail:queue",
        "a@example.invalid",
        "Hi\nCc: b@example.invalid",
        "reject",
        success=False,
    )
    run("mail:queue", "a@example.invalid", "Duyuru", "Merhaba")
    run("mail:export")
    message = (app / "tmp/mail/1.eml").read_bytes()
    assert b"To: a@example.invalid\r\n" in message and message.endswith(b"Merhaba\r\n")
    run("mail:deliver", success=False)
    run("mail:deliver", LEAVES_SENDMAIL="/usr/bin/false", success=False)
    spool = app / "local-spool"
    spool.write_text('#!/bin/sh\n[ "$1 $2" = "-i -t" ] || exit 1\ncat > received.eml\n')
    spool.chmod(0o700)
    run("mail:deliver", LEAVES_SENDMAIL=str(spool))
    assert (app / "received.eml").read_bytes() == message
    with sqlite3.connect(app / "development.sqlite3") as db:
        assert db.execute("SELECT count(*) FROM leaves_mail").fetchone()[0] == 0
    report = app / "counts.csv"
    report.write_bytes(b"count\r\n12\r\n")
    subprocess.run(
        [
            CLI,
            "mail:queue",
            "a@example.invalid",
            "Counts",
            "Count 12",
            f"--attach={report}",
        ],
        cwd=project,
        env={**ENV, "LEAVES_DATABASE": str(app / "development.sqlite3")},
        check=True,
    )
    run("mail:export")
    exported = app / "tmp/mail/2.eml"
    assert exported.stat().st_mode & 0o077 == 0
    exported.chmod(0o644)
    run("mail:export")
    assert exported.stat().st_mode & 0o077 == 0
    queued = exported.read_bytes()
    run("mail:deliver", LEAVES_SENDMAIL=str(spool))
    assert (app / "received.eml").read_bytes() == queued
    mail = BytesParser(policy=policy.default).parsebytes(queued)
    assert mail.get_content_type() == "multipart/mixed"
    plain, attached = mail.iter_parts()
    assert plain.get_content() == "Count 12"
    assert (
        attached.get_content_type() == "text/csv"
        and attached.get_filename() == report.name
    )
    assert attached.get_payload(decode=True) == report.read_bytes()
    assert run("mail:status").strip() == "ID State"

    # Upgrade an existing queue before inserting or exporting an envelope.
    path = app / "mail-upgrade.sqlite3"
    options = {"LEAVES_DATABASE": str(path)}
    with sqlite3.connect(path) as db:
        db.execute(
            "CREATE TABLE leaves_mail (id INTEGER PRIMARY KEY AUTOINCREMENT, message TEXT NOT NULL, claimed INTEGER NOT NULL DEFAULT 0)"
        )
        db.execute(
            "INSERT INTO leaves_mail(message,claimed) VALUES (?,2)", (message.decode(),)
        )
    run("db:migrate", **options)
    run("db:migrate", **options)
    run("db:verify", **options)
    for bad in (
        ["a@example.invalid,"],
        ["a@example.invalid, ,b@example.invalid"],
        ["first@-example.invalid"],
        ["a..b@example.invalid"],
        ["a@example.invalid\r\nCc: bad@example.invalid"],
        ["a@example.invalid", "--cc= "],
        ["a@example.invalid", "--bcc="],
        ["a@example.invalid", "--cc=second@example.invalid", "--bcc=A@EXAMPLE.invalid"],
        [""],
        ["", "--bcc=bad@"],
        ["a@example.invalid", "--cc=bad\n"],
        [",".join(f"r{i}@example.invalid" for i in range(101))],
    ):
        run(
            "mail:queue",
            bad[0],
            "Report",
            "Message",
            *bad[1:],
            success=False,
            **options,
        )
    assert run("mail:status", **options) == "ID State\n1 held\n"
    recipients = [
        "a@example.invalid",
        "second@example.invalid",
        "editor@example.invalid",
        "archive@example.invalid",
        "secret@example.invalid",
    ]
    subprocess.run(
        [
            CLI,
            "mail:queue",
            ", ".join(recipients[:2]),
            "Team",
            "Read this",
            "--cc=" + recipients[2],
            f"--attach={report}",
            "--bcc=" + ",".join(recipients[3:]),
        ],
        cwd=project,
        env={**ENV, **options},
        check=True,
    )
    assert run("mail:status", **options) == "ID State\n1 held\n2 pending\n"
    with sqlite3.connect(path) as db:
        assert db.execute(
            "SELECT message, envelope, claimed, submitted FROM leaves_mail WHERE id=1"
        ).fetchone() == (message.decode(), "", 2, "")
        assert db.execute(
            "SELECT count(*) FROM leaves_mail WHERE claimed=0"
        ).fetchone() == (0,)
    run("mail:export", **options)
    visible = exported.read_bytes()
    assert b"Bcc:" not in visible and all(
        x.encode() not in visible for x in recipients[3:]
    )
    spool.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > args.txt\ncat > received.eml\n')
    run("mail:deliver", LEAVES_SENDMAIL="/usr/bin/false", success=False, **options)
    assert run("mail:status", **options) == "ID State\n1 held\n2 pending\n"
    run("mail:deliver", LEAVES_SENDMAIL=str(spool), **options)
    assert (app / "args.txt").read_text().splitlines() == ["-i", "--", *recipients]
    assert (app / "received.eml").read_bytes() == visible
    delivered = BytesParser(policy=policy.default).parsebytes(visible)
    assert [a.addr_spec for a in delivered["To"].addresses] == recipients[:2]
    assert [a.addr_spec for a in delivered["Cc"].addresses] == recipients[2:3]
    assert (
        next(delivered.iter_attachments()).get_payload(decode=True)
        == report.read_bytes()
    )
    run("mail:confirm", "1", **options)
    addresses = [f"acct{i}@example.invalid" for i in range(100)]
    run("mail:queue", ",".join(addresses), "Report", "Body", **options)
    run("mail:deliver", LEAVES_SENDMAIL=str(spool), **options)
    assert (app / "args.txt").read_text().splitlines() == ["-i", "--", *addresses]
    assert max(map(len, (app / "received.eml").read_bytes().splitlines())) < 998
    assert run("mail:status", **options) == "ID State\n"
    print(
        "Upgraded SQLite mail queue, recipient validation, private export and sendmail handoff passed"
    )
    verify_callbacks(app, run)
    verify_interception(app, run)
    routes = run("routes")
    assert routes.count("GET /up\n") == 1
    assert "POST /savepoints/cancel" in routes
    assert "GET /posts" in routes
    assert "GET /posts/:post_id/replies/new" in routes
    assert "GET /posts/:post_id/replies/:id" not in routes
    assert "PATCH /review/posts/:post_id/replies/:id" in routes
    assert "DELETE /review/posts/:post_id/replies/:id" not in routes
    assert "GET /replies/new" not in routes
    assert "down" in run("db:migrate:status")
    assert "Applied 4" in run("db:migrate")
    assert "Applied 0" in run("db:migrate")
    with sqlite3.connect(app / "development.sqlite3") as db:
        db.execute("INSERT INTO leaves_cache VALUES ('key','value',1)")
    run("cache:write", "hello", "world", "0", success=False)
    run("cache:write", "hello", "world", "60")
    assert run("cache:read", "hello").strip() == "world"
    run("cache:delete", "hello")
    run("cache:read", "hello", success=False)
    run("cache:clear")
    with sqlite3.connect(app / "development.sqlite3") as db:
        assert db.execute("SELECT count(*) FROM leaves_cache").fetchone()[0] == 0
    assert "Rolled back index_views" in run("db:rollback")
    assert "down  4" in run("db:migrate:status")
    assert "create_replies" in run("db:rollback")
    with sqlite3.connect(app / "development.sqlite3") as db:
        assert not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name = 'leaves_live_replies'"
        ).fetchone()
    run("db:migrate")
    run("db:verify")
    run("broadcast", "UnknownChannel", success=False)
    run("broadcast", "PostsChannel", "4000000", success=False)
    run("broadcast", "ManualChannel", "1", success=False)
    run("publish", "UnknownChannel", "{}", success=False)
    run("publish", "PostsChannel", "4000000", "{}", success=False)
    run("publish", "ManualChannel", "1", "{}", success=False)
    run("publish", "ManualChannel", "0", "{}", success=False)
    run("publish", "ManualChannel", "bad JSON", success=False)
    run("publish", "ManualChannel", json.dumps("x" * 4095), success=False)
    run("publish", "ManualChannel", json.dumps("x" * 4094))
    with sqlite3.connect(app / "development.sqlite3") as db:
        head = db.execute(
            "SELECT seq FROM leaves_streams WHERE name='@messages'"
        ).fetchone()[0]
        assert db.execute(
            "SELECT length(payload) FROM leaves_messages WHERE seq=?", (head,)
        ).fetchone() == (4096,)
        db.execute("DELETE FROM leaves_streams WHERE name='@messages'")
    run("db:verify", success=False)
    with sqlite3.connect(app / "development.sqlite3") as db:
        db.execute("INSERT INTO leaves_streams VALUES ('@messages',?)", (head,))
    run("db:verify")
    with sqlite3.connect(app / "development.sqlite3") as db:
        db.execute("DROP TRIGGER leaves_record_posts_UPDATE")
    run("db:verify", success=False)
    run("db:migrate")
    run("db:verify")
    with sqlite3.connect(app / "development.sqlite3") as db:
        db.execute("DROP TRIGGER leaves_stream_posts_UPDATE")
    run("db:verify", success=False)
    run("db:migrate")
    run("db:verify")
    run("db:schema:dump")
    assert "idx_views" in (app / "db/schema.sql").read_text()
    (app / "db/seeds.sql").write_text("INSERT INTO comments (body) VALUES ('seed');")
    run("db:seed")
    run("jobs:every", "rename_comment", "regular", "0", success=False)
    run("jobs:every", "rename_comment", "regular", "60")
    assert "Recurring: 1" in run("jobs:status")
    with sqlite3.connect(app / "development.sqlite3") as db:
        db.execute("UPDATE leaves_schedules SET due=0")
    assert "Completed 1" in run("jobs:work")
    assert "Completed 0" in run("jobs:work")
    with sqlite3.connect(app / "development.sqlite3") as db:
        assert db.execute("SELECT body FROM comments").fetchone() == ("regular",)
    run("jobs:cancel", "rename_comment")
    assert "Recurring: 0" in run("jobs:status")
    run("jobs:enqueue", "rename_comment", "new")
    assert "Pending: 1" in run("jobs:status")
    run("jobs:work")
    assert "Pending: 0" in run("jobs:status")
    run("jobs:schedule", "rename_comment", "later", "-1", success=False)
    run("jobs:schedule", "rename_comment", "later", "3600")
    assert "Delayed: 1" in run("jobs:status")
    assert "Completed 0" in run("jobs:work")
    with sqlite3.connect(app / "development.sqlite3") as db:
        db.execute("UPDATE leaves_jobs SET run_at = 0")
    run("jobs:work")
    run("jobs:enqueue", "broken", "bad")
    run("jobs:enqueue", "rename_comment", "new")
    run("jobs:work", success=False)
    assert "Pending: 1" in run("jobs:status")
    with sqlite3.connect(app / "development.sqlite3") as db:
        assert db.execute("SELECT body FROM comments").fetchall() == [("new",)]
        assert db.execute("SELECT attempts FROM leaves_jobs").fetchone() == (1,)
    for _ in range(2):
        with sqlite3.connect(app / "development.sqlite3") as db:
            db.execute("UPDATE leaves_jobs SET run_at = 0")
        run("jobs:work", success=False)
    assert "Failed: 1" in run("jobs:status")
    assert "Retried 1" in run("jobs:retry")
    with sqlite3.connect(app / "development.sqlite3") as db:
        db.execute("UPDATE schema_migrations SET checksum='changed' WHERE version=4")
    run("db:verify", success=False)
    run("db:rollback", success=False)
    for command in [
        "db:prepare",
        "db:version",
        "db:abort_if_pending_migrations",
        "db:migrate:redo",
    ]:
        run(command, success=False)
    assert "idx_views" in (app / "db/schema.sql").read_text()
    with sqlite3.connect(app / "development.sqlite3") as db:
        assert db.execute(
            "SELECT name FROM sqlite_master WHERE name='idx_views'"
        ).fetchone()
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)


def check_optional_unique(port):
    parent = request(port, "POST", "/books", 201, {"title": "Appendix"})
    url = f"/books/{parent['id']}"
    sole = url + "/bookmark"
    first = request(port, "POST", "/bookmarks", 201, {"label": "Start"})
    second = request(port, "POST", "/bookmarks", 201, {"label": "End", "book_id": None})
    assert first["book_id"] is None and second["book_id"] is None
    assert first["cover_id"] is None
    one, two = (f"/bookmarks/{row['id']}" for row in (first, second))
    request(port, "GET", sole, 404)
    linked = request(port, "PATCH", one, 200, {"book_id": parent["id"]})
    assert request(port, "GET", sole, 200) == linked
    request(port, "PATCH", two, 409, {"book_id": parent["id"]})
    request(port, "DELETE", url, 409)
    request(
        port,
        "PATCH",
        url,
        404,
        {
            "bookmark_attributes": {
                "id": second["id"],
                "_replace": True,
                "label": "Wrong",
            }
        },
    )
    assert request(port, "GET", sole, 200) == linked
    request(
        port,
        "PATCH",
        url,
        200,
        {"bookmark_attributes": {"id": first["id"], "_replace": True, "label": "New"}},
    )
    request(port, "GET", one, 404)
    replacement = request(port, "GET", sole, 200)
    assert replacement["label"] == "New"
    request(port, "PATCH", sole, 422, {"book_id": None})
    detached = request(
        port, "PATCH", f"/bookmarks/{replacement['id']}", 200, {"book_id": None}
    )
    assert detached["book_id"] is None
    request(port, "GET", sole, 404)
    # A second optional parent in a nested form can be left blank.
    client = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        client.request("GET", url + "/edit", headers={"Accept": "text/html"})
        response = client.getresponse()
        assert response.status == 200
        assert (
            "data-optional name='bookmark_attributes[cover_id]'"
            in response.read().decode()
        )
        data = {
            "_method": "patch",
            "title": "Appendix",
            "bookmark_attributes[_new]": "1",
            "bookmark_attributes[label]": "Fold",
            "bookmark_attributes[cover_id]": "",
        }
        client.request(
            "POST",
            url,
            urlencode(data),
            {
                "Origin": f"http://127.0.0.1:{port}",
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )
        response = client.getresponse()
        assert response.status == 303, response.read()
        response.read()
    finally:
        client.close()
    bookmark = request(port, "GET", sole, 200)
    assert bookmark["label"] == "Fold" and bookmark["cover_id"] is None
    request(port, "DELETE", sole, 204)
    request(port, "DELETE", url, 204)
    assert request(port, "GET", two, 200) == second
    print(
        "Optional unique links, scoped replacement, deletion restrictions and nested forms passed"
    )


def check_source_rollback(app):
    with server(app) as port:
        book = request(port, "POST", "/books", 201, {"title": "Sources"})
        url = f"/books/{book['id']}"
        pair = {"subject_type": "Book", "subject_id": book["id"]}
        data = {**pair, "origin_type": "Book", "origin_id": book["id"]}
        saved = request(port, "POST", "/links", 201, data)
        request(port, "DELETE", url, 409)
        assert request(port, "GET", "/links/1", 200) == saved

    # Rolling back the second association must preserve the first and its triggers.
    def task(action):
        return subprocess.check_output(["./app-server", action], cwd=app, text=True)

    assert "add_subject_to_links" in task("db:rollback")
    with sqlite3.connect(app / "development.sqlite3") as db:
        db.execute("PRAGMA foreign_keys=ON")
        assert db.execute("SELECT origin_type,origin_id FROM links").fetchone() == (
            "Book",
            book["id"],
        )
        assert "subject_id" not in {
            r[1] for r in db.execute("PRAGMA table_xinfo(links)")
        }
        db.execute("DELETE FROM books WHERE id=?", (book["id"],))
        assert db.execute("SELECT origin_type,origin_id FROM links").fetchone() == (
            None,
            None,
        )
    assert "Applied 1" in task("db:migrate")
    task("db:verify")
    with server(app) as port:
        assert request(port, "GET", "/links/1", 200) == {
            **dict.fromkeys(data),
            "id": saved["id"],
        }


def check_automatic_replacement(app):
    subprocess.run([CLI, "new", app], check=True)
    for spec in (
        "scaffold Book title:string",
        "scaffold Cover book:references:unique color:string:unique",
        "scaffold Note cover:references body:text",
        "nested Book Cover --replace=auto",
        "scaffold Bookmark label:string book:references:unique:optional cover:references:optional:nullify",
        "routes Book Bookmark --singular",
        "nested Book Bookmark --replace=explicit --allow-destroy",
        "scaffold Link origin:polymorphic:Book,Cover:optional:nullify subject:polymorphic:Book,Cover:optional",
    ):
        subprocess.run([CLI, "g", *spec.split()], cwd=app, check=True)
    model = app / "app/models/covers.blood"
    signature = "pub fn on_change(phase: Phase, row: Record)"
    callback = """    if phase == .AfterCreate && row.color == "reject" { fail .Constraint }
    match phase {
        .AfterCommit { operation } | .AfterRollback { operation } => {
            let outcome = if phase is .AfterCommit { .. } { "commit" } else { "rollback" }
            let name = match operation { .Create => "create", .Update => "update", .Destroy => "destroy" }
            let events = app.cache_read("changes")? ?? ""
            app.cache_write("changes", "$events $outcome-$name-${row.color}", 3600)?
        },
        _ => {},
    }"""
    start = signature + " fails { sql.Error } {"
    source = model.read_text()
    assert source.count(start) == 1
    model.write_text(
        source.replace(
            start, signature + " needs { sql.Db } fails { sql.Error } {\n" + callback
        )
    )
    subprocess.run([CLI, "check"], cwd=app, check=True)
    subprocess.run(["blood", "build", "--dev", "-o", "app-server"], cwd=app, check=True)

    def events():
        return subprocess.check_output(
            ["./app-server", "cache:read", "changes"], cwd=app, text=True
        ).strip()

    parent = "/books/1"
    key = "cover_attributes"
    file = "/covers/1/attachment"
    with server(app) as port:
        for color in ("red", "blue"):
            request(
                port, "POST", "/books", 201, {"title": color, key: {"color": color}}
            )
        file_request(port, "PUT", 204, b"Cover art", path=file)
        before = request(port, "GET", "/covers", 200)
        revision = request(port, "GET", "/_leaves/revision", 200)
        # A new-child form opened before another editor added a cover.
        client = HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            data = {
                "_method": "patch",
                "title": "Stale",
                f"{key}[_new]": "1",
                f"{key}[color]": "stale",
            }
            client.request(
                "POST",
                parent,
                urlencode(data),
                {
                    "Origin": f"http://127.0.0.1:{port}",
                    "Content-Type": "application/x-www-form-urlencoded",
                },
            )
            reply = client.getresponse()
            assert reply.status == 422 and b"role='alert'" in reply.read()
        finally:
            client.close()
        for invalid in (
            {"_replace": False, "color": "missing ID"},
            {"id": 1, "_destroy": True},
        ):
            request(port, "PATCH", parent, 422, {key: invalid})
        request(
            port, "PATCH", parent, 409, {"title": "Duplicate", key: {"color": "blue"}}
        )
        assert events().endswith("rollback-destroy-red")
        request(
            port, "PATCH", parent, 409, {"title": "Callback", key: {"color": "reject"}}
        )
        assert events().endswith("rollback-destroy-red rollback-create-reject")
        assert request(port, "GET", "/_leaves/revision", 200) == revision
        assert request(port, "GET", "/covers", 200) == before
        assert request(port, "GET", parent, 200)["title"] == "red"
        assert file_request(port, "GET", 200, path=file)[0] == b"Cover art"
        note = request(port, "POST", "/notes", 201, {"cover_id": 1, "body": "Keep"})
        request(port, "PATCH", parent, 409, {key: {"color": "blocked"}})
        assert request(port, "GET", "/covers", 200) == before
        request(port, "DELETE", f"/notes/{note['id']}", 204)
        request(port, "PATCH", parent, 200, {key: {"id": 1, "color": "amber"}})
        assert events().endswith("commit-update-amber")
        assert file_request(port, "GET", 200, path=file)[0] == b"Cover art"
        request(port, "PUT", parent, 200, {"title": "New", key: {"color": "green"}})
        assert events().endswith("commit-destroy-amber commit-create-green")
    with server(app) as port:
        assert request(port, "GET", parent, 200)["title"] == "New"
        request(port, "GET", "/covers/1", 404)
        file_request(port, "GET", 404, path=file)
        other, saved = request(port, "GET", "/covers", 200)
        assert other == before[1]
        assert saved["book_id"] == 1 and saved["color"] == "green" and saved["id"] > 2
        file_request(port, "GET", 404, path=f"/covers/{saved['id']}/attachment")
        check_optional_unique(port)
    check_source_rollback(app)
    print(
        "Automatic replacement, stale forms, callbacks, attachment cleanup and rollback passed"
    )


def build_app(app, *flags):
    subprocess.run([CLI, "new", app, *flags], check=True)
    notice = app / "LICENSE.leaves"
    assert notice.read_bytes() == (CLI.parent / "LICENSE").read_bytes()
    assert not (app / "LICENSE").exists()
    notice.write_text("existing project notice")
    assert (
        subprocess.run([CLI, "new", app], check=False, capture_output=True).returncode
        != 0
    )
    assert notice.read_text() == "existing project notice"
    for resource in (
        "posts title:string:unique views:integer published:boolean",
        "comments body:string",
        "mailbox comments Comment body:body --receipt",
        "mailer NoticeMailer greeting plain",
        "scaffold Reply post:references body:text",
        "routes Post Reply --shallow",
        "routes Post Reply --prefix=/review --as=review_replies --except=destroy",
        "routes Reply --except=edit,new",
        "channel PostsChannel Post --record",
        "channel RepliesChannel Reply --record --editor-only",
        "channel ActivityChannel Post Comment",
        "channel ManualChannel",
        "channel StaffChannel --editor-only",
        "controller About",
    ):
        subprocess.run([CLI, "generate", *resource.split()], cwd=app, check=True)
    for args in [
        [
            "migration",
            "IndexViews",
            "CREATE INDEX idx_views ON posts(views)",
            "DROP INDEX idx_views",
        ],
        ["job", "RenameComment", "UPDATE comments SET body = ?"],
        ["job", "Broken", "UPDATE absent_table SET body = ?"],
    ]:
        subprocess.run([CLI, "g", *args], cwd=app, check=True)
    # Exercise a real model extension through the generated controller.
    (
        app / "app/channels/manual_channel.blood"
    ).write_text("""namespace app.manual_channel

@derive(std.Json)
priv struct Message { body: str }

pub fn receive(mut tx: app.Transaction, event: app.ChannelAction) -> str needs { sql.Db } fails { sql.Error, http.Answered } {
    let input = std.json.decode<Message>(event.data) ?? fail app.reject(422)
    let saved = app.resource_comments.create_in(mut tx, app.resource_comments.Input { body: "${event.user} ${input.body}" })?
    app.broadcast("ManualChannel")?
    let _ = tx.publish("ManualChannel", std.json.encode(saved))?
    let _ = tx.publish("StaffChannel", std.json.encode("confirmed"))?
    if input.body == "abort" { fail app.reject(422) }
    if input.body == "invalid" { return "bad reply" }
    std.json.encode(saved)
}
""")
    subprocess.run(
        [CLI, "g", "action", "ManualChannel", "receive", "body"], cwd=app, check=True
    )
    model = app / "app/models/posts.blood"
    marker = "    if phase == .BeforeSave"
    assert model.read_text().count(marker) == 1
    hook = """    let event = match phase {
        .AfterCommit { operation } | .AfterRollback { operation } => {
            let action = match operation {
                .Create => "create", .Update => "update", .Destroy => "destroy",
            }
            let state = if phase is .AfterCommit { .. } { "commit" } else { "rollback" }
            if state == "rollback" && row.views == 27 { fail .Constraint }
            if state == "commit" && operation == .Update && row.views == 14 { fail .Constraint }
            let outcomes = app.cache_read("outcomes")? ?? ""
            app.cache_write("outcomes", "$outcomes $state-$action-${row.views}", 3600)?
            return
        },
        .BeforeSave => "save", .BeforeCreate => "create", .AfterCreate => "created",
        .BeforeUpdate => "update", .AfterUpdate => "updated", .AfterSave => "saved",
        .BeforeDestroy => "destroy", .AfterDestroy => "destroyed",
    }
    let previous = app.cache_read("events")? ?? ""
    app.cache_write("events", "$previous $event", 3600)?
    if phase == .AfterUpdate { app.broadcast("ManualChannel")? }
    if phase == .AfterUpdate && row.views == 13 { fail .Constraint }
    if phase == .BeforeDestroy && row.title == "Bulk 35" { fail .Constraint }
    if phase == .AfterCreate && row.id <= 0 { fail .Constraint }
"""
    model.write_text(
        model.read_text()
        .replace(
            "on_change(phase: Phase, row: Record) fails",
            "on_change(phase: Phase, row: Record) needs { sql.Db } fails",
        )
        .replace(marker, hook + marker)
    )
    custom = app / "config/custom.blood"
    batch = """    if req.route_id == CUSTOM_BASE + 1 || req.route_id == CUSTOM_BASE + 2 {
        transaction(|mut tx: Transaction| -> () {
            let post = resource_posts.create_in(mut tx, resource_posts.Input {
                title: "Batch", views: 1, published: false,
            })?
            let _ = resource_posts.patch_in(mut tx, post.id, resource_posts.Patch { views: .Set(9) })?
            tx.expire("events")
            if req.route_id == CUSTOM_BASE + 2 {
                let _ = (try resource_posts.destroy_in(mut tx, 999999)).ok()
            }
        })?
        return http.Response.no_content()
    }
"""
    (app / "config/mail_actions.blood").write_bytes(
        Path(__file__).with_name("mail_actions.in").read_bytes()
    )
    (app / "config/mail_hooks.blood").write_bytes(
        Path(__file__).with_name("mail_hooks.in").read_bytes()
    )
    (app / "config/mail_callbacks.blood").write_bytes(
        Path(__file__).with_name("mail_callbacks.in").read_bytes()
    )
    (app / "app/savepoint_cases.blood").write_text(
        (CLI.parent / "tests/savepoints.in").read_text()
    )
    (app / "app/link_cases.blood").write_text(
        (CLI.parent / "tests/route_helpers.in").read_text()
    )
    endpoints = (
        "batch",
        "cancel",
        "savepoints",
        "savepoints/cancel",
        "savepoints/broken",
    )
    additions = "".join(
        f'        Endpoint {{ method: .Post, path: "/{path}", id: CUSTOM_BASE + {i} }},\n'
        for i, path in enumerate(endpoints, 1)
    )
    additions += '        Endpoint { method: .Get, path: "/reply-links/{id}", id: CUSTOM_BASE + 6 },\n'
    for i, name in enumerate(
        (
            "update",
            "delete-page",
            "reject",
            "destroy",
            "duplicate",
            "clear",
            "insert",
            "strict",
            "upsert",
        ),
        7,
    ):
        additions += f'        Endpoint {{ method: .Post, path: "/bulk/{name}", id: CUSTOM_BASE + {i} }},\n'
    batch += """    if req.route_id == CUSTOM_BASE + 7 {
        let q = resource_posts.scope().filter("published", sql.bool(false))?.order("views", true)?.page(2, 1)?
        return http.Response.json(200, q.update_all(.{ published: .Set(true), views: .Set(13) })?)
    }
    if req.route_id == CUSTOM_BASE + 8 {
        let q = resource_posts.scope().filter("published", sql.bool(false))?.order("views", true)?.page(1, 1)?
        return http.Response.json(200, q.delete_all()?)
    }
    if req.route_id == CUSTOM_BASE + 9 {
        let q = resource_posts.scope().filter("published", sql.bool(false))?
        return http.Response.json(200, q.destroy_all()?)
    }
    if req.route_id == CUSTOM_BASE + 10 {
        let q = resource_posts.scope().filter("published", sql.bool(true))?.order("id", true)?
        return http.Response.json(200, q.destroy_all()?)
    }
    if req.route_id == CUSTOM_BASE + 11 {
        return http.Response.json(200, resource_posts.scope().update_all(.{ title: .Set("Duplicate") })?)
    }
    if req.route_id == CUSTOM_BASE + 12 {
        let q = resource_posts.scope().filter("published", sql.bool(false))?
        return http.Response.json(200, q.delete_all()?)
    }
    if req.route_id >= CUSTOM_BASE + 13 && req.route_id <= CUSTOM_BASE + 15 {
        let rows = req.json<Vec<resource_posts.Input>>()?
        let saved = if req.route_id == CUSTOM_BASE + 13 { resource_posts.insert_all(rows.view_of())? }
            else if req.route_id == CUSTOM_BASE + 14 { resource_posts.insert_all_strict(rows.view_of())? }
            else { resource_posts.upsert_all(rows.view_of(), ["title"], ["views"])? }
        return http.Response.json(200, saved)
    }
    if req.route_id == CUSTOM_BASE + 6 {
        return reply_links(std.num.parse_i64(req.param(0) ?? "") ?? fail .NotFound)?
    }
    if req.route_id >= CUSTOM_BASE + 3 {
        test_savepoints(req.route_id)?
        return http.Response.no_content()
    }
"""
    custom.write_text(
        custom.read_text()
        .replace("    ]", additions + "    ]")
        .replace("fails { sql.Error }", "fails { sql.Error, http.Answered }")
        .replace("    fail .NotFound", batch + "    fail .NotFound")
    )
    build_assets(app, CLI)
    subprocess.run([CLI, "check"], cwd=app, check=True)
    subprocess.run(["blood", "build", "--dev", "-o", "app-server"], cwd=app, check=True)


def check_host_routes(app):
    subprocess.run([CLI, "new", app], check=True)
    for spec in (
        "scaffold Post title:string",
        "scaffold Reply post:references body:text",
        "routes Post --host=editor.example.org",
        "routes Post --prefix=/api --host=*.example.org --only=index,show",
        "routes Reply --prefix=/loop --host=[::1] --only=index",
        "routes Post Reply --prefix=/review --as=desk --host=desk.example.org",
        "routes Post Reply --prefix=/review --as=read --subdomain=read --tld-length=2 --only=index,show",
    ):
        subprocess.run([CLI, "g", *spec.split()], cwd=app, check=True)
    custom = app / "config/custom.blood"
    endpoints = """        Endpoint { method: .Get, path: "/stories/{id}", id: CUSTOM_BASE + 1 },
        Endpoint { method: .Get, path: "/stories/{id}", id: CUSTOM_BASE + 2, rule: HostRule { host: "full.example.org" } },
"""
    handlers = """    if req.route_id == CUSTOM_BASE + 1 || req.route_id == CUSTOM_BASE + 2 {
        let row = resource_posts.find(std.num.parse_i64(req.param(0) ?? "") ?? fail .NotFound)?
        if req.route_id == CUSTOM_BASE + 1 { return http.Response.json(200, row.title) }
        return http.Response.json(200, row)
    }
"""
    custom.write_text(
        custom.read_text()
        .replace("    ]", endpoints + "    ]")
        .replace("    fail .NotFound", handlers + "    fail .NotFound")
    )
    (app / "test/host_links.blood").write_text("""namespace app
test "edit links follow a host and the actions on that host" {
    provide { std.sys.Clock.Live, std.sys.Random.Live, sql.sqlite.Memory } {
        let _ = migrate()?
        let post = resource_posts.create(resource_posts.Input { title: "Book" })?
        let reply = resource_replies.create(resource_replies.Input { post_id: post.id, body: "Hi" })?
        let review = RouteOptions { prefix: "/review", ..under(post) }
        let read = "http://read.example.co.uk:3000"
        let edit = "http://desk.example.org:3000"
        let desk = RouteOptions { host: "desk.example.org", ..review.clone() }
        assert polymorphic_url(reply, read, review)? == "$read/review/posts/1/replies/1"
        assert polymorphic_url(reply, edit, RouteOptions { action: .Some(.Edit), ..review.clone() })? == "$edit/review/posts/1/replies/1/edit"
        assert (try polymorphic_url(reply, read, RouteOptions { action: .Some(.Edit), ..review.clone() })).is_err()
        assert (try polymorphic_url(reply, "https://other.example", review)).is_err()
        assert (try polymorphic_url(reply, read, desk)).is_err()
        let url = edit_polymorphic_url(reply, "http://desk.example.org:3000", review)?
        assert url == "http://desk.example.org:3000/review/posts/1/replies/1/edit"
        assert (try edit_polymorphic_url(reply, "http://read.example.co.uk:3000", review)).is_err()
        assert (try edit_polymorphic_url(reply, "http://other.example.org", review)).is_err()
    }
}
""")
    subprocess.run([CLI, "test"], cwd=app, check=True)
    subprocess.run(["blood", "build", "--dev", "-o", "app-server"], cwd=app, check=True)
    subprocess.run(["./app-server", "db:migrate"], cwd=app, check=True)
    routes = subprocess.check_output(["./app-server", "routes"], cwd=app, text=True)
    assert "GET /posts/:id [host=editor.example.org]" in routes
    assert "GET /review/posts/:post_id/replies [subdomain=read tld_length=2]" in routes
    assert "GET /stories/{id} [host=full.example.org]" in routes
    with server(app) as port:
        editor = f"EDITOR.example.org:{port}"
        other = "other.example.org"
        forged = {"Host": other, "X-Forwarded-Host": editor, "X-Leaves-Host": editor}
        assert "/posts" in request(port, "GET", "/", 200, Host=editor)
        assert "/posts" not in request(port, "GET", "/", 200, **forged)
        request(port, "POST", "/posts", 404, {"title": "Wrong"}, **forged)
        post = request(port, "POST", "/posts", 201, {"title": "First"}, Host=editor)
        assert request(port, "GET", "/posts", 200, Host="editor.example.org.") == [post]
        for path in ("/posts", "/posts/1", "/posts/1/edit", "/posts/1/attachment"):
            request(port, "GET", path, 404, **forged)
        request(port, "DELETE", "/posts/1", 404, **forged)
        assert request(port, "GET", "/stories/1", 200, Host=other) == post["title"]
        assert request(port, "GET", "/stories/1", 200, Host="full.example.org") == post
        assert request(port, "GET", "/api/posts", 200, Host=other) == [post]
        for host in ("example.org", "x.y.example.org", "any.example.org.wrong"):
            request(port, "GET", "/api/posts", 404, Host=host)
        path = "/review/posts/1/replies"
        reply = request(
            port, "POST", path, 201, {"body": "Hello"}, Host="desk.example.org"
        )
        read = "read.example.co.uk"
        assert request(port, "GET", path, 200, Host=read) == [reply]
        request(port, "POST", path, 404, {"body": "Wrong"}, Host=read)
        for host in ("x.read.example.co.uk", "read.example.uk", "127.0.0.1", other):
            request(port, "GET", path, 404, Host=host)
        assert request(
            port, "GET", "/loop/replies", 200, Host="[0:0:0:0:0:0:0:1]:80"
        ) == [reply]
        request(port, "GET", "/loop/replies", 404, Host="[::2]")
    print("Host rules, custom endpoints, attachments, IPv6 and subdomains passed")


def check_nested_paths(app, port):
    routes = subprocess.check_output(
        ["./app-server", "routes"], cwd=app, env=ENV, text=True
    )
    pattern = "/api/projects/:project_id/briefs/:brief_id/marks/:mark_id/reviews"
    assert f"GET {pattern}/:id/edit\n" in routes
    assert f"DELETE {pattern}/:id\n" not in routes
    assert "GET /team/projects/:project_id/briefs/:brief_id/marks/:id\n" not in routes
    first = request(port, "POST", "/projects", 201, {"name": "Art"})["id"]
    other = request(port, "POST", "/projects", 201, {"name": "Other"})["id"]
    brief = request(
        port, "POST", "/briefs", 201, {"project_id": first, "summary": "Plate"}
    )
    path = f"/projects/{first}/briefs/{brief['id']}"
    wrong = f"/projects/{other}/briefs/{brief['id']}"
    mark = request(port, "POST", path + "/marks", 201, {"title": "Print"})
    assert mark["subject_id"] == brief["id"] and mark["subject_type"] == "Brief"
    request(port, "POST", "/team" + wrong + "/marks", 404, {"title": "Hidden"})
    request(
        port,
        "POST",
        "/team" + path + "/marks",
        201,
        {"title": "Short"},
        location=f"/marks/{mark['id'] + 1}",
    )
    request(port, "GET", f"/team{path}/marks/{mark['id']}", 404)
    same_id = request(
        port,
        "POST",
        "/marks",
        201,
        {"title": "Other type", "subject_type": "Project", "subject_id": brief["id"]},
    )
    reviews = f"/api{path}/marks/{mark['id']}/reviews"
    request(
        port,
        "POST",
        f"/api{path}/marks/{same_id['id']}/reviews",
        404,
        {"body": "Other type"},
    )
    review = request(port, "POST", reviews, 201, {"body": "Approved"})
    assert request(port, "GET", reviews + "?batch=1", 200) == {
        "records": [review],
        "next": None,
    }
    request(port, "GET", f"/api{path}/marks/{same_id['id']}/reviews?batch=1", 404)
    assert request(port, "GET", reviews + "?pluck=mark_id,body", 200) == [
        [mark["id"], "Approved"]
    ]
    request(port, "GET", f"/api{path}/marks/{same_id['id']}/reviews?result=count", 404)
    item = f"{reviews}/{review['id']}"
    request(port, "PATCH", item, 200, {"body": "Updated"})
    request(port, "DELETE", item, 405)
    request(
        port, "POST", path + "/cover", 201, {"title": "Cover"}, location=path + "/cover"
    )
    request(port, "GET", wrong + "/cover", 404)
    assert request(port, "GET", path + "/cover", 200)["brief_id"] == brief["id"]
    request(
        port,
        "PATCH",
        f"/briefs/{brief['id']}",
        200,
        {"project_id": other, "lock_version": 0},
    )
    request(port, "GET", item, 404)
    request(port, "PATCH", item, 404, {"body": "Stale"})
    request(port, "GET", reviews + "?pick=id", 404)
    assert (
        request(port, "GET", reviews.replace(path, wrong) + "?pick=id", 200)
        == review["id"]
    )
    request(port, "DELETE", path + "/cover", 404)
    assert request(port, "GET", item.replace(path, wrong), 200)["body"] == "Updated"
    request(port, "DELETE", wrong + "/cover", 204)
    print(
        "Three parent IDs, polymorphic intermediates, filters, shallow and singular routes passed"
    )


def check_join_models(app):
    subprocess.run([CLI, "new", app], check=True)
    for model in (
        ["Post", "title:string", "body:rich_text"],
        ["Topic", "name:string"],
        ["Tagging", "post:references", "topic:references", "--join"],
        [
            "Mention",
            "post:references",
            "topic:references",
            "summary:string",
            "written:date",
            "--join",
        ],
        [
            "Category",
            "post:references",
            "topic:references",
            "label:string:default=Guest's choice",
            "enabled:boolean:default=true",
            "--join",
        ],
        ["Invoice", "number:integer", "--lock"],
        ["Label", "name:string", "subject:polymorphic:Post,Topic"],
        ["Clipping", "body:text", "post:references:optional:nullify"],
    ):
        subprocess.run([CLI, "g", "model", *model], cwd=app, check=True)
    for args in (
        [
            "join_fields",
            "Tagging",
            "post:references",
            "topic:references",
            "context:string:default=Related",
            "priority:integer:default=3",
        ],
        [
            "scaffold",
            "Reading",
            "value:decimal:32:12:unique",
            "ratio:decimal:3:3",
            "count:decimal:5:0",
        ],
        ["scaffold", "Project", "name:string", "--lock"],
        [
            "scaffold",
            "Brief",
            "project:references:unique",
            "summary:rich_text",
            "--lock",
        ],
        ["routes", "Project", "Brief", "--singular"],
        ["nested", "Project", "Brief", "--replace=explicit", "--allow-destroy"],
        ["scaffold", "Mark", "title:string", "subject:polymorphic:Project,Brief"],
        ["scaffold", "Review", "mark:references", "body:text"],
        ["scaffold", "Cover", "brief:references:unique", "title:string"],
        ["routes", "Project", "Brief", "Cover", "--singular"],
        ["routes", "Project", "Brief", "Mark", "--via=subject"],
        ["routes", "Project", "Brief", "Mark:subject", "--prefix=/team", "--shallow"],
        [
            "routes",
            "Project",
            "Brief",
            "Mark:subject",
            "Review",
            "--prefix=/api",
            "--as=activity",
            "--except=destroy",
        ],
        ["through", "Post", "Tagging", "Topic", "Tagging", "Post"],
        [
            "through",
            "Post",
            "Tagging",
            "Topic",
            "Tagging",
            "Post",
            "--as=peers",
            "--distinct",
        ],
        ["through", "Topic", "Tagging", "Post", "Label:subject"],
        ["through", "Label", "Post:subject", "Tagging", "Topic"],
        ["through", "Clipping", "Post", "Tagging", "Topic"],
    ):
        subprocess.run([CLI, "g", *args], cwd=app, check=True)
    (app / "test/locking_tests.blood").write_bytes(
        Path(__file__).with_name("locking.in").read_bytes()
    )
    (app / "test/through_tests.blood").write_bytes(
        Path(__file__).with_name("through.in").read_bytes()
    )
    (app / "config/translations.blood").write_bytes(
        Path(__file__).with_name("locales.in").read_bytes()
    )
    subprocess.run([CLI, "test"], cwd=app, check=True)
    print(
        "Join models without controllers, bidirectional preload and replacement passed"
    )
    subprocess.run(["blood", "build", "--dev", "-o", "app-server"], cwd=app, check=True)
    with server(app) as port:
        data = {
            "value": "9007199254740993.123456789011",
            "ratio": "-0.097",
            "count": "00007",
        }
        row = request(port, "POST", "/readings", 201, data)
        assert row["value"] == data["value"] and row["count"] == "7"
        for invalid in [
            {"value": 1.25},
            {"ratio": "1.000"},
            {"ratio": "0.0001"},
            {"count": "-100000"},
            {"count": "0.0"},
        ]:
            request(port, "PATCH", "/readings/1", 422, invalid)
        assert request(port, "GET", "/readings/1", 200) == row
        fields = {"value": "2.50", "ratio": "-0", "count": "-98"}
        updated = request(port, "PATCH", "/readings/1", 200, fields)
        assert updated == {
            "id": 1,
            "value": "2.500000000000",
            "ratio": "0.000",
            "count": "-98",
        }
        request(port, "POST", "/readings", 409, {**data, "value": "02.5"})
        assert request(port, "GET", "/readings", 200) == [updated]
        print("Decimal normalization, uniqueness and partial updates passed")
        for value, ratio, count in [
            ("9007199254740993.123456789011", "0.5", "5"),
            ("-9007199254740993.123456789010", "0.5", "6"),
            ("3", "-0.5", "15"),
            ("4", "0.75", "1"),
        ]:
            request(
                port,
                "POST",
                "/readings",
                201,
                {"value": value, "ratio": ratio, "count": count},
            )
        path = "/readings?group=ratio&stats=ratio&sort=sum%5Bcount%5D&direction=desc"
        exact = path + "&min_sum%5Bvalue%5D=0.000000000001&max_sum%5Bvalue%5D=3"
        rows = request(port, "GET", exact, 200)
        assert [r["key"][0] for r in rows] == ["-0.500", "0.500", "0.000"]
        assert rows[1]["stats"]["sum"] == "1.000"
        assert request(port, "GET", exact + "&offset=1&limit=1", 200) == rows[1:2]
        assert request(port, "GET", exact + "&min_sum=0.1", 200) == rows[1:2]
        assert request(port, "GET", exact.replace("000001&", "0000011&"), 200) == [
            rows[0],
            rows[2],
        ]
        print("Independent sum filters, sorting and decimal results passed")
        selected = "/readings?sort=value&direction=desc&"
        assert request(port, "GET", selected + "pick=value", 200) == data["value"]
        assert request(port, "GET", selected + "pluck=ratio,value&limit=1", 200) == [
            ["0.500", data["value"]]
        ]
        request(port, "GET", selected + "stats=value&pick=value", 400)
        request(port, "GET", exact + "&result=count", 400)
        for order in ["value", "ratio", "count", "id"]:
            for direction in ("asc", "desc"):
                url = f"/readings?sort={order}&direction={direction}"
                rows = request(port, "GET", url, 200)
                for page, expected in [
                    ("", rows),
                    ("&offset=1&limit=2", rows[1:3]),
                    ("&offset=3", rows[3:]),
                    ("&limit=0", []),
                    ("&offset=9223372036854775807", []),
                ]:
                    path = url + page + "&result="
                    assert request(port, "GET", path + "first", 200) == (
                        expected[0] if expected else None
                    )
                    assert request(port, "GET", path + "last", 200) == (
                        expected[-1] if expected else None
                    )
                    assert request(port, "GET", path + "ids", 200) == [
                        item["id"] for item in expected
                    ]
        parent = request(
            port,
            "POST",
            "/projects",
            201,
            {"name": "First", "brief_attributes": {"summary": "Initial"}},
        )
        path = f"/projects/{parent['id']}"
        ref = path + "/brief"
        first = request(port, "GET", ref, 200)
        request(
            port,
            "PATCH",
            path,
            409,
            {
                "name": "Stale",
                "lock_version": 0,
                "brief_attributes": {
                    "id": first["id"],
                    "_replace": True,
                    "lock_version": 1,
                    "summary": "Discard",
                },
            },
        )
        assert request(port, "GET", path, 200) == parent
        request(
            port,
            "PATCH",
            path,
            200,
            {
                "name": "Second",
                "lock_version": 0,
                "brief_attributes": {
                    "id": first["id"],
                    "_replace": True,
                    "lock_version": 0,
                    "summary": "Second",
                },
            },
        )
        current = request(port, "GET", ref, 200)
        assert (
            current["id"] != first["id"]
            and current["lock_version"] == first["lock_version"] == 0
        )
        request(port, "PATCH", ref, 422, {"summary": "Blind", "lock_version": 0})
        request(
            port,
            "PATCH",
            ref,
            409,
            {"summary": "Old", "lock_version": 0, "_record_id": first["id"]},
        )
        request(port, "DELETE", ref + f"?lock_version=0&_record_id={first['id']}", 409)
        assert request(port, "GET", ref, 200) == current
        edited = request(
            port,
            "PATCH",
            ref,
            200,
            {"summary": "Saved", "lock_version": 0, "_record_id": current["id"]},
        )
        assert edited["lock_version"] == 1
        request(
            port, "DELETE", ref + f"?lock_version=1&_record_id={current['id']}", 204
        )
        check_nested_paths(app, port)
    print("Versioned models and singular replacement conflicts passed")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        app = Path(tmp) / "blog"
        build_app(app)
        verify_preparation(app)
        actions = Path(tmp) / "mail-actions"
        (actions / "db").mkdir(parents=True)
        (actions / "app-server").symlink_to(app / "app-server")
        verify_mail_actions(actions)
        production = {
            "LEAVES_ENV": "production",
            "LEAVES_DATABASE": str(app / "prod.sqlite3"),
        }
        for command in ["server", "db:seed", "db:rollback"]:
            result = subprocess.run(
                ["./app-server", command],
                cwd=app,
                env={**ENV, **production},
                check=False,
                timeout=3,
                capture_output=True,
            )
            assert result.returncode != 0
        assert not (app / "prod.sqlite3").exists()
        subprocess.run(
            ["./app-server", "db:migrate"],
            cwd=app,
            env={**ENV, **production},
            check=True,
        )
        for options in [{}, {"LEAVES_BASIC_AUTH": "unavailable:password"}]:
            result = subprocess.run(
                ["./app-server"],
                cwd=app,
                env={**ENV, **production, **options},
                check=False,
                timeout=3,
                capture_output=True,
            )
            assert result.returncode != 0
        exercise(app)
        session_checks(app)
        check_automatic_replacement(Path(tmp) / "books")
        check_join_models(Path(tmp) / "library")
        check_host_routes(Path(tmp) / "hosts")
        with tempfile.TemporaryDirectory() as task_dir:
            tasks = Path(task_dir)
            (tasks / "db").mkdir()
            (tasks / "app-server").symlink_to(app / "app-server")
            verify_tasks(tasks, app)
        print("Integration checks passed")

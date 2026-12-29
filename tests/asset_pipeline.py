"""Exercise the CLI, exported manifest, view helpers and embedded asset routes."""

import hashlib
import json
import subprocess
from http.client import HTTPConnection


def build_assets(app, cli):
    src = app / "app/assets"
    output = app / "public/assets"
    manifest = output / ".manifest.json"
    generated = app / "config/assets.blood"
    images = src / "images"
    styles = src / "stylesheets"
    scripts = src / "javascripts"
    (images / "icons").mkdir()
    (styles / "theme").mkdir()
    icon = images / "icons/mark.svg"
    icon.write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
    (src / "fonts/label.woff2").write_bytes(bytes(range(256)) * 4)
    (images / ".hidden.svg").write_text("hidden")
    (images / "private.key").write_text("excluded")
    (styles / "theme/dark.css").write_text(
        """/* url(missing.png) */
a{background:url('../icons/mark.svg?v=1#art')}
b{src:url(/assets/label.woff2)}
c{background:url(data:image/png;base64,AAAA)}
d{background:url(https://example.org/a.png)}
e{content:"url(ignore)"}"""
    )
    css = styles / "application.css"
    css.write_text('@import "theme/dark.css";\n' + css.read_text())
    js = scripts / "application.js"
    js.write_text(
        """// LEAVES_ASSET_URL('ignored')
const icon = LEAVES_ASSET_URL("icons/mark.svg");
const other = RAILS_ASSET_URL('/icons/mark.svg');
const example = "LEAVES_ASSET_URL('missing')";
"""
    )

    def run(action="precompile", error=None):
        result = subprocess.run(
            [cli, "assets:" + action],
            cwd=app,
            capture_output=True,
            check=False,
            timeout=20,
        )
        if error:
            assert result.returncode and error in result.stderr, result.stderr
        else:
            assert result.returncode == 0, result.stderr

    run()
    first = json.loads(manifest.read_text())
    assert set(first) == {
        "application.css",
        "application.js",
        "icons/mark.svg",
        "theme/dark.css",
        "label.woff2",
        "leaves.js",
    }
    icon.write_text('<svg xmlns="http://www.w3.org/2000/svg"><path d="M0 0"/></svg>')
    run()
    second = json.loads(manifest.read_text())
    assert {key for key in first if first[key] == second[key]} == {
        "label.woff2",
        "leaves.js",
    }
    original = generated.read_bytes()
    run()
    assert generated.read_bytes() == original
    assert json.loads(manifest.read_text()) == second
    for path, content, diagnostic in [
        (styles / "bad.css", "a{src:url(no.woff)}", b"Unresolved"),
        (styles / "bad.css", '@import "bad.css";', b"Circular"),
        (images / "application.css", "body{}", b"Duplicate"),
        (scripts / "bad.js", "LEAVES_ASSET_URL(name)", b"quoted"),
    ]:
        path.write_text(content)
        run(error=diagnostic)
        path.unlink()
        assert generated.read_bytes() == original
        assert json.loads(manifest.read_text()) == second
    link = images / "outside.svg"
    link.symlink_to(app / "package.blood")
    run(error=b"Symbolic link")
    link.unlink()
    before = output / first["icons/mark.svg"]
    saved = before.read_bytes()
    before.write_text("modified by a user")
    run("clean", b"Refusing to remove")
    assert before.read_bytes() == b"modified by a user"
    before.write_bytes(saved)
    run("clean")
    assert not before.exists()
    assert all((output / f).is_file() for f in second.values())
    extra = output / "extra.css"
    extra.write_text("manual")
    run("clobber")
    assert extra.read_text() == "manual" and not manifest.exists()
    assert not any((output / f).exists() for f in second.values())
    run()
    assert json.loads(manifest.read_text()) == second
    about = app / "app/controllers/about_page.blood"
    about.write_text(
        about.read_text().replace(
            '"<h1>about</h1>"',
            '''"<h1>about</h1>${app.image_tag("icons/mark.svg", "<icon>") ?? "missing"}${app.stylesheet_link_tag("theme/dark.css") ?? "missing"}${app.asset_path("missing.svg") ?? "absent"}"''',
        )
    )


def check_assets(app, port):
    output = app / "public/assets"
    manifest = json.loads((output / ".manifest.json").read_text())

    def get(path, status=200, etag=""):
        client = HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            client.request("GET", path, headers={"If-None-Match": etag})
            res = client.getresponse()
            data = res.read()
            assert res.status == status, (path, res.status)
            return data, res.headers
        finally:
            client.close()

    page = get("/about")[0].decode()
    for name in (
        "application.css",
        "theme/dark.css",
        "application.js",
        "leaves.js",
        "icons/mark.svg",
    ):
        assert "/assets/" + manifest[name] in page
    assert "alt='&lt;icon&gt;'" in page and "absent" in page
    for logical, hashed in manifest.items():
        path = "/assets/" + hashed
        data, headers = get(path)
        digest = hashlib.sha256(data).hexdigest()
        assert data == (output / hashed).read_bytes() and digest in hashed
        assert headers["ETag"] == f'"{digest}"'
        assert headers["X-Content-Type-Options"] == "nosniff"
        assert headers["Cache-Control"] == "private, max-age=31536000, immutable"
        cached, h = get(path, 304, f'"stale", W/"{digest}"')
        assert not cached and h["ETag"] == headers["ETag"]
        if logical == "application.js":
            assert data.count(manifest["icons/mark.svg"].encode()) == 2
            assert b"LEAVES_ASSET_URL('missing')" in data
        if logical == "theme/dark.css":
            text = data.decode()
            assert manifest["icons/mark.svg"] + "?v=1#art" in text
            assert manifest["label.woff2"] in text
            assert "data:image/png" in text and "https://example.org/a.png" in text
        if logical == "label.woff2":
            assert (
                data == bytes(range(256)) * 4
                and headers["Content-Type"] == "font/woff2"
            )
    old, h = get("/assets/leaves.js")
    assert h["Cache-Control"] == "private, no-cache"
    assert old == (output / manifest["leaves.js"]).read_bytes()
    for bad in ("icons/mark.svg", "application.css", ".manifest.json", "private.key"):
        get("/assets/" + bad, 404)
    print("Asset compilation, dependency changes, cleanup and HTTP revalidation passed")

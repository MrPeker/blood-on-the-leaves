"""Exercise development rebuilds with a real compiler, listener and SQLite database."""

import base64
import secrets
import socket
import subprocess
import tempfile
import time
from http.client import HTTPConnection
from pathlib import Path

from integration import CLI, ENV, request

STATUS = "/_leaves/development"


def exercise(app, port, process, log, auth):
    def wait_for(check):
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError("Development server exited")
            try:
                result = check()
                if result:
                    return result
            except (ConnectionError, TimeoutError):
                # The replacement process binds the port after the previous one exits.
                pass
            time.sleep(0.2)
        raise TimeoutError("Development server did not reach the expected state")

    def status():
        return request(port, "GET", STATUS, 200, **auth)

    def page(path, expected=200, body=None, language="en"):
        client = HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            headers = {
                **auth,
                "Origin": f"http://127.0.0.1:{port}",
                "Accept": "text/html",
                "Accept-Language": language,
                "Content-Type": "application/x-www-form-urlencoded",
            }
            client.request("GET" if body is None else "POST", path, body, headers)
            response = client.getresponse()
            content = response.read().decode()
            assert response.status == expected, (path, response.status)
            if expected == 200 and not path.startswith("/assets/"):
                assert response.getheader("Cache-Control") == "no-store"
            return content
        finally:
            client.close()

    initial, original_css = wait_for(status)
    assert len(initial) == 128
    mailers = "/_leaves/mailers"
    welcome = mailers + "/user_mailer/welcome"
    for path in (STATUS, STATUS + ".js", mailers, welcome):
        request(port, "GET", path, 401)
    assert "location.reload()" in page(STATUS + ".js")
    assert welcome in page(mailers)
    assert "Hello, Ada." in page(welcome + "?view=text")
    assert "Hello, &lt;Ada&gt;." in page(welcome + "?view=text&value=%3CAda%3E")
    assert "Cannot render" in page(welcome + "?value=", 422)
    page(mailers + "/user_mailer/unknown", 404)

    assert f"data-leaves-build='{initial}'" in page("/about")
    translated = page("/about", language="tr-TR")
    assert "lang='tr'" in translated and f"data-leaves-build='{initial}'" in translated
    assert "data-leaves-build" not in page("/books", 422, "title=")
    record = request(port, "POST", "/books", 201, {"title": "Winter"}, **auth)

    css = app / "app/assets/stylesheets/application.css"
    with css.open("a") as handle:
        handle.write("\nbody { color: teal; }\n")
    wait_for(lambda: status()[1] != original_css)
    styled, next_css = status()
    assert styled[:64] == initial[:64] and styled[64:] != initial[64:]
    assert next_css in page("/about")
    assert "color: teal" in page(next_css)
    page(original_css, 404)

    controller = app / "app/controllers/about_page.blood"
    original = controller.read_text()
    controller.write_text("namespace app.page_about\npub fn index( {}\n")
    wait_for(
        lambda: (
            "Build failed. The previous version is still running." in log.read_text()
        )
    )
    assert status() == [styled, next_css]
    assert "<h1>about</h1>" in page("/about")
    controller.write_text(original.replace(">about<", ">New page<"))
    wait_for(lambda: status()[0][:64] != styled[:64])
    fixed = status()
    assert "<h1>New page</h1>" in page("/about")

    view = app / "app/views/mailers/user_mailer/welcome.blood"
    view.write_text(view.read_text().replace("Hello,", "Welcome,"))
    wait_for(lambda: status()[0][:64] != fixed[0][:64])
    fixed = status()
    assert "Welcome, Ada." in page(welcome + "?view=text")
    assert "Welcome, Ada." in page(welcome + "?view=text&value=Ada")

    # A callback edit applies to the selected action on the next build.
    actions = app / "config/mail_actions.blood"
    hook = "    if message.subject.trim().is_empty()"
    current = actions.read_text()
    assert current.count(hook) == 1
    actions.write_text(
        current.replace(
            hook,
            '    if action.path == "user_mailer/welcome" { message.body.push(" See you soon.") }\n'
            + hook,
        )
    )
    wait_for(lambda: status()[0][:64] != fixed[0][:64])
    fixed = status()
    assert "Welcome, Ada. See you soon." in page(welcome + "?view=text")
    assert "See you soon" not in page(mailers + "/user_mailer/follow_up?view=text")

    filters = app / "config/mail_hooks.blood"
    hook = "priv fn previewing_email(mut mail: OutgoingMail) fails { sql.Error } {"
    current = filters.read_text()
    assert current.count(hook) == 1
    filters.write_text(
        current.replace(
            hook,
            hook
            + '\n    if mail.message.mailer == "user_mailer/welcome" { mail.recipients = recipients("review@example.invalid", "copy@example.invalid", "blind@example.invalid")? }',
        )
    )
    wait_for(lambda: status()[0][:64] != fixed[0][:64])
    fixed = status()
    html = page(welcome + "?view=source")
    assert "review@example.invalid" in html and "copy@example.invalid" in html
    assert "blind@example.invalid" not in html
    assert "review@example.invalid" not in page(mailers + "/user_mailer/follow_up")

    # A valid program can fail before it binds its listener.
    main = app / "main.blood"
    working = main.read_text()
    marker = 'let action = std.sys.Env.arg(0) ?? "server"'
    assert marker in working
    main.write_text(
        working.replace(
            marker,
            "if std.sys.Env.arg(0).is_some() { fail std.Malformed { at: 0 } }\n        "
            + marker,
        )
    )
    wait_for(lambda: "Restarting the previous build." in log.read_text())
    assert wait_for(status) == fixed
    assert "<h1>New page</h1>" in page("/about")
    main.write_text(working)
    wait_for(lambda: status() != fixed)
    assert (
        request(port, "GET", f"/books/{record['id']}", 200, **auth)["title"] == "Winter"
    )


def run(directory):
    app = directory / "demo"
    subprocess.run([CLI, "new", app], env=ENV, check=True)
    for args in (
        ["scaffold", "Book", "title:string"],
        ["controller", "About"],
        ["mailer", "UserMailer", "welcome", "follow_up"],
    ):
        subprocess.run([CLI, "g", *args], cwd=app, env=ENV, check=True)
    for mode in ("production", "test"):
        result = subprocess.run(
            [CLI, "server", "--reload"],
            check=False,
            cwd=app,
            env={**ENV, "LEAVES_ENV": mode},
            capture_output=True,
            timeout=10,
        )
        assert (
            result.returncode == 2
            and b"requires a development application" in result.stderr
        )

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    pair = "tester:" + secrets.token_hex(12)
    auth = {"Authorization": "Basic " + base64.b64encode(pair.encode()).decode()}
    log = directory / "server.log"
    with log.open("w") as stream:
        process = subprocess.Popen(
            [CLI, "server", "-p", str(port)],
            cwd=app,
            env={**ENV, "LEAVES_BASIC_AUTH": pair},
            stdout=stream,
            stderr=subprocess.STDOUT,
        )
        try:
            exercise(app, port, process, log, auth)
        except Exception:
            print(log.read_text()[-3000:])
            raise
        finally:
            if process.poll() is None:
                process.terminate()
            exit_code = process.wait(timeout=15)
        assert exit_code == 0, exit_code
    assert not list((app / "tmp").glob("leaves-dev-*"))
    with socket.socket() as sock:
        assert sock.connect_ex(("127.0.0.1", port)) != 0


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as root:
        run(Path(root))
    print("Development rebuilds, authentication, recovery and shutdown passed.")

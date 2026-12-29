"""Exercise delivery from generated apps over loopback TLS. Never use a real relay."""

import base64
import secrets
import socket
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from email import policy
from email.parser import BytesParser
from http.client import HTTPConnection
from pathlib import Path

from integration import CLI, ENV

GATEWAY = CLI.with_name("leaves-gateway")
FROM = "leaves@example.invalid"
TO = "ada@example.invalid"


def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return str(sock.getsockname()[1])


def certificate(folder):
    cert, key = folder / "cert.pem", folder / "key.pem"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-noenc",
            "-days",
            "1",
            "-subj",
            "/CN=localhost",
            "-addext",
            "subjectAltName=IP:127.0.0.1",
            "-keyout",
            key,
            "-out",
            cert,
        ],
        env=ENV,
        capture_output=True,
        check=True,
    )
    return cert, key


@contextmanager
def relay(env, *, mode="starttls", result="ok", sender=FROM, recipient=TO):
    # This peer understands one SMTP transaction. It checks the order of
    # STARTTLS, authentication, envelope and DATA on the actual TCP connection.
    received = []
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(env["LEAVES_CERT"], env["LEAVES_KEY"])
    password = Path(env["LEAVES_SMTP_PASSWORD_FILE"]).read_bytes().strip()

    def accept():
        with listener.accept()[0] as sock:
            sock.settimeout(12)
            conn = sock
            reader = None

            def reply(value):
                conn.sendall(value + b"\r\n")

            def expect(value):
                assert reader.readline(1024) == value + b"\r\n", (
                    "Unexpected SMTP command"
                )

            def greet():
                reply(b"220 example.invalid ESMTP")
                expect(b"EHLO example.invalid")

            try:
                if mode == "starttls":
                    reader = conn.makefile("rb")
                    greet()
                    if result == "no-tls":
                        reply(b"250 example.invalid")
                        assert not reader.read(1)
                        return
                    reply(b"250-example.invalid\r\n250 STARTTLS")
                    expect(b"STARTTLS")
                    reply(b"220 ready")
                    reader.close()
                try:
                    conn = tls.wrap_socket(sock, server_side=True)
                except ssl.SSLError:
                    if result == "untrusted":
                        return
                    raise
                assert result != "untrusted"
                reader = conn.makefile("rb")
                if mode == "implicit":
                    greet()
                else:
                    expect(b"EHLO example.invalid")
                reply(b"250-example.invalid\r\n250 AUTH PLAIN")
                expect(b"AUTH PLAIN " + base64.b64encode(b"\x00user\x00" + password))
                if result == "bad-auth":
                    reply(b"535 authentication failed")
                    expect(b"*")
                    reply(b"501 canceled")
                    expect(b"QUIT")
                    reply(b"221 bye")
                    return
                reply(b"235 ok")
                expect(f"MAIL FROM:<{sender}>".encode())
                reply(b"250 sender")
                targets = [recipient] if isinstance(recipient, str) else recipient
                for index, address in enumerate(targets):
                    expect(f"RCPT TO:<{address}>".encode())
                    if result == "refused" or (
                        index == 1 and result in ("second-refused", "second-later")
                    ):
                        if result == "second-later":
                            reply(b"451 temporarily unavailable")
                        else:
                            reply(b"550 recipient unavailable")
                        # The worker must abandon the whole transaction before DATA.
                        assert reader.read(1) == b""
                        return
                    reply(b"250 recipient")
                expect(b"DATA")
                reply(b"354 start")
                data = bytearray()
                while True:
                    line = reader.readline(1001)
                    assert line.endswith(b"\r\n") and len(line) <= 1000
                    if line == b".\r\n":
                        break
                    data.extend(line.removeprefix(b"."))
                received.append(
                    BytesParser(policy=policy.default).parsebytes(bytes(data))
                )
                if result == "lost":
                    return
                if result == "later":
                    reply(b"451 temporarily unavailable")
                    return
                reply(b"250 accepted")
                if result != "lost-quit":
                    expect(b"QUIT")
                    reply(b"221 bye")
            finally:
                if reader:
                    reader.close()
                conn.close()

    with socket.socket() as listener, ThreadPoolExecutor(1) as pool:
        listener.bind(("127.0.0.1", 0))
        listener.settimeout(15)
        listener.listen()
        settings = {
            **env,
            "LEAVES_SMTP_TLS": mode,
            "LEAVES_SMTP_ADDR": f"127.0.0.1:{listener.getsockname()[1]}",
        }
        if result == "untrusted":
            del settings["LEAVES_SMTP_CA_FILE"]
        future = pool.submit(accept)
        yield settings, received
        future.result(timeout=20)


def verify_receipt(receipt, model, record):
    assert receipt["Subject"] == f"Record saved #{record}"
    assert receipt.get_content_type() == "multipart/alternative"
    plain, html = receipt.iter_parts()
    assert plain.get_content_type() == "text/plain"
    assert html.get_content_type() == "text/html"
    assert plain.get_content() == f"We saved your {model} as #{record}."
    assert (
        html.get_content()
        == f"<p>We saved your {model} as <strong>#{record}</strong>.</p>"
    )
    assert all(not part.defects for part in receipt.walk())


def verify_parts(run, status, app, folder, config):
    html, image, file, empty = [
        folder / x for x in ("body.html", "dot.png", "sample data.bin", "empty.txt")
    ]
    text = "İstanbul\n--=_Leaves_mixed\n.\nPrivate body"
    content = '<p>İstanbul</p><img src="cid:dot.png@leaves.invalid">'
    pixel = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
    )
    data = bytes(range(256)) * 800
    html.write_text(content)
    image.write_bytes(pixel)
    file.write_bytes(data)
    empty.touch()
    dangerous = folder / "bad\nname.pdf"
    dangerous.write_bytes(b"test")
    bad = folder / "bad.html"
    bad.write_bytes(b"\xff")
    alias = folder / "other.bin"
    alias.symlink_to(file)
    huge = folder / "large.dat"
    with huge.open("wb") as output:
        output.truncate(6 << 20)
    queue = ("mail:queue", TO, "Çay", text)
    for flags in [
        ["--extra=yes"],
        [f"--html={bad}"],
        [f"--html={empty}"],
        [f"--html={html}", f"--html={html}"],
        [f"--inline={image}"],
        [f"--html={html}", f"--inline={file}"],
        [f"--attach={file}", f"--attach={file}"],
        [f"--attach={dangerous}"],
        [f"--attach={alias}"],
        [f"--attach={folder}"],
        [f"--attach={huge}"],
        [f"--attach={folder / 'missing'}"],
    ]:
        run(*queue, *flags, ok=False)
    status("2 held", "3 failed")
    run(
        *queue,
        f"--inline={image}",
        f"--attach={file}",
        f"--html={html}",
        f"--attach={empty}",
    )
    status("2 held", "3 failed", "6 pending")
    file.write_bytes(b"changed")
    image.unlink()
    html.unlink()
    empty.unlink()

    def check(msg):
        assert msg["To"] == TO and msg["Subject"] == "Çay"
        assert msg.get_content_type() == "multipart/mixed"
        alt, binary, blank = msg.iter_parts()
        assert alt.get_content_type() == "multipart/alternative"
        plain, related = alt.iter_parts()
        assert plain.get_content_type() == "text/plain" and plain.get_content() == text
        assert (
            related.get_content_type() == "multipart/related"
            and related.get_param("type") == "text/html"
        )
        page, inline = related.iter_parts()
        assert page.get_content_type() == "text/html" and page.get_content() == content
        assert (
            inline.get_content_type() == "image/png"
            and inline.get_content_disposition() == "inline"
        )
        assert (
            inline["Content-ID"] == "<dot.png@leaves.invalid>"
            and inline.get_payload(decode=True) == pixel
        )
        assert (
            binary.get_content_type() == "application/octet-stream"
            and binary.get_filename() == file.name
        )
        assert (
            binary.get_content_disposition() == "attachment"
            and binary.get_payload(decode=True) == data
        )
        assert (
            blank.get_filename() == empty.name and blank.get_payload(decode=True) == b""
        )
        for part in msg.walk():
            assert not part.defects
            if not part.is_multipart():
                assert part["Content-Transfer-Encoding"] == "base64"
                assert all(len(line) <= 76 for line in part.get_payload().splitlines())

    run("mail:export")
    check(
        BytesParser(policy=policy.default).parsebytes(
            (app / "tmp/mail/6.eml").read_bytes()
        )
    )
    with relay(config, result="later") as (env, letters):
        run("mail:work", env=env, ok=False)
    status("2 held", "3 failed", "6 pending")
    check(letters[0])
    with relay(config, mode="implicit") as (env, letters):
        run("mail:deliver", env=env)
    check(letters[0])
    status("2 held", "3 failed")
    print(
        "Multipart export, inline image, binary files, size checks and retry from stored bytes passed"
    )


def verify(app, folder):
    password = secrets.token_hex(20)
    secret = folder / "password"
    secret.write_text(password + "\n")
    secret.chmod(0o600)
    cert, key = certificate(folder)
    database = folder / "app.sqlite3"
    gate = folder / "gateway.key"
    gate.write_text(secrets.token_hex(32))
    gate.chmod(0o600)
    users = folder / "users"
    users.write_bytes(
        subprocess.check_output(
            [GATEWAY, "user", "ada", "editor"],
            input=secrets.token_hex(18).encode() + b"\n",
            env=ENV,
        )
    )
    users.chmod(0o600)
    listen = port()
    backend = port()
    while backend == listen:
        backend = port()
    monitor = port()
    while monitor in (listen, backend):
        monitor = port()
    config = {
        "LEAVES_MONITOR_PORT": monitor,
        **ENV,
        "LEAVES_DATABASE": str(database),
        "LEAVES_GATE_FILE": str(gate),
        "LEAVES_ENV": "production",
        "LEAVES_USERS": str(users),
        "LEAVES_CERT": str(cert),
        "LEAVES_KEY": str(key),
        "LEAVES_LISTEN": "127.0.0.1:" + listen,
        "LEAVES_ORIGIN": "https://127.0.0.1:" + listen,
        "PORT": backend,
        "LEAVES_SMTP_GATEWAY": str(GATEWAY),
        "LEAVES_SMTP_FROM": FROM,
        "LEAVES_SMTP_USER": "user",
        "LEAVES_SMTP_PASSWORD_FILE": str(secret),
        "LEAVES_SMTP_CA_FILE": str(cert),
    }

    def run(*args, env=config, ok=True, data=None, executable="./app-server"):
        proc = subprocess.run(
            [executable, *args],
            cwd=app,
            env=env,
            input=data,
            capture_output=True,
            timeout=35,
            check=False,
        )
        for value in (password, TO, "Private body", "archive@example.invalid"):
            assert value.encode() not in proc.stderr + proc.stdout
        assert (proc.returncode == 0) == ok, (args[0], proc.stderr)
        return proc.stdout

    def status(*lines):
        assert run("mail:status").decode().splitlines() == ["ID State", *lines]

    run("db:migrate")
    run("mail:queue", TO, "Çay", "Private body\n.\nİstanbul")
    status("1 pending")
    run("mail:deliver", env={**config, "LEAVES_SENDMAIL": "/usr/bin/false"}, ok=False)
    run("mail:retry", "1", ok=False)
    run("mail:confirm", "1", ok=False)
    check = {**config, "LEAVES_SMTP_ADDR": "127.0.0.1:587"}
    secret.chmod(0o644)
    run("smtp-check", env=check, executable=GATEWAY, ok=False)
    secret.chmod(0o600)
    run("smtp-check", env=check, executable=GATEWAY)
    for result in ("no-tls", "untrusted", "bad-auth", "later", "refused"):
        with relay(config, result=result) as (env, _):
            run("mail:deliver", env=env, ok=False)
        status("1 failed" if result == "refused" else "1 pending")
    run("mail:confirm", "1", ok=False)
    run("mail:retry", "1")
    with relay(config, result="lost") as (env, letters):
        run("mail:work", env=env, ok=False)
    status("1 held")
    run("mail:work")
    status("1 held")
    run("mail:retry", "1")
    with (
        relay(config, mode="implicit", result="lost-quit") as (env, letters),
        ThreadPoolExecutor(2) as pool,
    ):
        list(pool.map(lambda _: run("mail:work", env=env), range(2)))
    status()
    (msg,) = letters
    assert msg["Subject"] == "Çay" and msg["From"] == FROM and msg["To"] == TO
    assert msg.get_content().splitlines() == ["Private body", ".", "İstanbul"]
    run("mail:queue", TO, "Hello", "Review")
    with relay(config, result="lost") as (env, letters):
        run("mail:deliver", env=env, ok=False)
    status("2 held")
    run("mail:queue", TO, "Failed", "Private body")
    with relay(config, result="refused") as (env, _):
        run("mail:deliver", env=env, ok=False)
    status("2 held", "3 failed")
    print(
        "SMTP TLS, refusal, queue recovery, concurrent workers and uncertain handoff passed"
    )

    # Drive the actual launcher's incoming and outgoing workers. A duplicate,
    # a machine reply and a missing parent must not produce extra receipts.
    with sqlite3.connect(database) as db:
        db.execute("INSERT INTO projects(name) VALUES ('Sample')")
    for i, extra, parent, expected in [
        (1, "", 1, b"Queued"),
        (1, "", 1, b"Duplicate"),
        (2, "Auto-Submitted: auto-replied\r\n", 1, b"Queued"),
        (3, "", 999, b"Queued"),
    ]:
        raw = (
            f"From: {TO}\r\nReply-To: other@example.invalid\r\nSubject: Title {i}\r\n"
            f"Message-ID: <{i}@example.invalid>\r\n{extra}\r\nPrivate body\r\n"
        ).encode()
        result = run(
            "receive",
            data=raw,
            executable=GATEWAY,
            env={
                **config,
                "LEAVES_MAILBOX_SENDERS": TO,
                "LEAVES_MAILBOX_DOMAIN": "inbox.example.invalid",
                "LEAVES_MAILBOX_RECEIPTS": "1",
                "LEAVES_ENVELOPE_FROM": TO,
                "LEAVES_ENVELOPE_TO": f"tasks+{parent}@inbox.example.invalid",
            },
        )
        assert result.strip() == expected
    run("cache:write", "pause_reports", "yes", "600")
    run("mail:enqueue", "activity_mailer/report", TO, "11,23")
    cmd = [
        sys.executable,
        "scripts/serve.py",
        "--gateway",
        GATEWAY,
        "--mail-seconds",
        "1",
        "--mailbox-seconds",
        "1",
    ]
    bad = subprocess.run(
        cmd,
        check=False,
        cwd=app,
        env={**check, "LEAVES_SMTP_TLS": "none"},
        capture_output=True,
        timeout=10,
    )
    assert bad.returncode and b"SMTP" in bad.stderr
    with relay(config, sender="") as (env, letters):
        service = subprocess.Popen(cmd, cwd=app, env=env, stderr=subprocess.PIPE)
        try:
            for _ in range(200):
                if service.poll() is not None:
                    raise AssertionError("launcher exited before delivery")
                if letters and run("mail:status").splitlines()[1:] == [
                    b"2 held",
                    b"3 failed",
                    b"4 suppressed",
                ]:
                    break
                time.sleep(0.1)
            else:
                raise AssertionError("worker did not clear the pending queue")
            client = HTTPConnection("127.0.0.1", int(monitor), timeout=4)
            try:
                client.request("GET", "/metrics")
                response = client.getresponse()
                assert response.status == 200
                report = response.read().decode()
                for state, n in {
                    "pending": 0,
                    "claimed": 0,
                    "held": 1,
                    "failed": 1,
                    "suppressed": 1,
                    "callback": 0,
                }.items():
                    assert f'leaves_mail{{state="{state}"}} {n}\n' in report
                assert TO not in report and password not in report
            finally:
                client.close()
        finally:
            service.terminate()
            _, logs = service.communicate(timeout=45)
            for value in (password, TO, "Private body", "archive@example.invalid"):
                assert value.encode() not in logs
            assert not service.returncode, logs
    (receipt,) = letters
    assert receipt["Auto-Submitted"] == "auto-replied"
    assert receipt["To"] == TO and receipt["In-Reply-To"] == "<1@example.invalid>"
    verify_receipt(receipt, "task", 1)
    with sqlite3.connect(database) as db:
        assert db.execute("SELECT title FROM tasks ORDER BY id").fetchall() == [
            ("Title 1",),
            ("Title 2",),
        ]
        assert db.execute(
            "SELECT state FROM leaves_inbound ORDER BY id"
        ).fetchall() == [("delivered",), ("delivered",), ("rejected",)]
    status("2 held", "3 failed", "4 suppressed")
    run("mail:discard", "4")
    run("cache:delete", "pause_reports")
    status("2 held", "3 failed")
    verify_parts(run, status, app, folder, config)
    run("mail:confirm", "2")
    run("mail:confirm", "2", ok=False)
    run("mail:retry", "3")
    status("3 pending")
    # Compare the pure renderer, production queue, on-disk export and SMTP submission.
    isolated = {**config, "LEAVES_DATABASE": str(folder / "reports.sqlite3")}
    run("db:migrate", env=isolated)
    rendered = run(
        "mail:preview",
        "activity_mailer/report",
        "11,23",
        env={**isolated, "LEAVES_ENV": "development"},
    )
    assert run("mail:status", env=isolated) == b"ID State\n"
    run(
        "mail:enqueue",
        "activity_mailer/report",
        "reader@example.invalid",
        "11,23,11",
        env=isolated,
    )
    run("mail:export", env=isolated)
    assert (app / "tmp/mail/1.eml").read_bytes() == rendered
    with relay(isolated, recipient="reader@example.invalid") as (env, letters):
        run("mail:work", env=env)
    assert run("cache:read", "report_attempt_1", env=isolated) == b"accepted\n"
    assert run("cache:read", "last_report", env=isolated) == b"1\n"
    (report,) = letters
    assert report["To"] == "reader@example.invalid"
    expected = BytesParser(policy=policy.default).parsebytes(rendered)
    assert report["Subject"] == expected["Subject"] == "Saved tasks (2)"
    assert [
        p.get_payload(decode=True) for p in report.walk() if not p.is_multipart()
    ] == [p.get_payload(decode=True) for p in expected.walk() if not p.is_multipart()]
    assert run("mail:status", env=isolated) == b"ID State\n"
    team = [
        TO,
        "tom@example.invalid",
        "eli@example.invalid",
        "archive@example.invalid",
        "copy@example.invalid",
    ]
    group = (
        "mail:enqueue",
        "activity_mailer/report",
        ", ".join(team[:2]),
        "11,23",
        "--cc=" + team[2],
        "--bcc=" + ",".join(team[3:]),
    )
    run(*group, env=isolated)
    run("mail:export", env=isolated)
    saved = (app / "tmp/mail/2.eml").read_bytes()
    assert b"Bcc:" not in saved and all(
        address.encode() not in saved for address in team[3:]
    )
    with sqlite3.connect(isolated["LEAVES_DATABASE"]) as db:
        raw, envelope, state = db.execute(
            "SELECT message, envelope, claimed FROM leaves_mail WHERE id=2"
        ).fetchone()
        assert raw.encode() == saved and state == 4
        assert all(address in envelope for address in team)
    run("cache:write", "pause_reports", "yes", "600", env=isolated)
    run("mail:work", env=isolated)
    assert run("mail:status", env=isolated) == b"ID State\n2 suppressed\n"
    run("cache:read", "report_attempt_2", env=isolated, ok=False)
    run("cache:delete", "pause_reports", env=isolated)
    run("mail:work", env=isolated)
    assert run("mail:status", env=isolated) == b"ID State\n2 suppressed\n"
    run("mail:retry", "2", env=isolated)
    for result, state in (("second-later", "pending"), ("second-refused", "failed")):
        with relay(isolated, result=result, recipient=team) as (env, letters):
            run("mail:work", env=env, ok=False)
        assert not letters
        assert run("cache:read", "report_attempt_2", env=isolated) == b"unconfirmed\n"
        assert run("cache:read", "last_report", env=isolated) == b"1\n"
        assert run("mail:status", env=isolated) == f"ID State\n2 {state}\n".encode()
    run("mail:work", env=isolated)
    run("mail:retry", "2", env=isolated)
    with relay(isolated, recipient=team, result="lost") as (env, letters):
        run("mail:work", env=env, ok=False)
    assert len(letters) == 1
    assert run("mail:status", env=isolated) == b"ID State\n2 held\n"
    run("mail:work", env=isolated)
    run("mail:retry", "2", env=isolated)
    with (
        relay(isolated, recipient=team) as (env, letters),
        ThreadPoolExecutor(2) as pool,
    ):
        list(pool.map(lambda _: run("mail:work", env=env), range(2)))
    assert run("cache:read", "report_attempt_2", env=isolated) == b"accepted\n"
    assert run("cache:read", "last_report", env=isolated) == b"2\n"
    (sent,) = letters
    assert [a.addr_spec for a in sent["To"].addresses] == team[:2]
    assert [a.addr_spec for a in sent["Cc"].addresses] == team[2:3]
    assert "Bcc" not in sent
    assert all(address.encode() not in sent.as_bytes() for address in team[3:])
    assert [
        p.get_payload(decode=True) for p in sent.walk() if not p.is_multipart()
    ] == [p.get_payload(decode=True) for p in expected.walk() if not p.is_multipart()]
    assert run("mail:status", env=isolated) == b"ID State\n"
    run(
        "mail:queue",
        "",
        "Blind",
        "Hidden",
        "--bcc=" + team[-2],
        "--bcc=" + team[-1],
        env=isolated,
    )
    with relay(isolated, mode="implicit", recipient=team[-2:]) as (env, letters):
        run("mail:deliver", env=env)
    (hidden,) = letters
    assert (
        str(hidden["To"]) == "undisclosed-recipients:;"
        and not hidden["Cc"]
        and not hidden["Bcc"]
    )
    assert all(address.encode() not in hidden.as_bytes() for address in team[-2:])
    assert run("mail:status", env=isolated) == b"ID State\n"
    assert run("cache:read", "last_report", env=isolated) == b"2\n"
    run(*group, env=isolated)
    with relay(isolated, recipient=team, result="lost") as (env, letters):
        run("mail:work", env=env, ok=False)
    assert len(letters) == 1
    assert run("cache:read", "last_report", env=isolated) == b"2\n"
    run("mail:confirm", "4", env=isolated)
    assert run("cache:read", "last_report", env=isolated) == b"4\n"
    assert run("cache:read", "report_attempt_4", env=isolated) == b"unconfirmed\n"
    assert run("mail:status", env=isolated) == b"ID State\n"
    # The relay accepts the report, but the database rejects the final callback.
    with sqlite3.connect(isolated["LEAVES_DATABASE"]) as db:
        db.execute(
            "CREATE TRIGGER stop_report BEFORE INSERT ON leaves_cache "
            "WHEN NEW.key='last_report' BEGIN SELECT RAISE(ABORT, 'pause'); END"
        )
    run(*group, env=isolated)
    with relay(isolated, recipient=team) as (env, letters):
        run("mail:work", env=env, ok=False)
    assert len(letters) == 1
    assert run("mail:status", env=isolated) == b"ID State\n5 callback\n"
    assert run("cache:read", "report_attempt_5", env=isolated) == b"accepted\n"
    assert run("cache:read", "last_report", env=isolated) == b"4\n"
    run("cache:read", "report_delivery_5", env=isolated, ok=False)
    run("mail:retry", "5", env=isolated, ok=False)
    run("mail:work", env=isolated)
    with sqlite3.connect(isolated["LEAVES_DATABASE"]) as db:
        db.execute("DROP TRIGGER stop_report")
    run("mail:finish", "5", env=isolated)
    assert run("cache:read", "last_report", env=isolated) == b"5\n"
    assert run("mail:status", env=isolated) == b"ID State\n"
    assert run("cache:read", "report_delivery_5", env=isolated) == b"standard 5\n"
    print("Report suppression, attempt results and confirmed delivery callbacks passed")
    address = "review@example.invalid"
    review = {**isolated, "LEAVES_REPORT_REVIEW_TO": address}
    run(*group, env=isolated)
    for invalid in ("", "a@example.invalid,b@example.invalid"):
        run("mail:work", env={**isolated, "LEAVES_REPORT_REVIEW_TO": invalid}, ok=False)
        assert run("mail:status", env=isolated) == b"ID State\n6 failed\n"
        run("mail:retry", "6", env=isolated)
    for queue_id in ("6", "7"):
        with relay(review, recipient=address, result="lost") as (env, letters):
            run("mail:work", env=env, ok=False)
        (copy,) = letters
        assert copy["To"] == address and "Cc" not in copy and "Bcc" not in copy
        assert copy["Subject"] == "[Review] Saved tasks (2)"
        assert all(a.encode() not in copy.as_bytes() for a in team)
        assert [
            p.get_payload(decode=True) for p in copy.walk() if not p.is_multipart()
        ] == [
            p.get_payload(decode=True) for p in expected.walk() if not p.is_multipart()
        ]
        assert (
            run("mail:status", env=isolated) == f"ID State\n{queue_id} held\n".encode()
        )
        key = "report_delivery_" + queue_id
        run("cache:read", key, env=isolated, ok=False)
        run("mail:export", env=isolated)
        assert (app / f"tmp/mail/{queue_id}.eml").read_bytes() == saved
        if queue_id == "6":
            run("mail:confirm", "6", env=isolated)
            run(*group, env=isolated)
        else:
            run("mail:retry", "7", env=isolated)
            with sqlite3.connect(isolated["LEAVES_DATABASE"]) as db:
                assert db.execute(
                    "SELECT submitted FROM leaves_mail WHERE id=7"
                ).fetchone() == ("",)
            with relay(review, recipient=address) as (env, letters):
                run("mail:work", env=env)
            (sent,) = letters
            assert sent["Subject"] == copy["Subject"]
        assert run("cache:read", key, env=isolated) == b"review 1\n"
    assert run("mail:status", env=isolated) == b"ID State\n"
    print(
        "Report redirection, invalid inbox refusal and submitted copy recovery passed"
    )
    print(
        "SMTP group delivery, privacy, refusal before DATA, recovery and concurrent claim passed"
    )
    print("Preview, production queue, exported file and SMTP payloads match")
    print(
        "Local ingress, deduplication, transaction, reply suppression and scheduled SMTP delivery passed"
    )


def verify_outgoing(app):
    with tempfile.TemporaryDirectory() as folder:
        verify(app, Path(folder))


if __name__ == "__main__":
    verify_outgoing(Path(sys.argv[1]))

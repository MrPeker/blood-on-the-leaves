"""Exercise native PostgreSQL, certificate checks and the HTTPS launcher."""

import json
import secrets
import socket
import ssl
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from email import policy
from email.parser import BytesParser
from http.client import HTTPConnection, HTTPSConnection
from pathlib import Path
from urllib.parse import urlencode

from integration import CLI, ENV, build_app, png_size, request, sample_png, server
from outgoing import verify_receipt
from postgres import cluster, verify_blog

import examples

GATEWAY = CLI.with_name("leaves-gateway")


def local_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def monitor(port, path, status=200):
    client = HTTPConnection("127.0.0.1", port, timeout=4)
    try:
        client.request("GET", path)
        reply = client.getresponse()
        assert reply.status == status, (path, reply.status)
        assert reply.getheader("Cache-Control") == "no-store"
        return reply.read().decode()
    finally:
        client.close()


@contextmanager
def service(app, env, call, *, stderr=None, gateways=None, jobs=True):
    cmd = [
        sys.executable,
        "scripts/serve.py",
        "--gateway",
        GATEWAY,
    ]
    if jobs:
        cmd.extend(["--worker-seconds", "1"])
    if gateways:
        cmd.extend(["--gateways", gateways])
    if gateways or env.get("LEAVES_MAILBOX_KEY_FILE"):
        cmd.extend(["--mailbox-seconds", "1"])
    proc = subprocess.Popen(cmd, cwd=app, env=env, stderr=stderr)
    try:
        for _ in range(150):
            if proc.poll() is not None:
                raise RuntimeError("Service exited during startup")
            try:
                request(int(env["PORT"]), "GET", "/up", 401)
                call("GET", "/projects", 401)
                break
            except ConnectionRefusedError:
                time.sleep(0.05)
        else:
            raise TimeoutError("Service not ready")
        yield
    finally:
        proc.terminate()
        assert proc.wait(timeout=45) == 0


def psql(env, statement):
    return subprocess.check_output(
        ["psql", "-XAtw", "-v", "ON_ERROR_STOP=1", "-c", statement],
        env=env,
        text=True,
        timeout=10,
    ).strip()


@contextmanager
def lock_table(env):
    with subprocess.Popen(
        ["psql", "-XAtqw", "-v", "ON_ERROR_STOP=1"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        env=env,
        text=True,
    ) as holder:
        try:
            holder.stdin.write(
                "BEGIN; LOCK TABLE tasks IN ACCESS EXCLUSIVE MODE; SELECT 'locked';\n"
            )
            holder.stdin.flush()
            assert holder.stdout.readline().strip() == "locked"
            yield
        finally:
            holder.communicate("ROLLBACK;\n", timeout=5)
            assert holder.returncode == 0


def verify_concurrency(env, call, reader, editor, project):
    def wait_blocked(count):
        query = """SELECT count(*) FROM pg_stat_activity JOIN pg_stat_ssl USING(pid)
            WHERE datname=current_database() AND application_name='leaves' AND ssl
              AND state='active' AND wait_event_type='Lock'"""
        for _ in range(35):
            if psql(env, query) == str(count):
                return
            time.sleep(0.025)
        raise AssertionError(f"Expected {count} concurrent database lock waits")

    with ThreadPoolExecutor(max_workers=2) as clients:
        with lock_table(env):
            saving = clients.submit(call, "POST", "/projects", 201, editor, project)
            wait_blocked(1)
            assert call("GET", "/projects", 200, reader) == []
            assert not saving.done()
            listing = clients.submit(call, "GET", "/tasks", 200, reader)
            wait_blocked(2)
            call("GET", "/projects", 503, reader)
            port = int(env["LEAVES_MONITOR_PORT"])
            monitor(port, "/live")
            monitor(port, "/ready", 503)
            report = monitor(port, "/metrics")
            assert "leaves_http_in_flight 2\n" in report
            assert "leaves_queue_scrape_success 0\n" in report
            assert "leaves_jobs{" not in report
            assert not saving.done() and not listing.done()
        saved = saving.result()
        listing.result()
    assert call("GET", "/projects", 200, reader) == [saved]
    assert len(call("GET", "/tasks", 200, reader)) == 1
    return saved


def verify_estimate_totals(env, call, reader, editor, project_id):
    path = f"/projects/{project_id}/estimates"
    stats = path + "?stats=hours"
    call("GET", stats, 401)
    call("GET", stats + "&stats=hours", 400, reader)
    sample = {"activity": "Proofread", "hours": "0.125"}
    call("POST", path, 403, reader, sample)
    assert call("GET", stats, 200, reader)["count"] == 0
    saved = call("POST", path, 201, editor, sample)
    psql(
        env,
        "INSERT INTO estimates (project_id, activity, hours) "
        f"SELECT {project_id}, 'Review', '1.000' FROM generate_series(1, 100)",
    )
    call("GET", path + "?batch=100", 401)
    batch = call("GET", path + "?batch=100", 200, reader)
    assert len(batch["records"]) == 100 and batch["records"][0] == saved
    tail = call("GET", batch["next"], 200, reader)
    assert len(tail["records"]) == 1 and tail["next"] is None
    call("GET", path + "?batch=1001", 400, reader)
    call("GET", path + "?pluck=activity", 401)
    call("GET", path + "?pluck=unknown", 400, reader)
    assert call("GET", path + "?result=count", 200, reader) == 101
    assert call("GET", path + "?result=count&offset=100", 200, reader) == 1
    assert len(call("GET", path + "?result=ids", 200, reader)) == 100
    assert len(call("GET", path + "?pluck=id,activity", 200, reader)) == 100
    assert call("GET", path + "?pick=hours", 200, reader) == "0.125"
    assert call("GET", path + "?result=last&offset=100", 200, reader) == call(
        "GET", path + "?result=last", 200, reader
    )
    assert call("GET", path + "?result=last&limit=1", 200, reader) == saved
    assert call("GET", path + "?result=exists&offset=101", 200, reader) is False
    groups = stats + "&group=activity&sort=_count&direction=desc&limit=1"
    call("GET", groups, 401)
    (bulk,) = call("GET", groups, 200, reader)
    assert bulk["key"] == ["Review"] and bulk["stats"]["sum"] == "100.000"
    assert bulk["stats"]["count"] == 100
    (next_page,) = call("GET", groups + "&offset=1", 200, reader)
    assert next_page["key"] == ["Proofread"] and next_page["stats"]["sum"] == "0.125"
    totals = stats + "&group=activity&sort=_sum&limit=1"
    call("GET", totals, 401)
    assert call("GET", totals + "&min_sum=0.1250001", 200, reader) == [bulk]
    assert call("GET", totals + "&min_sum=0.125&max_sum=0.125", 200, reader) == [
        next_page
    ]
    assert call("GET", totals + "&max_sum=100&offset=1", 200, reader) == [bulk]
    assert call("GET", totals + "&min_count=2&max_sum=99.999", 200, reader) == []
    call("GET", totals + "&min_sum=1.1&max_sum=1.09", 400, reader)
    log = f"/projects/{project_id}/shifts"
    sample = {"activity": "Layout", "minutes": 40, "cost": 2250}
    query = (
        log + "?group=activity&stats=cost&min_sum%5Bminutes%5D=60&sort=sum%5Bminutes%5D"
    )
    call("GET", query, 401)
    call("POST", log, 403, reader, sample)
    rows = [call("POST", log, 201, editor, sample) for _ in range(2)]
    (item,) = call("GET", query, 200, reader)
    assert item["key"] == ["Layout"] and item["stats"]["sum"] == "4500"
    assert call("GET", "/shift-totals?min=60", 200, reader) == [item]
    assert call("GET", query + "&max_sum=4000", 200, reader) == []
    call("GET", query + "&min_sum%5Bminutes%5D=1", 400, reader)
    for row in rows:
        call("DELETE", f"{log}/{row['id']}?lock_version=0", 204, editor)
    assert call("GET", query, 200, reader) == []
    call("GET", "/spending", 401)
    assert call("GET", "/spending?min=0", 200, reader) == []
    assert call("GET", path + "?group=activity&min_count=2", 200, reader) == [
        {"key": ["Review"], "count": 100}
    ]
    first = call("GET", stats, 200, reader)
    assert first["count"] == 100 and first["sum"] == "99.125"
    assert call("GET", stats + "&offset=100", 200, reader)["sum"] == "1.000"
    assert call("GET", stats + "&limit=101", 200, reader)["sum"] == "100.125"
    assert call("GET", stats + "&q=Proofread", 200, reader)["sum"] == "0.125"
    url = f"{path}/{saved['id']}?lock_version=0"
    call("DELETE", url, 403, reader)
    call("DELETE", url, 204, editor)
    assert call("GET", stats, 200, reader)["sum"] == "100.000"
    psql(
        env,
        f"DELETE FROM estimates WHERE project_id={project_id} AND activity='Review'",
    )
    assert call("GET", stats, 200, reader)["sum"] == "0.000"
    print("HTTPS decimal summaries respected sessions, roles and page boundaries")


def verify_parent_move(env, call, reader, editor, project_id):
    """Commit a reassignment after dispatch, while the write waits on the task."""
    (task,) = call("GET", "/tasks", 200, reader)
    other = call("POST", "/projects", 201, editor, {"name": "Moving"})["id"]
    task_id = task["id"]
    notes = f"/projects/{project_id}/tasks/{task_id}/notes"
    moved = f"/projects/{other}/tasks/{task_id}/notes"
    original = call("POST", notes, 201, editor, {"body": "Keep"})
    member = f"{notes}/{original['id']}"
    call("DELETE", member, 403, reader)
    waiting = """SELECT count(*) FROM pg_stat_activity
        WHERE datname=current_database() AND application_name='leaves'
        AND state='active' AND wait_event_type='Lock' AND query LIKE '%FOR SHARE%'"""
    for method, path, data in (
        ("POST", notes, {"body": "Stale"}),
        ("PATCH", member, {"body": "Stale"}),
        ("DELETE", member, None),
    ):
        with (
            ThreadPoolExecutor(1) as pool,
            subprocess.Popen(
                ["psql", "-XAtqw", "-v", "ON_ERROR_STOP=1"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                env=env,
                text=True,
            ) as holder,
        ):
            try:
                holder.stdin.write(
                    f"BEGIN; UPDATE tasks SET project_id={other} WHERE id={task_id} RETURNING id;\n"
                )
                holder.stdin.flush()
                assert holder.stdout.readline().strip() == str(task_id)
                pending = pool.submit(call, method, path, 404, editor, data)
                for _ in range(60):
                    if psql(env, waiting) == "1":
                        break
                    if pending.done():
                        pending.result()
                        raise AssertionError("The request did not wait for the parent")
                    time.sleep(0.025)
                else:
                    raise AssertionError("No parent lock observed")
                holder.communicate("COMMIT;\n", timeout=5)
                assert holder.returncode == 0
                pending.result()
            finally:
                if holder.poll() is None:
                    holder.communicate("ROLLBACK;\n", timeout=5)
        assert call("GET", moved, 200, reader) == [original]
        call("PATCH", f"/tasks/{task_id}", 200, editor, {"project_id": project_id})
    call("DELETE", member, 204, editor)
    call("DELETE", f"/projects/{other}", 204, editor)
    print("Concurrent parent moves rejected stale nested creates, edits and deletes")


def verify_publications(app, options):
    env = {**ENV, **options}
    start = int(psql(env, "SELECT seq FROM leaves_streams WHERE name='@messages'"))

    def publish(number):
        subprocess.run(
            [
                "./app-server",
                "publish",
                "ManualChannel",
                json.dumps({"number": number}),
            ],
            cwd=app,
            env=env,
            timeout=25,
            check=True,
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(publish, range(12)))
    rows = psql(
        env,
        f"SELECT seq, payload FROM leaves_messages WHERE seq>{start} AND channel='ManualChannel' ORDER BY seq",
    )
    values = [line.split("|", 1) for line in rows.splitlines()]
    assert [int(seq) for seq, _ in values] == list(range(start + 1, start + 13))
    assert sorted(json.loads(payload)["number"] for _, payload in values) == list(
        range(12)
    )
    assert (
        int(psql(env, "SELECT seq FROM leaves_streams WHERE name='@messages'"))
        == start + 12
    )
    print("Concurrent publishers saved all messages with contiguous sequence numbers")


def verify_connection(app, options):
    def scalar(statement):
        return psql({**ENV, **options}, statement)

    for bad in ["0", "33", "-1", "2.5", ""]:
        result = subprocess.run(
            ["./app-server", "server"],
            cwd=app,
            env={**ENV, **options, "LEAVES_DB_POOL": bad},
            timeout=5,
            capture_output=True,
            check=False,
        )
        assert result.returncode and b"LEAVES_DB_POOL" in result.stderr

    with server(app, LEAVES_DB_POOL="1", **options) as port:
        # This is the sole application connection in the temporary blog database.
        session = "datname=current_database() AND application_name='leaves'"
        assert (
            scalar(
                f"SELECT ssl FROM pg_stat_ssl JOIN pg_stat_activity USING(pid) WHERE {session}"
            )
            == "t"
        )
        assert (
            scalar(
                f"SELECT pg_terminate_backend(pid,1000) FROM pg_stat_activity WHERE {session}"
            )
            == "t"
        )
        request(port, "GET", "/up", 503)
        request(port, "GET", "/up", 200)
        backend = f"SELECT pid FROM pg_stat_activity WHERE {session}"
        pid = scalar(backend)
        assert pid.isdigit()
        # The trigger takes a session-level lock. A commit alone does not release it.
        scalar("""
        CREATE FUNCTION hold_session_lock() RETURNS trigger LANGUAGE plpgsql AS
        $$ BEGIN PERFORM pg_advisory_lock(745801); RETURN NEW; END; $$;
        CREATE TRIGGER hold_lock AFTER INSERT ON comments
          FOR EACH ROW EXECUTE FUNCTION hold_session_lock()
        """)
        request(port, "POST", "/comments", 201, {"body": "Clean session"})
        assert scalar(backend) == pid
        assert (
            scalar(
                f"SELECT count(*) FROM pg_locks WHERE pid={pid} AND locktype='advisory'"
            )
            == "0"
        )
        request(port, "GET", "/up", 200)
        assert scalar(backend) == pid
    print(
        "Connection reuse, session cleanup, invalid limits and disconnect recovery passed"
    )


def verify_relay(app, env, ctx, port, call, editor, reader, project):
    sender = env["LEAVES_MAILBOX_SENDERS"]
    recipient = f"tasks+{project}@inbox.example.invalid"
    key = Path(env["LEAVES_MAILBOX_KEY_FILE"]).read_text()
    raw = (
        f"From: {sender}\r\nSubject: Relay test\r\nMessage-ID: <relay@example.invalid>\r\n"
        "Content-Type: text/plain; charset=utf-8\r\n\r\nSensitive note\r\n"
    ).encode()

    def submit(status, **overrides):
        headers = {
            "Authorization": "Bearer " + key,
            "Content-Type": "message/rfc822",
            "X-Leaves-Envelope-From": sender,
            "X-Leaves-Envelope-To": recipient,
            **overrides,
        }
        client = HTTPSConnection("localhost", port, timeout=12, context=ctx)
        try:
            client.request("POST", "/_leaves/relay", raw, headers)
            reply = client.getresponse()
            assert reply.status == status, (reply.status, status)
            assert reply.read() == b""
        finally:
            client.close()

    call("POST", "/_leaves/inbound", 404, editor, {"subject": "example"})
    submit(401, Authorization="Bearer invalid", Cookie=editor)
    submit(403, Origin=env["LEAVES_ORIGIN"])
    submit(403, **{"X-Leaves-Envelope-From": "unknown@example.invalid"})
    submit(422, **{"X-Leaves-Envelope-To": "unknown@inbox.example.invalid"})
    submit(202)
    submit(200)
    result = subprocess.run(
        [GATEWAY, "receive"],
        input=raw,
        capture_output=True,
        cwd=app,
        check=True,
        env={**env, "LEAVES_ENVELOPE_FROM": sender, "LEAVES_ENVELOPE_TO": recipient},
    )
    assert result.stdout == b"Duplicate\n"
    for _ in range(100):
        rows = [
            row
            for row in call("GET", "/tasks", 200, reader)
            if row["title"] == "Relay test"
        ]
        if rows:
            break
        time.sleep(0.1)
    (task,) = rows
    assert task["project_id"] == project and not task["done"]
    assert psql(env, "SELECT state,attempts FROM leaves_inbound") == "delivered|1"
    receipt = psql(env, "SELECT message FROM leaves_mail WHERE claimed=0")
    assert receipt.count("Auto-Submitted: auto-replied") == 1
    assert "In-Reply-To: <relay@example.invalid>" in receipt
    verify_receipt(
        BytesParser(policy=policy.default).parsebytes(receipt.encode()),
        "task",
        task["id"],
    )
    assert "Sensitive note" not in receipt
    assert (
        subprocess.check_output(
            ["./app-server", "mailbox:source", "1"], cwd=app, env=env
        )
        == raw
    )
    call("DELETE", f"/tasks/{task['id']}", 204, editor)
    print(
        "Trusted relay, local delivery, raw message recovery and mailbox worker passed"
    )


def verify_service(base, options):
    app = base / "board"
    gate = base / "gate"
    users = base / "users"
    gate.write_text(secrets.token_hex(32))
    password = secrets.token_urlsafe(24)
    with users.open("wb") as stream:
        for role in ["editor", "reader"]:
            subprocess.run(
                [GATEWAY, "user", role, role],
                input=password + "\n",
                text=True,
                stdout=stream,
                check=True,
                env=ENV,
            )
    gate.chmod(0o600)
    users.chmod(0o600)
    cert = Path(options["PGSSLROOTCERT"])
    ctx = ssl.create_default_context(cafile=cert)
    port = local_port()
    backend = local_port()
    while port == backend:
        backend = local_port()
    monitor_port = local_port()
    while monitor_port in (port, backend):
        monitor_port = local_port()
    origin = f"https://localhost:{port}"
    env = {
        **ENV,
        **options,
        "LEAVES_ENV": "production",
        "LEAVES_DEV_REVISION": "a" * 128,
        "LEAVES_DB_POOL": "2",
        "LEAVES_GATE_FILE": str(gate),
        "LEAVES_USERS": str(users),
        "LEAVES_CERT": str(cert),
        "LEAVES_KEY": str(cert.with_suffix(".key")),
        "LEAVES_ORIGIN": origin,
        "LEAVES_LISTEN": f"127.0.0.1:{port}",
        "PORT": str(backend),
    }

    def task(*args, ok=True):
        result = subprocess.run(
            ["./app-server", *args],
            cwd=app,
            env=env,
            timeout=15,
            capture_output=True,
            check=False,
        )
        assert (result.returncode == 0) == ok, args

    def call(method, path, status, cookie="", data=None, *, node=port):
        client = HTTPSConnection("localhost", node, timeout=10, context=ctx)
        try:
            login = method == "POST" and path == "/session"
            mime = "application/x-www-form-urlencoded" if login else "application/json"
            if isinstance(data, bytes):
                mime = "application/octet-stream"
                body = data
            else:
                body = urlencode(data) if login else json.dumps(data) if data else None
            client.request(
                method,
                path,
                body,
                {
                    "Content-Type": mime,
                    "Cookie": cookie,
                    "Origin": origin,
                    "Host": f"localhost:{port}",
                    "X-Request-Id": "forged",
                    "X-Leaves-Host": "desk.localhost",
                    "X-Forwarded-Host": "desk.localhost",
                    "X-Leaves-Poll": "metrics",
                    "X-Leaves-Relay": "1",
                },
            )
            reply = client.getresponse()
            raw = reply.read()
            expected = status if isinstance(status, tuple) else (status,)
            assert reply.status in expected, (method, path, reply.status)
            assert reply.getheader("X-Request-Id") not in (None, "", "forged")
            assert reply.getheader("X-Leaves-Route") is None
            if status == 200 and path.startswith("/_leaves/embeds/"):
                assert reply.getheader("Cache-Control") == "private, no-store"
                assert reply.getheader("X-Content-Type-Options") == "nosniff"
                if "?variant=" in path:
                    assert reply.getheader("Content-Type") == "image/png"
                    assert reply.getheader("Content-Disposition").startswith("inline;")
                    return raw
                assert reply.getheader("Content-Type") == "application/octet-stream"
                assert reply.getheader("Content-Disposition").startswith("attachment;")
                return raw
            if isinstance(status, tuple):
                return reply.status
            if login and status == 303:
                return reply.getheader("Set-Cookie").split(";")[0]
            return json.loads(raw) if raw and status in (200, 201) else None
        finally:
            client.close()

    def login(role):
        return call("POST", "/session", 303, data={"user": role, "password": password})

    task("db:verify", ok=False)
    task("server", ok=False)
    task("db:prepare")
    task("db:migrate")
    task("db:verify")
    assert psql(env, "SELECT count(*) FROM projects") == "0"
    task("db:migrate", "VERSION=0", ok=False)
    task("db:migrate:redo", ok=False)
    task("db:migrate:down", "VERSION=22", ok=False)
    task("db:abort_if_pending_migrations")
    psql(env, "ALTER TABLE memberships RENAME COLUMN role TO missing_role")
    task("db:verify", ok=False)
    task("server", ok=False)
    psql(env, "ALTER TABLE memberships RENAME COLUMN missing_role TO role")
    task("db:verify")
    psql(env, "ALTER TABLE expenses ALTER COLUMN lock_version DROP DEFAULT")
    task("db:verify", ok=False)
    task("server", ok=False)
    psql(env, "ALTER TABLE expenses ALTER COLUMN lock_version SET DEFAULT 0")
    task("db:verify")
    psql(
        env,
        "ALTER TABLE memberships DROP CONSTRAINT memberships_project_id_member_id_key",
    )
    task("db:verify", ok=False)
    task("server", ok=False)
    psql(
        env,
        "CREATE UNIQUE INDEX partial_pair ON memberships(project_id, member_id) WHERE member_id>1",
    )
    task("db:verify", ok=False)
    psql(
        env,
        "DROP INDEX partial_pair; ALTER TABLE memberships ADD UNIQUE(project_id, member_id)",
    )
    task("db:verify")
    psql(env, "ALTER TABLE contacts DROP CONSTRAINT contacts_via_owner_project_id_key")
    task("db:verify", ok=False)
    psql(
        env,
        "CREATE UNIQUE INDEX partial_owner ON contacts(via_owner_project_id) WHERE person='Test'",
    )
    task("db:verify", ok=False)
    psql(
        env,
        "DROP INDEX partial_owner; ALTER TABLE contacts ADD UNIQUE(via_owner_project_id)",
    )
    task("db:verify")
    task("db:seed", ok=False)
    task("db:rollback", ok=False)
    # A different process already owns the port. Do not start the gateway.
    with socket.socket() as occupied:
        occupied.bind(("127.0.0.1", 0))
        occupied.listen()
        failed = subprocess.run(
            [sys.executable, "scripts/serve.py", "--gateway", GATEWAY],
            env={**env, "PORT": str(occupied.getsockname()[1])},
            cwd=app,
            timeout=12,
            capture_output=True,
            check=False,
        )
        assert failed.returncode and b"before gateway startup" in failed.stderr
        occupied.settimeout(0.1)
        try:
            sock, _ = occupied.accept()
        except TimeoutError:
            pass
        else:
            sock.close()
            raise AssertionError("Unexpected gateway traffic on the occupied port")
    mailbox_key = base / "mailbox.key"
    mailbox_key.write_text(secrets.token_hex(32))
    mailbox_key.chmod(0o600)
    monitored = {
        **env,
        "LEAVES_MAILBOX_KEY_FILE": str(mailbox_key),
        "LEAVES_MAILBOX_DOMAIN": "inbox.example.invalid",
        "LEAVES_MAILBOX_SENDERS": "ada@example.invalid",
        "LEAVES_MAILBOX_RECEIPTS": "1",
        "LEAVES_MONITOR_PORT": str(monitor_port),
        "LEAVES_ACCESS_LOG": "json",
    }
    log_path = base / "gateway.log"
    with log_path.open("w") as output, service(app, monitored, call, stderr=output):
        reader, editor = login("reader"), login("editor")
        call("GET", "/_leaves/metrics", 404, editor)
        call("GET", "/metrics", 404, editor)
        monitor(monitor_port, "/live")
        monitor(monitor_port, "/ready")
        call("GET", "/_leaves/development", 404, editor)
        call("GET", "/_leaves/development.js", 404, editor)
        channels = "/_leaves/channels"
        assert {row["name"] for row in call("GET", channels, 200, reader)} == {
            "BoardChannel",
            "TasksChannel",
        }
        task("broadcast", "ReviewChannel")
        private = next(
            row
            for row in call("GET", channels, 200, editor)
            if row["name"] == "ReviewChannel"
        )
        assert private["editor"] and private["revision"] == 1
        project = {
            "name": "Check",
            "brief_attributes": {"summary": "Prepare release"},
            "tasks_attributes": [{"title": "Launch", "done": False}],
        }
        call("POST", "/projects", 403, reader, project)
        call(
            "POST",
            "/projects",
            422,
            editor,
            {
                **project,
                "tasks_attributes": [*project["tasks_attributes"], {"done": True}],
            },
        )
        assert call("GET", "/projects", 200, reader) == []
        assert call("GET", "/tasks", 200, reader) == []
        assert call("GET", "/briefs", 200, reader) == []
        saved = verify_concurrency(monitored, call, reader, editor, project)
        verify_estimate_totals(monitored, call, reader, editor, saved["id"])
        verify_parent_move(monitored, call, reader, editor, saved["id"])
        review = f"/review/projects/{saved['id']}/tasks"
        assert call("GET", review, 200, reader) == call("GET", "/tasks", 200, reader)
        call("GET", review + "/new", 404, editor)
        call("POST", review, 404, editor, {"title": "Outside", "done": False})
        print("Public host and read-only actions survived gateway forwarding")
        (brief,) = call("GET", "/briefs", 200, reader)
        assert brief["project_id"] == saved["id"]
        change = {
            "brief_attributes": {"id": brief["id"], "summary": "Publish next week"}
        }
        path = f"/projects/{saved['id']}"
        expenses = path + "/expenses"
        expense = call(
            "POST",
            expenses,
            201,
            editor,
            {
                "spent_on": "2024-01-15",
                "description": "Transport",
                "amount": 4200,
            },
        )
        assert expense["lock_version"] == 0
        expense_url = f"{expenses}/{expense['id']}"
        call("PATCH", expense_url, 403, reader, {"lock_version": 0, "amount": 5})
        with ThreadPoolExecutor(2) as clients:
            results = list(
                clients.map(
                    lambda value: call(
                        "PATCH",
                        expense_url,
                        (200, 409),
                        editor,
                        {"lock_version": 0, "amount": value},
                    ),
                    [1200, 7600],
                )
            )
        assert sorted(results) == [200, 409]
        winner = call("GET", expense_url, 200, reader)
        assert winner == {
            **expense,
            "amount": [1200, 7600][results.index(200)],
            "lock_version": 1,
        }
        call("DELETE", expense_url + "?lock_version=0", 409, editor)
        assert call("GET", expense_url, 200, reader) == winner
        call("DELETE", expense_url + "?lock_version=1", 204, editor)
        call("GET", expense_url, 404, reader)
        print(
            "Concurrent expense edits preserved the winner and refused a stale delete"
        )
        call("PATCH", path, 403, reader, change)
        call("PATCH", path, 200, editor, change)
        assert call("GET", "/briefs", 200, reader) == [
            {**brief, "summary": "Publish next week"}
        ]
        singular = path + "/brief"
        patch = {"summary": "Run release checks"}
        call("PATCH", singular, 403, reader, patch)
        call("PATCH", "/api/v1" + singular, 405, editor, patch)
        assert call("PATCH", singular, 200, editor, patch) == {**brief, **patch}
        assert call("GET", "/api/v1" + singular, 200, reader) == {**brief, **patch}
        replacement = {
            "brief_attributes": {"id": brief["id"], "_replace": True, **patch}
        }
        call("PATCH", path, 403, reader, replacement)
        assert call("GET", singular, 200, reader) == {**brief, **patch}
        # Competing editor submissions both name the original brief.
        with ThreadPoolExecutor(2) as clients:
            results = list(
                clients.map(
                    lambda _: call("PATCH", path, (200, 404), editor, replacement),
                    range(2),
                )
            )
        assert sorted(results) == [200, 404]
        call("PATCH", path, 404, editor, replacement)
        call("GET", f"/briefs/{brief['id']}", 404, reader)
        new_brief = call("GET", singular, 200, reader)
        assert new_brief["id"] != brief["id"]
        assert new_brief == {**brief, **patch, "id": new_brief["id"]}
        brief = new_brief
        upload = "/_leaves/embeds/briefs?name=confidential.txt"
        payload = b"Private attachment contents"
        call("POST", upload, 401, data=payload)
        call("POST", upload, 403, reader, payload)
        staged = call("POST", upload, 201, editor, payload)["url"]
        call("GET", staged, 401)
        call("GET", staged, 404, reader)
        assert call("GET", staged, 200, editor) == payload
        photo = call(
            "POST",
            "/_leaves/embeds/briefs?name=screen.png",
            201,
            editor,
            sample_png(960, 240),
        )["url"]
        thumb = photo + "?variant=thumb"
        call("GET", thumb, 401)
        call("GET", thumb, 404, reader)
        assert png_size(call("GET", thumb, 200, editor)) == (160, 40)
        contenders = [
            call("POST", "/projects", 201, editor, {"name": f"Upload {i}"})
            for i in (1, 2)
        ]
        claim = {"summary": f"![Report]({staged}) ![Screen]({photo})"}
        with ThreadPoolExecutor(2) as clients:
            results = list(
                clients.map(
                    lambda project: call(
                        "POST",
                        f"/projects/{project['id']}/brief",
                        (201, 409),
                        editor,
                        claim,
                    ),
                    contenders,
                )
            )
        assert sorted(results) == [201, 409]
        assert call("GET", staged, 200, reader) == payload
        assert png_size(call("GET", photo + "?variant=preview", 200, reader)) == (
            720,
            180,
        )
        for contender in contenders:
            url = f"/projects/{contender['id']}"
            if call("GET", url + "/brief", (200, 404), reader) == 200:
                call("DELETE", url + "/brief", 204, editor)
            call("DELETE", url, 204, editor)
        call("GET", staged, 404, editor)
        call("GET", thumb, 404, reader)
        call("GET", thumb, 404, editor)
        attached = call("POST", upload, 201, editor, payload)["url"]
        patch = {"summary": f"Run release checks ![Notes]({attached})"}
        call("PATCH", singular, 200, editor, patch)
        assert call("GET", attached, 200, reader) == payload
        print(
            "HTTPS staged file access, competing claims, committed reads and cascade passed"
        )
        contact_path = path + "/contact"
        person = {"person": "Rana"}
        call("POST", contact_path, 403, reader, person)
        with ThreadPoolExecutor(2) as clients:
            statuses = list(
                clients.map(
                    lambda _: call("POST", contact_path, (201, 409), editor, person),
                    range(2),
                )
            )
        assert sorted(statuses) == [201, 409]
        contact = call("GET", contact_path, 200, reader)
        assert contact == {
            **person,
            "owner_type": "Project",
            "owner_id": saved["id"],
            "id": contact["id"],
        }
        call("DELETE", contact_path, 403, reader)
        call("PATCH", contact_path, 422, editor, {"owner_type": "Idea"})
        member = call("POST", "/members", 201, editor, {"name": "Kaya"})
        assignment = {"member_id": member["id"]}
        membership_path = path + "/memberships"
        call("PATCH", path, 403, reader, {"member_ids": [member["id"]]})
        with ThreadPoolExecutor(2) as clients:
            statuses = list(
                clients.map(
                    lambda _: call(
                        "POST", membership_path, (201, 409), editor, assignment
                    ),
                    range(2),
                )
            )
        assert sorted(statuses) == [201, 409]
        (link,) = call("GET", membership_path, 200, reader)
        assert link["member_id"] == member["id"] and link["project_id"] == saved["id"]
        assert link["role"] == "Contributor"
        link_url = membership_path + f"/{link['id']}"
        import_path = "/imports/memberships?on_duplicate=update"
        roles = [{**assignment, "project_id": saved["id"], "role": "Reviewer"}]
        call("POST", import_path, 401, data=roles)
        call("POST", import_path, 403, reader, roles)
        assert call("GET", link_url, 200, reader) == link
        assert call("POST", import_path, 200, editor, roles) == [
            {**link, "role": "Reviewer"}
        ]
        assert call("GET", link_url, 200, reader)["role"] == "Reviewer"
        by_id = import_path + "&unique_by=id"
        by_index = import_path + "&unique_by=memberships_project_id_member_id_key"
        call("POST", by_id, 403, reader, [link])
        call("POST", by_index, 403, reader, roles)
        with ThreadPoolExecutor(2) as clients:
            results = list(
                clients.map(
                    lambda label: call(
                        "POST", by_id, 200, editor, [{**link, "role": label}]
                    ),
                    ("Owner", "Writer"),
                )
            )
        assert results == [[{**link, "role": label}] for label in ("Owner", "Writer")]
        assert call("GET", link_url, 200, reader) in (results[0][0], results[1][0])
        assert call("POST", by_index, 200, editor, roles) == [
            {**link, "role": "Reviewer"}
        ]
        psql(
            env,
            "CREATE UNIQUE INDEX import_pair ON memberships(member_id,project_id) INCLUDE (role)",
        )
        psql(
            env,
            "CREATE UNIQUE INDEX import_expression ON memberships(project_id,lower(role),member_id)",
        )
        psql(
            env,
            "CREATE UNIQUE INDEX import_partial ON memberships(project_id,member_id) WHERE id > 0",
        )
        try:
            custom = import_path + "&unique_by=import_"
            assert call("POST", custom + "pair", 200, editor, roles) == [
                {**link, "role": "Reviewer"}
            ]
            for invalid in ("expression", "partial"):
                call("POST", custom + invalid, 400, editor, roles)
        finally:
            psql(env, "DROP INDEX import_pair, import_expression, import_partial")
        call("POST", custom + "pair", 400, editor, roles)
        print(
            "HTTPS primary ID races, reader restrictions and live index selection passed"
        )
        call("PATCH", link_url, 403, reader, {"role": "Lead"})
        assert call("PATCH", link_url, 200, editor, {"role": "Lead"}) == {
            **link,
            "role": "Lead",
        }
        call("PATCH", path, 200, editor, {"member_ids": [member["id"]]})
        assert call("GET", link_url, 200, reader)["role"] == "Lead"
        other = call("POST", "/members", 201, editor, {"name": "Tuna"})
        with ThreadPoolExecutor(2) as clients:
            list(
                clients.map(
                    lambda value: call(
                        "PATCH", path, 200, editor, {"member_ids": [value]}
                    ),
                    [member["id"], other["id"]],
                )
            )
        (final_link,) = call("GET", membership_path, 200, reader)
        assert final_link["member_id"] in (member["id"], other["id"])
        call("PATCH", path, 409, editor, {"member_ids": [999999]})
        assert call("GET", membership_path, 200, reader) == [final_link]
        notes = path + "/notes"
        note = {"body": "Check binding"}
        call("POST", notes, 403, reader, note)
        call("POST", notes, 422, editor, {**note, "subject_type": "Task"})
        written = call("POST", notes, 201, editor, note)
        assert (
            written["subject_type"] == "Project"
            and written["subject_id"] == saved["id"]
        )
        assert call("GET", notes, 200, reader) == [written]
        call("DELETE", f"{notes}/{written['id']}", 403, reader)
        assert (
            psql(
                env,
                "SELECT count(*) FROM pg_indexes WHERE tablename='notes' AND indexname LIKE 'leaves_reference_%'",
            )
            == "2"
        )
        assert (
            psql(
                env,
                "SELECT count(*) FROM pg_indexes WHERE tablename='ideas' AND indexname LIKE 'leaves_link_%'",
            )
            == "2"
        )
        for table, pair, sqlstate in [
            ("notes (subject_type,subject_id,body)", "'Unknown',1", "23514"),
            ("notes (subject_type,subject_id,body)", "'Task',99999", "23503"),
            ("notes (subject_type,subject_id,body)", "'Project',99999", "23503"),
            ("ideas (source_type,source_id,title)", "NULL,1", "23514"),
            ("ideas (source_type,source_id,title)", "'Task',NULL", "23514"),
            ("ideas (source_type,source_id,title)", "'Unknown',1", "23514"),
            ("ideas (source_type,source_id,title)", "'Task',99999", "23503"),
            ("ideas (source_type,source_id,title)", "'Brief',99999", "23503"),
            (
                "contacts (owner_type,owner_id,person)",
                f"'Project',{saved['id']}",
                "23505",
            ),
        ]:
            check = subprocess.run(
                [
                    "psql",
                    "-XAtw",
                    "-v",
                    "ON_ERROR_STOP=1",
                    "-v",
                    "VERBOSITY=verbose",
                    "-c",
                    f"INSERT INTO {table} VALUES ({pair},'Invalid')",
                ],
                env=env,
                check=False,
                text=True,
                capture_output=True,
                timeout=10,
            )
            assert check.returncode and sqlstate in check.stderr, check.stderr
        batch = [project, {"name": "Imported"}]
        call("POST", "/imports/projects", 403, reader, batch)
        imported = call("POST", "/imports/projects", 200, editor, batch)
        assert [item["status"] for item in imported] == [409, 201]
        imported_id = imported[1]["id"]
        unassigned = [
            call("POST", "/ideas", 201, editor, {"title": "Group " + str(i)})
            for i in range(3)
        ]
        one, two, three = [x["id"] for x in unassigned]
        assignment = {"project_id": imported_id, "ids": [one, two]}
        call("POST", "/assign-ideas", 401)
        call("POST", "/assign-ideas", 403, reader, assignment)
        assert call("POST", "/assign-ideas", 200, editor, assignment) == {"assigned": 2}
        call(
            "POST",
            "/assign-ideas",
            409,
            editor,
            {"project_id": saved["id"], "ids": [three, two]},
        )
        assert call("GET", f"/ideas/{three}", 200, reader) == unassigned[-1]
        assert call("GET", f"/projects/{imported_id}/ideas", 200, reader) == [
            {**item, "project_id": imported_id} for item in unassigned[:2]
        ]
        for item in unassigned:
            call("DELETE", f"/ideas/{item['id']}", 204, editor)
        verify_relay(app, monitored, ctx, port, call, editor, reader, saved["id"])
        task("jobs:enqueue", "close_project", str(saved["id"]))
        for _ in range(100):
            rows = call("GET", "/tasks", 200, reader)
            if rows and rows[0]["done"]:
                break
            time.sleep(0.1)
        else:
            raise AssertionError("Worker did not persist the update")
        monitor(monitor_port, "/ready")
        task("jobs:schedule", "close_project", str(saved["id"]), "3600")
        task(
            "mail:queue",
            "operator@example.invalid",
            "Test",
            "monitor-private-token",
            "--bcc=private@example.invalid",
        )
        report = monitor(monitor_port, "/metrics")
        assert "leaves_queue_scrape_success 1\n" in report
        assert 'leaves_jobs{state="delayed"} 1\n' in report
        assert 'leaves_mail{state="pending"} 2\n' in report
        assert 'leaves_mail{state="failed"} 0\n' in report
        assert 'leaves_mail{state="callback"} 0\n' in report
        assert 'leaves_mail{state="suppressed"} 0\n' in report
        assert 'leaves_mail{state="held"} 0\n' in report
        assert 'route="/projects/{id}/notes"' in report
        assert 'route="/projects/{id}/tasks/{child_id}/notes/{nested_2}"' in report
    logs = log_path.read_text()
    events = [json.loads(line) for line in logs.splitlines() if line.startswith("{")]
    assert any(
        e["route"] == "/projects/{id}/notes" and e["status"] == 201 for e in events
    )
    for secret in (
        password,
        reader,
        editor,
        gate.read_text().strip(),
        "monitor-private-token",
        "Check binding",
        "operator@example.invalid",
        "private@example.invalid",
        monitored["LEAVES_MAILBOX_SENDERS"],
        mailbox_key.read_text(),
        "Relay test",
        "Sensitive note",
        "confidential.txt",
        staged,
        attached,
        payload.decode(),
        notes,
    ):
        assert secret not in logs and secret not in report
    with socket.socket() as closed:
        assert closed.connect_ex(("127.0.0.1", monitor_port)) != 0
    print("Gateway monitoring, pool saturation, recovery and log privacy passed")
    # Two independent gateway/app pairs serve the same public origin.
    env["LEAVES_SESSION_STORE"] = "database"
    peer_port, peer_app = local_port(), local_port()
    while len({port, backend, peer_port, peer_app}) < 4:
        peer_port, peer_app = local_port(), local_port()
    alt = {
        **env,
        "LEAVES_LISTEN": f"127.0.0.1:{peer_port}",
        "PORT": str(peer_app),
    }

    def peer(*args, **kwargs):
        return call(*args, node=peer_port, **kwargs)

    with service(app, env, call), service(app, alt, peer):
        cookie = login("editor")
        call("POST", "/_leaves/relay", 404, cookie)
        assert peer("GET", "/tasks", 200, cookie) == rows
        stored = psql(env, "SELECT * FROM leaves_gateway_sessions")
        assert cookie.split("=", 1)[1] not in stored and "|editor|" in stored
        psql(env, "UPDATE leaves_gateway_sessions SET notice=1")
        with ThreadPoolExecutor(2) as pool:
            replies = [
                pool.submit(client, "GET", "/session", 200, cookie)
                for client in (call, peer)
            ]
            assert sum(r.result()["notice"] for r in replies) == 1
        peer("DELETE", "/session", 204, cookie)
        call("GET", "/session", 401, cookie)
        expired = login("reader")
        psql(env, "UPDATE leaves_gateway_sessions SET expires=0")
        peer("GET", "/tasks", 401, expired)
        saved_cookie = login("reader")
    with service(app, alt, peer):
        assert peer("GET", "/session", 200, saved_cookie)["role"] == "reader"
        peer("POST", "/projects", 403, saved_cookie, project)
    print(
        "Shared PostgreSQL sessions, atomic notices, logout, expiry and restart passed"
    )
    backup = base / "board.dump"
    with backup.open("xb") as stream:
        subprocess.run(
            ["pg_dump", "--no-password", "--format=custom"],
            env=env,
            stdout=stream,
            check=True,
        )
    subprocess.run(
        [
            "pg_restore",
            "--no-password",
            "--single-transaction",
            "--no-owner",
            "--no-privileges",
            "--dbname=restore",
            backup,
        ],
        env=env,
        check=True,
    )
    env["PGDATABASE"] = "restore"
    task("db:verify")
    assert psql(env, "SELECT count(*) FROM leaves_gateway_sessions") == "1"
    task("sessions:clear")
    with service(app, env, call):
        call("GET", "/tasks", 401, saved_cookie)
        call("GET", "/tasks", 401, reader)
        session = login("reader")
        assert call("GET", "/tasks", 200, session) == rows
        assert call("GET", "/briefs", 200, session) == [{**brief, **patch}]
        assert call("GET", notes, 200, session) == [written]
        restored = call("GET", channels, 200, login("editor"))
        assert private in restored
        assert call("GET", singular, 200, session) == {**brief, **patch}
        assert call("GET", attached, 200, session) == payload
        assert call("GET", contact_path, 200, session) == contact
        assert call("GET", membership_path, 200, session) == [final_link]
        assert (
            call("GET", f"/projects/{imported_id}", 200, session)["name"] == "Imported"
        )
    print(
        "Production HTTPS login, roles, rollback, concurrent writes and reads, overload, worker and database restore passed"
    )


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        build_app(base / "blog", "--database=libpq")
        with cluster(base, native=True) as dbs:
            verify_blog(base / "blog", dbs["blog"])
            verify_publications(base / "blog", dbs["blog"])
            verify_connection(base / "blog", dbs["blog"])
            examples.build(base, dbs)
            examples.verify(base, dbs)
            verify_service(base, dbs["gateway"])

"""Exercise both example projects in clean directories."""

import base64
import hashlib
import json
import re
import secrets
import sqlite3
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from decimal import ROUND_HALF_EVEN, Decimal
from email import policy
from email.parser import BytesParser
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlencode

from integration import (
    CLI,
    ENV,
    channel_revisions,
    file_request,
    png_size,
    record_revision,
    request,
    sample_png,
    server,
    validation_errors,
)
from outgoing import verify_receipt


def page(port, path, language="en"):
    client = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        client.request(
            "GET", path, headers={"Accept": "text/html", "Accept-Language": language}
        )
        response = client.getresponse()
        assert response.status == 200
        return response.read().decode()
    finally:
        client.close()


def check_locales(port, path, resource, english, turkish, stored):
    def render(url, header="tr-TR", language="tr", status=200, form=None):
        headers = {
            "Accept": "text/html",
            "Accept-Language": header,
            "Origin": f"http://127.0.0.1:{port}",
            "Content-Type": "application/x-www-form-urlencoded",
        }
        client = HTTPConnection("127.0.0.1", port, timeout=10)
        try:
            client.request(
                "POST" if form else "GET",
                url,
                urlencode(form) if form else None,
                headers,
            )
            response = client.getresponse()
            html = response.read().decode()
            assert response.status == status, (url, response.status)
            assert response.getheader("Content-Language") == language, (url, header)
            assert {"Accept", "Accept-Language"} <= set(
                response.getheader("Vary").split(", ")
            )
            assert f"<html lang='{language}'>" in html
            return html
        finally:
            client.close()

    def check(header_language):
        header, language = header_language
        html = render(path, header, language)
        assert stored in html
        assert (turkish if language == "tr" else english) in html
        assert (english if language == "tr" else turkish) not in html

    choices = [
        ("tr-TR, en;q=0.7", "tr"),
        ("tr;q=0.4,en-GB;q=0.6", "en"),
        ("de,TR;q=0.1", "tr"),
        ("tr;q=0,*", "en"),
        ("en;q=0, *;q=0.3", "tr"),
        ("fr, tr;q=1.1, tr-;q=1", "en"),
    ]
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(check, choices * 2))
    assert "Ana sayfa" in render("/")
    assert "Yeni kayıt" in render(resource + "/new")
    assert "Kayıt bulunamadı" in render(resource + "/999999", status=404)
    assert "Düzenle" in render(resource + "/1")
    edit = render(resource + "/1/edit")
    assert ("Konular" if path == "/read" else "Üyeler") in edit
    assert "Kaynak" in render("/clippings/new" if path == "/read" else "/ideas/new")
    if path == "/read":
        assert "value='Clipping'>Alıntı</option>" in render("/credits/new")
    else:
        assert "value='Idea'>Fikir</option>" in render("/contacts/new")
    before = request(port, "GET", resource, 200)
    if path == "/read":
        invalid = render(resource, status=422, form={"title": "Çığ <test>", "body": ""})
        assert "Tüm alanları doldurun." in invalid
        assert "Çığ &lt;test&gt;" in invalid and "<test>" not in invalid
    else:
        assert "Açık (" in render(path)
        assert "Tüm alanları doldurun." in render(
            resource, status=422, form={"name": ""}
        )
    assert request(port, "GET", resource, 200, **{"Accept-Language": "tr"}) == before


def comment_routes(port):
    collection = "/posts/2/comments"
    other = "/posts/1/comments"
    before = request(port, "GET", other, 200)
    data = {"body": "North shore", "author": "Kai"}
    created = request(port, "POST", collection, 201, data)
    assert created["post_id"] == 2
    record = f"{collection}/{created['id']}"
    wrong = f"{other}/{created['id']}"
    assert request(
        port, "GET", collection + "?q=shore&sort=author&direction=desc", 200
    ) == [created]
    assert request(port, "GET", collection + "?q=shore&limit=1&offset=1", 200) == []
    assert request(port, "GET", other, 200) == before
    assert f"href='{record}'" in page(port, collection)
    assert f"action='{record}'" in page(port, record + "/edit")
    for path in (
        "/posts/0/comments",
        "/posts/abc/comments",
        "/posts/999/comments/new",
        wrong,
        wrong + "/edit",
    ):
        request(port, "GET", path, 404)
    for method, values in (
        ("PUT", data),
        ("PATCH", {"body": "Moved"}),
        ("DELETE", None),
    ):
        request(port, method, wrong, 404, values)
    for method, path in (("POST", collection), ("PUT", record), ("PATCH", record)):
        request(port, method, path, 422, {**data, "post_id": 1})
    assert request(port, "GET", record, 200) == created
    updated = request(port, "PUT", record, 200, {"author": "Sam", "body": "Replaced"})
    assert updated["post_id"] == 2
    assert request(port, "PATCH", record, 200, {"body": "Changed"}) == {
        **updated,
        "body": "Changed",
    }
    client = HTTPConnection("127.0.0.1", port, timeout=5)
    headers = {
        "Accept": "text/html",
        "Content-Type": "application/x-www-form-urlencoded",
        "Origin": f"http://127.0.0.1:{port}",
    }
    try:
        for fields, status in (
            ({**data, "post_id": 1}, 422),
            ({**data, "body": " "}, 422),
            (data, 303),
        ):
            client.request(
                "POST", record, urlencode({**fields, "_method": "patch"}), headers
            )
            response = client.getresponse()
            raw = response.read().decode()
            assert response.status == status
            if status == 303:
                assert response.getheader("Location") == record
            if fields["body"] == " ":
                assert "role='alert'" in raw and f"action='{record}'" in raw
        assert request(port, "GET", record, 200) == created
    finally:
        client.close()
    assert f"href='{record}'>Open recent comment" in page(port, "/read")
    request(port, "DELETE", record, 204)
    request(port, "GET", record, 404)
    assert "Open recent comment" not in page(port, "/read")


def task_routes(port, project):
    api = "/api/v1/tasks"
    rows = request(port, "GET", api, 200)
    assert rows == request(port, "GET", "/tasks", 200)
    task = next(row for row in rows if row["project_id"] == project)
    path = f"{api}/{task['id']}"
    assert request(port, "GET", path, 200) == task
    assert "New record" not in page(port, api)
    detail = page(port, path)
    assert "Delete" not in detail and "Edit" not in detail
    request(port, "POST", api, 405, task)
    request(port, "PATCH", path, 405, {"done": False})
    request(port, "DELETE", path, 405)
    assert request(port, "GET", path, 200) == task
    grouped = f"/projects/{project}/tasks"
    assert request(port, "GET", grouped, 200) == [
        row for row in rows if row["project_id"] == project
    ]
    assert f"href='{grouped}/{task['id']}/edit'" in page(port, "/board")


def nested_comments(port):
    before = request(port, "GET", "/comments", 200)
    post = {"title": "First light", "body": "At dawn"}
    note = {"author": "Ela", "body": "One bird"}
    revision = request(port, "GET", "/_leaves/revision", 200)
    errors = validation_errors(
        port,
        "/posts",
        {**post, "comments_attributes": [note, {"author": False, "body": " "}]},
    )
    assert set(errors) == {
        ("comments_attributes[1][author]", "type"),
        ("comments_attributes[1][body]", "blank"),
    }
    errors = validation_errors(
        port, "/posts", {**post, "location_attributes": {"place": " "}}
    )
    assert set(errors) == {("location_attributes[place]", "blank")}
    for invalid in (
        None,
        {},
        [None],
        [{"author": "missing"}],
        [{**note, "body": " "}],
        [{**note, "post_id": 1}],
        [{**note, "extra": 1}],
        [{**note, "id": 0}],
        [{**note, "id": None}],
        [{**note, "_destroy": True}],
        [note] * 101,
    ):
        request(port, "POST", "/posts", 422, {**post, "comments_attributes": invalid})
    request(
        port,
        "POST",
        "/posts",
        404,
        {
            **post,
            "comments_attributes": [
                note,
                {"id": before[0]["id"], "body": "wrong parent"},
            ],
        },
    )
    assert request(port, "GET", "/_leaves/revision", 200) == revision
    assert request(port, "GET", "/comments", 200) == before
    assert request(port, "GET", "/posts?q=First%20light", 200) == []
    created = request(
        port, "POST", "/posts", 201, {**post, "comments_attributes": [note]}
    )
    path = f"/posts/{created['id']}"
    comment = request(port, "GET", "/comments?q=One%20bird", 200)[0]
    assert comment["post_id"] == created["id"]
    edit = {"id": comment["id"], "body": "Two birds"}
    for invalid in ({"_destroy": True}, {"post_id": 2}, {"_destroy": "true"}):
        request(
            port, "PATCH", path, 422, {"comments_attributes": [{**edit, **invalid}]}
        )
    errors = validation_errors(
        port,
        path,
        {"title": "Rejected edit", "comments_attributes": [{**edit, "body": None}]},
        "PATCH",
        language="tr",
    )
    assert errors == {("comments_attributes[0][body]", "blank"): "Bir değer girin."}
    assert request(port, "GET", path, 200) == created
    assert request(port, "GET", f"/comments/{comment['id']}", 200) == comment
    request(port, "PUT", path, 200, {**post, "comments_attributes": [edit]})
    assert request(port, "GET", f"/comments/{comment['id']}", 200) == {
        **comment,
        **edit,
    }
    assert "Two birds" in page(port, "/read")
    assert f"href='{path}/comments/{comment['id']}'>Open recent comment" in page(
        port, "/read"
    )
    return path


def nested_form(port):
    client = HTTPConnection("127.0.0.1", port, timeout=5)
    headers = {
        "Content-Type": "application/x-www-form-urlencoded",
        "Origin": f"http://127.0.0.1:{port}",
        "Accept": "text/html",
    }
    data = {
        "title": "Winter",
        "body": "Notes",
        "location_attributes[place]": "Pine <camp>",
        "comments_attributes[0][author]": "Ana",
        "comments_attributes[0][body]": "Cold",
        "comments_attributes[4][author]": "<Sam>",
        "comments_attributes[4][body]": " ",
    }
    try:
        for extra in (
            {},
            {"comments_attributes[4][post_id]": "2"},
            {"unlisted_attributes[0][text]": "omit"},
            {"location_attributes[post_id]": "1"},
            {"location_attributes[0][place]": "Sea"},
        ):
            client.request("POST", "/posts", urlencode({**data, **extra}), headers)
            response = client.getresponse()
            raw = response.read().decode()
            assert response.status == 422 and "role='alert'" in raw
            if not extra:
                assert "aria-errormessage='invalid-comments_attributes[4][body]'" in raw
                assert "invalid-comments_attributes[0][body]" not in raw
                assert "Pine &lt;camp&gt;" in raw and "Pine <camp>" not in raw
                assert "Ana" in raw and "&lt;Sam&gt;" in raw and "<Sam>" not in raw
            assert request(port, "GET", "/posts?q=Winter", 200) == []
            data["comments_attributes[4][body]"] = "Ice"
        invalid = post_form(
            port,
            "/posts",
            {
                **data,
                "visits_attributes[7][visited_on]": "2025-02-29",
                "visits_attributes[7][cost]": "bad",
            },
            422,
        )
        for key in ["visited_on", "cost"]:
            assert f"aria-errormessage='invalid-visits_attributes[7][{key}]'" in invalid
        assert request(port, "GET", "/posts?q=Winter", 200) == []
        client.request("POST", "/posts", urlencode(data), headers)
        response = client.getresponse()
        response.read()
        assert response.status == 303
        saved = request(port, "GET", response.getheader("Location"), 200)
        assert [
            row["body"]
            for row in request(port, "GET", "/comments", 200)
            if row["post_id"] == saved["id"]
        ] == ["Cold", "Ice"]
        assert "Pine &lt;camp&gt;" in page(port, "/read")
        assert "Pine &lt;camp&gt;" in page(port, f"/posts/{saved['id']}/edit")
    finally:
        client.close()


def post_form(port, path, data, status, target=None, language="en"):
    client = HTTPConnection("127.0.0.1", port, timeout=5)
    headers = {
        "Content-Type": "application/x-www-form-urlencoded",
        "Origin": f"http://127.0.0.1:{port}",
        "Accept": "text/html",
    }
    try:
        client.request(
            "POST", path, urlencode(data), {**headers, "Accept-Language": language}
        )
        response = client.getresponse()
        raw = response.read().decode()
        assert response.status == status, (path, response.status, raw)
        assert response.getheader("Location") == target
        return raw
    finally:
        client.close()


def check_decimals(app, options):
    journal = app.name == "journal"
    if journal:
        owner, child, key, label, feed = (
            "/posts/1",
            "readings",
            "elevation",
            "site",
            "/read",
        )
        whole, scale = 18, 6
        english, turkish = "1,245.007500 m", "1.245,007500 m"
    else:
        owner, child, key, label, feed = (
            "/projects/1",
            "estimates",
            "hours",
            "activity",
            "/board",
        )
        whole, scale = 5, 3
        english, turkish = "12.375 h", "12,375 sa"
    path = f"{owner}/{child}"
    maximum = "9" * whole + "." + "9" * scale
    prior = maximum[:-1] + "8"
    excess = "1" + "0" * whole
    fraction = "0." + "0" * scale + "1"
    tiny = "0." + "0" * (scale - 1) + "1"
    zero = "0." + "0" * scale

    def stats(query="", status=200):
        return request(port, "GET", f"{path}?stats={key}{query}", status)

    def expected_stats(rows):
        numbers = [Decimal(row[key]) for row in rows]
        total = sum(numbers, Decimal(zero))
        result = {
            "count": len(rows),
            "sum": str(total),
            "minimum": None,
            "maximum": None,
            "average": None,
            "span": None,
        }
        if numbers:
            average = (total / len(rows)).quantize(
                Decimal(tiny), rounding=ROUND_HALF_EVEN
            )
            result.update(
                minimum=str(min(numbers)),
                maximum=str(max(numbers)),
                average=str(average if average else abs(average)),
                span=str(max(numbers) - min(numbers)),
            )
        return result

    def check_summary(rows):
        summary = expected_stats(rows)
        if journal:
            mean = Decimal(summary["average"])
            span = Decimal(summary["span"])
            en = f"Mean elevation {mean:,.6f} m · Elevation difference {span:,.6f} m"
            tr = f"Ortalama yükseklik {mean:,.6f} m · Yükseklik farkı {span:,.6f} m"
        else:
            hours = Decimal(summary["sum"])
            en = f"Total estimate {hours:,.3f} h ({hours * 60:,.3f} min)"
            tr = f"Toplam tahmin {hours:,.3f} sa ({hours * 60:,.3f} dk)"
        assert en in page(port, feed), en
        assert tr.translate(str.maketrans(",.", ".,")) in page(port, feed, "tr"), tr
        assert stats() == summary

    with server(app, **options) as port:
        (seed,) = request(port, "GET", path, 200)
        assert english in page(port, feed)
        assert turkish in page(port, feed, "tr")
        assert stats() == expected_stats([seed])
        for invalid in ("", "id", label, "unknown", key + "&stats=" + key):
            request(port, "GET", f"{path}?stats={invalid}", 400)
        assert stats("&limit=0") == stats("&q=NoResults") == expected_stats([])
        stats("&sort=unknown", 400)
        stats("&direction=invalid", 400)
        stats("&offset=-1", 400)
        if journal:
            other = "/posts/2"
        else:
            created = request(port, "POST", "/projects", 201, {"name": "Separate"})
            other = f"/projects/{created['id']}"
        other_path = f"{other}/{child}"
        separate = request(port, "POST", other_path, 201, {label: "Other", key: "20"})
        assert request(port, "GET", f"{other_path}?stats={key}", 200) == expected_stats(
            [separate]
        )
        assert stats() == expected_stats([seed])
        assert (
            request(port, "GET", f"{path}?group={label}&q=Other&stats={key}", 200) == []
        )
        assert request(
            port, "GET", f"{other_path}?group={label}&q=Other&stats={key}", 200
        ) == [{"key": ["Other"], "stats": expected_stats([separate])}]
        request(port, "DELETE", f"{other_path}/{separate['id']}?lock_version=0", 204)
        if not journal:
            request(port, "DELETE", other, 204)
        form = page(port, path + "/1/edit")
        assert "inputmode='decimal'" in form and f"value='{seed[key]}'" in form
        parent = request(port, "GET", owner, 200)
        before = channel_revisions(port)
        for invalid in [
            None,
            True,
            1,
            1.25,
            "",
            " 1",
            ".",
            "2.",
            "--1",
            "+1",
            "1e3",
            "1,2",
            "NaN",
            "1.0.1",
            excess,
            "-" + excess,
            fraction,
            "1\u0000",
            "1" * 1025,
        ]:
            request(port, "POST", path, 422, {label: "Invalid", key: invalid})
            request(port, "PATCH", path + "/1", 422, {key: invalid, "lock_version": 0})
        bad = {label: "Invalid <site>", key: fraction}
        error = post_form(port, path, bad, 422, language="tr")
        assert "Basamak sayısını" in error and f"value='{fraction}'" in error
        assert "Invalid &lt;site&gt;" in error
        attr = child + "_attributes"
        request(
            port,
            "PATCH",
            owner,
            422,
            {
                "title" if journal else "name": "Rolled back",
                attr: [{label: "Valid", key: "1"}, bad],
            },
        )
        assert request(port, "GET", owner, 200) == parent
        assert request(port, "GET", path, 200) == [seed]
        assert channel_revisions(port) == before
        made = []
        values = [
            maximum,
            "-" + prior,
            "2",
            "-" + maximum,
            "-0.00",
            "-" + tiny,
            tiny,
            "00010.5",
            prior,
            "-2",
            "2.0",
        ]
        for value in values:
            made.append(request(port, "POST", path, 201, {label: "Sample", key: value}))
        assert made[0][key] == maximum and made[4][key] == zero
        assert made[7][key] == "10.5" + "0" * (scale - 1)
        assert made[2][key] == made[-1][key]
        check_summary([seed, *made])
        assert stats("&q=Sample") == expected_stats(made)
        grouped = f"{path}?group={label}"
        for bad in [
            "group=",
            f"group={label},",
            f"group={label},{label}",
            "group=missing",
            f"group={label}&group={key}",
            f"group={label}&sort={key}",
            f"group={label}&stats={label}",
            f"group={label}&min_count=-1",
            f"group={label}&min_count=2&max_count=1",
            f"group={label}&max_count=bad",
            "min_sum=1",
            f"stats={key}&max_sum=2",
            f"group={label}&min_sum=0",
            f"group={label}&sort=_sum",
            f"group={label}&stats={key}&min_sum=",
            f"group={label}&stats={key}&min_sum=0&min_sum=1",
            f"group={label}&stats={key}&max_sum=1e3",
            f"group={label}&stats={key}&max_sum=1.0&min_sum=1.000001",
            "min_count=1",
            "max_count=1",
            f"group={label}&q=Sample&q=Other",
            f"group={label}&sort=_count&sort={label}",
            f"group={label}&limit=1001",
        ]:
            request(port, "GET", path + "?" + bad, 400)
        counts = [
            {"key": ["Sample"], "count": len(made)},
            {"key": [seed[label]], "count": 1},
        ]
        assert (
            request(port, "GET", grouped + "&sort=_count&direction=desc", 200) == counts
        )
        assert request(port, "GET", grouped + "&min_count=2&limit=1", 200) == counts[:1]
        assert request(port, "GET", grouped + "&max_count=1", 200) == counts[1:]
        assert request(port, "GET", grouped + "&min_count=12", 200) == []
        assert request(
            port, "GET", grouped + "&sort=_count&offset=1&limit=1&stats=" + key, 200
        ) == [{"key": ["Sample"], "stats": expected_stats(made)}]
        assert request(port, "GET", grouped + "&stats=" + key + "&limit=0", 200) == []
        assert request(
            port, "GET", grouped + "&stats=" + key + "&min_count=2&max_count=11", 200
        ) == [{"key": ["Sample"], "stats": expected_stats(made)}]
        assert request(
            port, "GET", grouped + f",{key}&q=Sample&min_count=2&stats={key}", 200
        ) == [
            {
                "key": ["Sample", made[2][key]],
                "stats": expected_stats([made[2], made[-1]]),
            }
        ]
        distinct = sorted({row[key] for row in made}, key=Decimal)
        assert request(port, "GET", path + f"?group={key}&q=Sample", 200) == [
            {"key": [value], "count": sum(row[key] == value for row in made)}
            for value in distinct
        ]
        assert request(
            port,
            "GET",
            path + f"?group={key}&q=Sample&direction=desc&stats={key}&offset=1&limit=3",
            200,
        ) == [
            {
                "key": [value],
                "stats": expected_stats([row for row in made if row[key] == value]),
            }
            for value in distinct[::-1][1:4]
        ]
        ranked = path + f"?group={key}&q=Sample&stats={key}&sort=_sum"
        per_value = [
            {
                "key": [value],
                "stats": expected_stats([r for r in made if r[key] == value]),
            }
            for value in distinct
        ]
        per_value.sort(key=lambda entry: Decimal(entry["stats"]["sum"]))
        assert request(port, "GET", ranked, 200) == per_value
        assert (
            request(
                port,
                "GET",
                ranked + "&min_sum=0&max_sum=4&direction=desc&limit=1&offset=1",
                200,
            )
            == [
                item
                for item in reversed(per_value)
                if 0 <= Decimal(item["stats"]["sum"]) <= 4
            ][1:2]
        )
        assert request(
            port, "GET", ranked + "&min_sum=4&max_sum=4.00&min_count=2", 200
        ) == [{"key": [made[2][key]], "stats": expected_stats([made[2], made[-1]])}]
        assert (
            request(port, "GET", ranked + f"&min_sum={prior}1&limit=1", 200)
            == per_value[-1:]
        )
        assert (
            request(port, "GET", ranked + f"&max_sum=-{prior}1&limit=1", 200)
            == per_value[:1]
        )
        assert (
            request(port, "GET", ranked + "&offset=9223372036854775807&limit=1", 200)
            == []
        )
        assert request(port, "GET", ranked + "&min_sum=1&limit=0", 200) == []
        order = [3, 1, 9, 5, 4, 6, 2, 10, 7, 8, 0]
        for direction, positions in [
            ("asc", order),
            ("desc", [0, 8, 7, 2, 10, 6, 4, 5, 9, 1, 3]),
        ]:
            url = path + f"?q=Sample&sort={key}&direction={direction}"
            expected = [made[i] for i in positions]
            assert request(port, "GET", url, 200) == expected
            assert request(port, "GET", url + "&limit=3&offset=1", 200) == expected[1:4]
            # Both signs of a halfway result, with sums wider than the field.
            for offset in (0, 1, 4, 9):
                assert stats(
                    f"&q=Sample&sort={key}&direction={direction}&limit=2&offset={offset}"
                ) == expected_stats(expected[offset : offset + 2])
        member = path + "/" + str(made[0]["id"])
        assert maximum in page(port, member + "/edit")
        updated = request(
            port, "PATCH", member, 200, {key: "-000.50", "lock_version": 0}
        )
        assert updated[key] == "-0.5" + "0" * (scale - 1)
        request(port, "PATCH", member, 409, {key: maximum, "lock_version": 0})
        post_form(
            port,
            member,
            {label: "Sample", key: " -02,25 ", "_method": "patch", "lock_version": 1},
            303,
            member,
        )
        final = request(port, "GET", member, 200)
        assert final[key] == "-2.25" + "0" * (scale - 2) and final["lock_version"] == 2
        prefix = attr + "[2]"
        fields = {k: v for k, v in parent.items() if k != "id"}
        nested = {
            **fields,
            "_method": "patch",
            f"{prefix}[{key}]": fraction,
            f"{prefix}[{label}]": "Nested",
        }
        post_form(port, owner, nested, 422)
        post_form(port, owner, {**nested, f"{prefix}[{key}]": "009,8"}, 303, owner)
        (row,) = request(port, "GET", path + "?q=Nested", 200)
        assert row[key] == "9.8" + "0" * (scale - 1)
        request(
            port,
            "PATCH",
            owner,
            200,
            {attr: [{"id": row["id"], key: maximum, "lock_version": 0}]},
        )
    with server(app, **options) as port:
        assert request(port, "GET", member, 200) == final
        edited = request(port, "GET", path + "/" + str(row["id"]), 200)
        assert edited[key] == maximum and edited["lock_version"] == 1
        check_summary([seed, final, *made[1:], edited])
        assert request(port, "GET", grouped + "&q=Sample&stats=" + key, 200) == [
            {"key": ["Sample"], "stats": expected_stats([final, *made[1:]])}
        ]
        for item in [final, *made[1:], edited]:
            request(
                port,
                "DELETE",
                f"{path}/{item['id']}?lock_version={item['lock_version']}",
                204,
            )
        assert request(port, "GET", path, 200) == [seed]
        assert stats() == expected_stats([seed])
        assert ("Mean elevation" if journal else "Total estimate") not in page(
            port, feed
        )
    print(
        app.name,
        "decimal precision, scoped calculations, signed sorting, nested rollback, edit and restart passed",
    )


def check_zone_preferences(app, options):
    if "LEAVES_DATABASE_URL" in options:
        # The pure Blood PostgreSQL adapter does not support production sign-in.
        return
    journal = app.name == "journal"
    owner = "/posts/1" if journal else "/projects/1"
    child = "observations" if journal else "milestones"
    key = "observed_at" if journal else "due_at"
    title = "description" if journal else "title"
    feed = "/read" if journal else "/board"
    resource = f"{owner}/{child}"
    menu = "/_leaves/time-zone"
    zones = "America/New_York,Asia/Kathmandu"

    with tempfile.TemporaryDirectory() as tmp:
        gate = Path(tmp) / "key"
        secret = secrets.token_hex(32)
        gate.write_text(secret)
        gate.chmod(0o600)
        production = {
            **options,
            "LEAVES_ENV": "production",
            "LEAVES_GATE_FILE": str(gate),
        }
        if "PGDATABASE" not in options:
            production["LEAVES_DATABASE"] = str(app / "development.sqlite3")
        env = {**production, "LEAVES_TIME_ZONES": zones}
        ada = {
            "Authorization": f"Gateway {secret}",
            "X-Leaves-Role": "editor",
            "X-Leaves-User": "ada",
            "X-Leaves-Host": "north.localhost",
        }
        reader = {**ada, "X-Leaves-Role": "reader", "X-Leaves-User": "leo"}
        south = {**ada, "X-Leaves-Host": "south.localhost"}

        def browser(port, user, url, data=None, status=200):
            client = HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                client.request(
                    "GET" if data is None else "POST",
                    url,
                    None if data is None else urlencode(data),
                    {
                        **user,
                        "Origin": f"http://127.0.0.1:{port}",
                        "Accept": "text/html",
                        "Content-Type": "application/x-www-form-urlencoded",
                        "Accept-Language": "tr",
                    },
                )
                response = client.getresponse()
                body = response.read().decode()
                assert response.status == status, (url, response.status, body[:90])
                if status == 303:
                    assert response.getheader("Location") == menu
                return body
            finally:
                client.close()

        for invalid in ["No/Such_Zone", "UTC,UTC", "Asia/Kathmandu,,UTC", ",UTC"]:
            result = subprocess.run(
                ["./app-server", "server", "0"],
                cwd=app,
                env={**ENV, **production, "LEAVES_TIME_ZONES": invalid},
                check=False,
                timeout=5,
                capture_output=True,
            )
            assert result.returncode and b"LEAVES_TIME_ZONES" in result.stderr
        with server(app, **production) as port:
            assert menu not in browser(port, ada, "/")
            request(port, "GET", menu, 404, **ada)
        with server(app, **env) as port:
            assert menu in browser(port, reader, "/")
            assert "Saat dilimi" in browser(port, reader, menu)
            request(port, "GET", menu, 401)
            request(port, "GET", menu, 404, **{**ada, "X-Leaves-User": ""})
            for user, name in [(ada, "America/New_York"), (reader, "Asia/Kathmandu")]:
                browser(port, user, menu, {"time_zone": name}, 303)
            assert "21:15:30 UTC-05:00" in browser(port, ada, feed)
            assert "08:00:30 UTC+05:45" in browser(port, reader, feed)
            assert "02:15:30 UTC+00:00" in browser(port, south, feed)
            assert "value='Asia/Kathmandu' selected" in browser(port, reader, menu)
            assert "value='2024-02-29T21:15:30'" in browser(
                port, ada, resource + "/1/edit"
            )
            marker = "name='_leaves_zone' value='America/New_York'"
            assert marker in browser(port, ada, resource + "/1/edit")
            assert marker in browser(port, ada, owner + "/edit")
            before = request(port, "GET", resource, 200, **ada)
            assert before == request(port, "GET", resource, 200, **reader)
            browser(
                port,
                reader,
                resource,
                {title: "Read only", key: "2024-03-01T12:00"},
                403,
            )
            browser(port, ada, menu, {"time_zone": "Asia/Kathmandu"}, 303)
            stale = {
                "_leaves_zone": "America/New_York",
                title: "Stale",
                key: "2024-02-29T21:15:30",
            }
            assert "Saat diliminiz değişti" in browser(port, ada, resource, stale, 409)
            fields = request(port, "GET", owner, 200, **ada)
            group = f"{child}_attributes[0]"
            edit = {k: v for k, v in fields.items() if k != "id"}
            edit.update(
                {
                    "_method": "patch",
                    "_leaves_zone": "America/New_York",
                    f"{group}[{title}]": "Stale",
                    f"{group}[{key}]": "2024-03-01T10:00",
                }
            )
            browser(port, ada, owner, edit, 409)
            assert request(port, "GET", resource, 200, **ada) == before
            assert request(port, "GET", owner, 200, **ada) == fields
        with server(app, **production, LEAVES_TIME_ZONES="UTC") as port:
            assert "02:15:30 UTC+00:00" in browser(port, ada, feed)
        with server(app, **env) as port:
            for user in (ada, reader):
                assert (
                    request(port, "GET", menu, 200, **user)["time_zone"]
                    == "Asia/Kathmandu"
                )
                browser(port, user, menu, {"time_zone": ""}, 303)
                assert "02:15:30 UTC+00:00" in browser(port, user, feed)
    print(
        app.name,
        "authenticated zone settings, host isolation, stale forms, restart and reset passed",
    )


def check_time_zones(app, options):
    if app.name == "journal":
        owner, child, key, title, feed = (
            "/posts/1",
            "observations",
            "observed_at",
            "description",
            "/read",
        )
    else:
        owner, child, key, title, feed = (
            "/projects/1",
            "milestones",
            "due_at",
            "title",
            "/board",
        )
    path = f"{owner}/{child}"
    invalid = subprocess.run(
        ["./app-server", "server", "0"],
        check=False,
        cwd=app,
        capture_output=True,
        timeout=5,
        env={**ENV, **options, "LEAVES_TIME_ZONE": "No/Such_Zone"},
    )
    assert invalid.returncode and b"LEAVES_TIME_ZONE" in invalid.stderr
    with server(app, **options, LEAVES_TIME_ZONE="America/New_York") as port:
        (seed,) = request(port, "GET", path, 200)
        assert seed[key] == "2024-03-01T02:15:30Z"
        assert "29 Şubat 2024 21:15:30 UTC-05:00" in page(port, feed, "tr")
        assert "02/29/2024 21:15:30 UTC-05:00" in page(port, path)
        form = page(port, path + "/1/edit")
        assert "America/New_York" in form and "type='datetime-local'" in form
        assert "value='2024-02-29T21:15:30'" in form
        unchanged = channel_revisions(port)
        for bad in [
            "2024-11-03T01:30",
            "2024-11-03T01:30:00-04:00",
            "2023-02-29T12:00:00Z",
            "2024-02-01T10:60:00Z",
            None,
        ]:
            request(port, "POST", path, 422, {key: bad, title: "Invalid"})
            request(port, "PATCH", path + "/1", 422, {key: bad, "lock_version": 0})
        assert request(port, "GET", path, 200) == [seed]
        gap = {key: "2024-03-10T02:30", title: "Skipped"}
        assert "clock skips" in post_form(port, path, gap, 422)
        first = {key: "2024-11-03T01:30", title: "First <time>"}
        fold = "_fold_" + key
        choices = post_form(port, path, first, 422)
        assert "First (UTC-04:00)" in choices and "Second (UTC-05:00)" in choices
        assert f"name='{fold}'" in choices and "value='2024-11-03T01:30'" in choices
        post_form(port, path, {**first, fold: "invalid"}, 422)
        parent = request(port, "GET", owner, 200)
        attrs = {k: v for k, v in parent.items() if k != "id"}
        prefix = child + "_attributes[3]"
        nested = {
            **attrs,
            "_method": "patch",
            f"{prefix}[{key}]": first[key],
            f"{prefix}[{title}]": "Second",
        }
        retry = post_form(port, owner, nested, 422, language="tr")
        assert f"name='{prefix}[{fold}]'" in retry and "İkinci (UTC-05:00)" in retry
        assert channel_revisions(port) == unchanged
        assert request(port, "GET", owner, 200) == parent
        post_form(port, owner, {**nested, f"{prefix}[{fold}]": "later"}, 303, owner)
        (second,) = [
            row for row in request(port, "GET", path, 200) if row["id"] != seed["id"]
        ]
        assert second[key] == "2024-11-03T06:30:00Z"
        member = f"{path}/{second['id']}"
        assert "value='later' selected" in page(port, member + "/edit")
        post_form(
            port,
            member,
            {**first, fold: "earlier", "_method": "patch", "lock_version": 0},
            303,
            member,
        )
        changed = request(port, "GET", member, 200)
        assert changed[key] == "2024-11-03T05:30:00Z" and changed["lock_version"] == 1
        assert "value='earlier' selected" in page(port, member + "/edit")
        assert "First &lt;time&gt;" in page(port, feed)
        request(port, "PATCH", member, 409, {key: second[key], "lock_version": 0})
    with server(app, **options, LEAVES_TIME_ZONE="Asia/Kathmandu") as port:
        assert request(port, "GET", member, 200) == changed
        assert "11:15:00 UTC+05:45" in page(port, member)
        fresh = request(
            port, "PATCH", member, 200, {key: "1969-12-31T23:59:59Z", "lock_version": 1}
        )
        assert fresh[key] == "1969-12-31T23:59:59Z"
    with server(app, **options) as port:
        assert "12/31/1969 23:59:59 UTC+00:00" in page(port, member)
        request(port, "DELETE", member + "?lock_version=2", 204)
        assert request(port, "GET", path, 200) == [seed]


def check_rich_text(app, options):
    journal = app.name == "journal"
    parent, detail, field, feed = (
        ("/posts/1", "/posts/1", "body", "/read")
        if journal
        else ("/projects/1", "/projects/1/brief", "summary", "/board")
    )
    key = field if journal else "brief_attributes[summary]"
    raw = (
        "## Lake & sky\n**__Day__** ~~mist~~\n- Water\n- İz 🐾\n"
        "> <em>literal</em> \\*\\*plain\\*\\*\n`**Code**`\n</textarea><b>ice</b>"
    )
    raw += "\n[**Lake**](/posts?x=1&y=2) [test](javascript:alert(1))"
    with server(app, **options) as port:
        saved = request(port, "GET", detail, 200)
        form = {"_method": "patch"}
        if journal:
            form["title"] = saved["title"]
        else:
            form.update(
                {
                    "name": request(port, "GET", parent, 200)["name"],
                    "brief_attributes[id]": saved["id"],
                }
            )
        edit = page(port, parent + "/edit", "tr")
        assert f"id='rich-{key}' name='{key}'" in edit and "Kalın" in edit
        assert f"for='rich-{key}'" in edit and "data-rich required" in edit
        for invalid in ["****", "##  \n-  \n>  ", "**__ __**", "[** **](/path)"]:
            request(port, "PATCH", detail, 422, {field: invalid})
            post_form(port, parent, {**form, key: invalid}, 422)
        assert request(port, "GET", detail, 200) == saved
        post_form(port, parent, {**form, key: raw.replace("\n", "\r\n")}, 303, parent)
        assert request(port, "GET", detail, 200) == {**saved, field: raw}
        assert "&lt;/textarea&gt;&lt;b&gt;ice&lt;/b&gt;" in page(port, detail + "/edit")
    with server(app, **options) as port:
        assert request(port, "GET", detail, 200)[field] == raw
        for url in [feed, detail]:
            markup = page(port, url)
            for value in (
                "<h2>Lake &amp; sky</h2>",
                "<strong><em>Day</em></strong> <s>mist</s>",
                "<ul><li>Water</li><li>İz 🐾</li></ul>",
                "<blockquote>&lt;em&gt;literal&lt;/em&gt; **plain**</blockquote>",
                "<code>**Code**</code>",
                "<a href='/posts?x=1&amp;y=2' rel='nofollow noopener noreferrer'><strong>Lake</strong></a>",
                "[test](javascript:alert(1))",
                "&lt;/textarea&gt;&lt;b&gt;ice&lt;/b&gt;",
            ):
                assert value in markup, (url, value)
            assert "<b>ice</b>" not in markup
            assert "href='javascript:" not in markup
            if not journal and url == feed:
                assert "href='/projects/1/brief'>View brief</a>" in markup
        plain = "First\nSecond **bold** and `code`. **unfinished"
        request(port, "PATCH", detail, 200, {field: plain})
        assert (
            "First<br>Second <strong>bold</strong> and <code>code</code>. **unfinished"
            in page(port, feed)
        )
        assert request(port, "PATCH", detail, 200, {field: saved[field]}) == saved
    print(
        f"{app.name} links, formatting, literal HTML, empty marks, nested validation and restart passed"
    )


def check_rich_files(app, options):
    journal = app.name == "journal"
    table, detail, field, feed = (
        ("posts", "/posts/1", "body", "/read")
        if journal
        else ("briefs", "/projects/1/brief", "summary", "/board")
    )
    endpoint = f"/_leaves/embeds/{table}?name="
    content = bytes(range(256)) * 2048
    image = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
    )
    with server(app, **options) as port:
        saved = request(port, "GET", detail, 200)
        for name, status, body in (
            ("empty.txt", 422, b""),
            ("big.bin", 413, content + b"!"),
            ("bad.png", 415, b"<html>not an image</html>"),
            ("unsafe.svg", 415, b"<svg/>"),
            ("..%2Fevil.txt", 422, image),
            ("a.txt&name=b.txt", 422, image),
        ):
            file_request(port, "POST", status, body, path=endpoint + name)
        file_request(
            port,
            "POST",
            403,
            content[:2],
            path=endpoint + "n.txt",
            Origin="https://elsewhere.invalid",
        )
        file_request(
            port,
            "POST",
            415,
            image,
            path=endpoint + "map.png",
            **{"Content-Type": "image/png"},
        )

        def stage(name, data):
            raw, _ = file_request(port, "POST", 201, data, path=endpoint + name)
            result = json.loads(raw)
            assert result["filename"] == name
            return result["url"]

        file_request(port, "POST", 422, image[:39], path=endpoint + "broken.png")
        file_request(port, "POST", 413, sample_png(1, 8193), path=endpoint + "tall.png")
        photo = stage("map.png", image)
        small = photo + "?variant=thumb"
        preview = photo + "?variant=preview"
        assert png_size(file_request(port, "GET", 200, path=small)[0]) == (1, 1)
        file_request(port, "GET", 400, path=photo + "?variant=other")
        hidden = stage("file.bin", image)
        file_request(port, "GET", 415, path=hidden + "?variant=preview")
        target = stage("book.bin", content)
        assert file_request(port, "GET", 200, path=photo)[0] == image
        draft = f"**Index** ![Plan & map]({photo})\n![Book]({target})"
        missing = f"/_leaves/embeds/{table}/f" + "0" * 64
        bad = draft + f" ![Lost]({missing})"
        request(port, "PATCH", detail, 409, {field: bad})
        assert request(port, "GET", detail, 200) == saved
        assert file_request(port, "GET", 200, path=target)[0] == content
        request(port, "PATCH", detail, 409, {field: f"![Book]({target})" * 33})
        assert request(port, "GET", detail, 200) == saved
        if journal:
            result = request(port, "PATCH", detail, 200, {field: draft})
            assert result[field] == draft
        else:
            request(
                port,
                "PATCH",
                "/projects/1",
                200,
                {"brief_attributes": {"id": saved["id"], field: draft}},
            )
        assert request(port, "GET", detail, 200) == {**saved, field: draft}
    with server(app, **options) as port:
        for url in (feed, detail):
            markup = page(port, url)
            assert f"<a class='rich-file' href='{photo}' download>" in markup
            assert f"src='{preview}' alt='Plan &amp; map'" in markup
            assert f"href='{target}' download><span>Book</span>" in markup
        assert file_request(port, "GET", 200, path=target)[0] == content
        raw, tag = file_request(port, "GET", 200, path=preview)
        assert tag and png_size(raw) == (1, 1)
        file_request(port, "GET", 304, path=preview, **{"If-None-Match": tag})
        file_request(port, "GET", 415, path=target + "?variant=thumb")
        request(port, "PATCH", detail, 409, {field: f"![Missing]({missing})"})
        assert request(port, "GET", detail, 200)[field] == draft
        assert file_request(port, "GET", 200, path=photo)[0] == image
        assert request(port, "PATCH", detail, 200, {field: saved[field]}) == saved
        file_request(port, "GET", 404, path=target)
        file_request(port, "GET", 404, path=photo)
        file_request(port, "GET", 404, path=preview, **{"If-None-Match": tag})
    print(
        f"{app.name} embedded image, file limits, retries, rollback, restart and cleanup passed"
    )


def check_link_import(app, options):
    if app.name == "journal":
        links, owner, target, field = "taggings", "post_id", "topic_id", "context"
        feed, title = "/read", "Konu bağlamını ayarla"
    else:
        links, owner, target, field = "memberships", "project_id", "member_id", "role"
        feed, title = "/board", "Üye görevlerini ayarla"
    url = f"/imports/{links}"
    edit = f"{url}?{owner}=1"
    update = url + "?on_duplicate=update"
    first = {owner: 1, target: 1, field: "Review <A>"}
    second = {owner: 1, target: 2, field: "Second"}

    def records(port):
        return {row["id"]: row for row in request(port, "GET", f"/{links}", 200)}

    with server(app, **options) as port:
        original = records(port)
        saved = next(
            row for row in original.values() if row[owner] == 1 and row[target] == 1
        )
        assert f"href='{edit}'" in page(port, feed)
        assert title in page(port, edit, "tr")
        assert page(port, edit).count("type='checkbox'") == 2
        assert page(port, edit + "&after=1").count("type='checkbox'") == 1
        request(port, "GET", edit + f"&{owner}=2", 400)
        request(port, "POST", url + "?on_duplicate=replace", 400, [second])
        request(port, "POST", url, 415, [first], "text/plain")
        for invalid in (
            [],
            [first, first],
            [second] * 101,
            [first, {**second, field: " "}],
            [{**first, field: "x" * 121}],
            [{**first, "id": 9}],
            [{**first, owner: 0}],
        ):
            request(port, "POST", update, 422, invalid)
        request(port, "POST", url + "?on_duplicate=raise", 409, [second, first])
        request(port, "POST", update, 409, [first, {**second, target: 999999}])
        assert records(port) == original
        (added,) = request(port, "POST", url, 200, [first, second])
        assert added == {**second, "id": added["id"]}
        assert records(port) == {**original, added["id"]: added}
        assert request(port, "POST", url, 200, [first, second]) == []
        changed = request(port, "POST", update, 200, [first, second])
        assert {row["id"]: row for row in changed} == {
            saved["id"]: {**saved, **first},
            added["id"]: added,
        }
        assert "Review &lt;A&gt;" in page(port, edit)

        def submit(ids, status, origin=True):
            client = HTTPConnection("127.0.0.1", port, timeout=5)
            headers = {
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "text/html",
            }
            if origin:
                headers["Origin"] = f"http://127.0.0.1:{port}"
            try:
                client.request(
                    "POST",
                    update,
                    urlencode({owner: 1, target: ids, field: "  Güncel  "}, doseq=True),
                    headers,
                )
                reply = client.getresponse()
                body = reply.read()
                assert reply.status == status, (reply.status, body)
                if status == 303:
                    assert reply.getheader("Location") == feed
                if status == 422:
                    assert b"role='alert'" in body
            finally:
                client.close()

        submit([1], 403, False)
        submit([], 422)
        submit([2, 2], 422)
        submit([1, 2], 303)
    with server(app, **options) as port:
        assert records(port) == {
            **original,
            saved["id"]: {**saved, field: "Güncel"},
            added["id"]: {**added, field: "Güncel"},
        }
        request(port, "DELETE", f"/{links}/{added['id']}", 204)
        request(port, "POST", update, 200, [{**first, field: saved[field]}])
        assert records(port) == original
    print(
        f"{links} conflict modes, validation, form origin, rollback and restart passed"
    )
    index = (
        f"{links}_{owner}_{target}_key"
        if options.get("PGDATABASE") or options.get("LEAVES_DATABASE_URL")
        else f"sqlite_autoindex_{links}_1"
    )
    by_name = update + "&unique_by=" + index
    by_id = update + "&unique_by=id"
    high = {**second, "id": 7010}
    retained = {**saved, field: "By ID"}
    with server(app, **options) as port:
        for suffix in ("", "missing", "id&unique_by=id", "wrong%27name", "id&x=no"):
            request(port, "POST", update + "&unique_by=" + suffix, 400, [first])
        request(
            port, "POST", url + "?on_duplicate=raise&unique_by=" + index, 400, [first]
        )
        request(port, "POST", by_name, 422, [retained])
        for bad in (
            [second],
            [{**high, "id": "7010"}],
            [{**high, "id": False}],
            [{**high, "id": 0}],
            [{**high, "id": -1}],
            [{**high, "id": 9007199254740992}],
            [{**high, "id": saved["id"]}, retained],
        ):
            request(port, "POST", by_id, 422, bad)
        request(port, "POST", by_id, 409, [{**high, "id": saved["id"]}])
        request(port, "POST", by_id, 409, [retained, {**high, target: 999999}])
        assert records(port) == original
        assert request(port, "POST", by_name, 200, [first]) == [{**saved, **first}]
        assert request(port, "POST", url + "?unique_by=" + index, 200, [first]) == []
        inserted = request(port, "POST", by_id, 200, [retained, high])
        assert {r["id"]: r for r in inserted} == {saved["id"]: retained, 7010: high}
        assert request(port, "POST", url + "?unique_by=id", 200, [high]) == []
        request(port, "POST", url + "?unique_by=id&on_duplicate=raise", 409, [high])
        request(port, "POST", by_id, 409, [saved, {**high, "id": 7009}])
        assert records(port) == {**original, saved["id"]: retained, 7010: high}
    with server(app, **options) as port:
        assert request(port, "GET", f"/{links}/7010", 200) == high
        request(port, "DELETE", f"/{links}/7010", 204)
        assert request(port, "POST", by_id, 200, [saved]) == [saved]
        generated = request(port, "POST", f"/{links}", 201, second)
        assert generated["id"] > high["id"]
        request(port, "DELETE", f"/{links}/{generated['id']}", 204)
        assert records(port) == original
    print(
        f"{links} primary IDs, index names, rollback, restart and automatic IDs passed"
    )


def check_assignment(app, options):
    if app.name == "journal":
        home, parent, child, key, text, source = (
            "/read",
            "posts",
            "clippings",
            "post_id",
            "body",
            "Comment",
        )
        title = "Alıntıları ata"
    else:
        home, parent, child, key, text, source = (
            "/board",
            "projects",
            "ideas",
            "project_id",
            "title",
            "Task",
        )
        title = "Fikirleri ata"
    path = "/assign-" + child
    table = "/" + child
    assigned = f"/{parent}/1/{child}"

    def submit(port, pairs, status, origin=True):
        headers = {
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "text/html",
        }
        if origin:
            headers["Origin"] = f"http://127.0.0.1:{port}"
        client = HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            client.request("POST", path, urlencode(pairs), headers)
            response = client.getresponse()
            body = response.read().decode()
            assert response.status == status, (status, response.status, body)
            if status == 303:
                assert response.getheader("Location") == assigned
            return body
        finally:
            client.close()

    with server(app, **options) as port:
        assert path in page(port, home) and title in page(port, path, "tr")
        saved = [
            request(
                port,
                "POST",
                table,
                201,
                {text: f"Bulk <{i}> & test", "source_type": source, "source_id": 1},
            )
            for i in range(4)
        ]
        a, b, c, d = [row["id"] for row in saved]
        payload = {key: 1, "ids": [a, b]}
        markup = page(port, path)
        assert (
            "Bulk &lt;0&gt; &amp; test" in markup and f"name='{key}' required" in markup
        )
        for invalid in [
            {},
            {key: 1},
            {"ids": [a]},
            {key: 0, "ids": [a]},
            {**payload, "extra": 1},
            *[
                {key: 1, "ids": ids}
                for ids in ([], [a, a], [0], [-1], ["1"], list(range(1, 102)))
            ],
        ]:
            request(port, "POST", path, 422, invalid)
        request(port, "POST", path, 415, payload, "text/plain")
        request(port, "POST", path, 409, {key: 999999, "ids": [a, b]})
        request(port, "POST", path, 409, {key: 1, "ids": [a, 999999]})
        request(port, "GET", path + "?after=-1", 400)
        submit(port, [(key, 1), ("ids", a)], 403, False)
        assert "role='alert'" in submit(port, [(key, 1)], 422)
        submit(port, [(key, 1), (key, 1), ("ids", a)], 422)
        assert request(port, "GET", table + f"/{a}", 200) == saved[0]
        assert request(port, "POST", path, 200, payload) == {"assigned": 2}
        request(port, "POST", path, 409, {key: 1, "ids": [c, b]})
        assert "No records were assigned" in submit(
            port, [(key, 1), ("ids", c), ("ids", b)], 409
        )
        assert request(port, "GET", table + f"/{c}", 200) == saved[2]
        assert "Bulk &lt;0&gt;" not in page(port, path)
        submit(port, [(key, 1), ("ids", c), ("ids", d)], 303)
    with server(app, **options) as port:
        assert request(port, "GET", assigned + "?q=Bulk", 200) == [
            {**row, key: 1} for row in saved
        ]
        assert "Bulk &lt;" not in page(port, path)
        for row in saved:
            request(port, "DELETE", table + f"/{row['id']}", 204)
    print(
        app.name,
        "assignment forms and JSON, conflict rollback, sources and restart passed",
    )


def check_batches(app, options):
    journal = app.name == "journal"
    if journal:
        feed, collection, path = "/read", "/posts", "/posts/1/outings"
        query, translated = "Lake", "Yazılara göz at"
    else:
        feed, collection, path = "/board", "/tasks", "/projects/1/shifts"
        query, translated = "Printing", "Görevlere göz at"

    with server(app, **options) as port:

        def get(url):
            return request(port, "GET", url, 200)

        home = page(port, feed, "tr")
        assert (
            translated in home
            and f"href='{collection}?batch=20&amp;direction=desc'" in home
        )
        assert get(collection + "?batch=20&direction=desc")["records"] == get(
            collection + "?direction=desc&limit=20"
        )
        expected = get(path)
        assert len(expected) == 3
        first = get(path + "?batch=2")
        assert first == {"records": expected[:2], "next": path + "?batch=2&after=2"}
        assert get(first["next"]) == {"records": expected[2:], "next": None}
        assert get(path + "?batch=3") == {"records": expected, "next": None}
        assert get(path + "?batch=1000&after=9223372036854775807") == {
            "records": [],
            "next": None,
        }
        assert get(path + "?batch=1&start=3&finish=1")["records"] == []
        start = path + "?batch=1&direction=desc&start=2&finish=1&q=" + query
        selected = get(start)
        assert selected["records"] == [expected[1]]
        link = selected["next"]
        assert link.startswith(path + "?batch=1&after=2&") and "q=" + query in link
        assert get(link) == {"records": [expected[0]], "next": None}
        html = page(port, start, "tr")
        assert f"rel='next' href='{link.replace('&', '&amp;')}'" in html
        assert "Sonraki sayfa" in html and "name='finish' value='1'" in html
        assert "rel='next'" not in page(port, link)
        request(port, "GET", path.replace("/1/", "/999999/") + "?batch=1", 404)
        for invalid in (
            "batch=0",
            "batch=-1",
            "batch=1.0",
            "batch=1001",
            "batch=",
            "after=2",
            "batch=1&after=-1",
            "batch=1&finish=9223372036854775808",
            "batch=2&batch=1",
            "batch=1&after=1&after=2",
            "batch=1&start=",
            "batch=1&sort=minutes",
            "batch=1&offset=0",
            "batch=1&limit=2",
            "batch=1&stats=minutes",
            "batch=1&group=id",
            "batch=1&result=count",
            "batch=1&pick=id",
            "batch=1&pluck=id",
            "batch=1&direction=left",
            "batch=1&q=x&q=y",
        ):
            request(port, "GET", path + "?" + invalid, 400)
    print(app.name, "bounded lists, query validation, links and nested cursors passed")


def check_projections(app, options):
    journal = app.name == "journal"
    if journal:
        parent, child, kind, measure = "posts", "outings", "trail", "distance"
        label, amount = "Lake loop", "2.125"
        loose, foreign = "clippings", "post_id"
    else:
        parent, child, kind, measure = "projects", "shifts", "activity", "cost"
        label, amount = "Printing", 2125
        loose, foreign = "ideas", "project_id"
    path = f"/{parent}/1/{child}"
    with server(app, **options) as port:

        def get(query):
            return request(port, "GET", path + "?" + query, 200)

        assert request(
            port, "GET", f"/{loose}?pluck={foreign},source_type,source_id", 200
        ) == [[None, None, None]]
        assert request(port, "GET", f"/{loose}?pick={foreign}", 200) is None
        assert request(port, "GET", f"/{loose}?result=exists", 200) is True
        if journal:
            assert request(port, "GET", "/posts/2/outings?result=count", 200) == 0
            assert request(port, "GET", "/posts/2/outings?result=last", 200) is None
            assert request(
                port, "GET", "/posts/1/labels?pluck=subject_type,name", 200
            ) == [["Post", "Winter walk"]]
            assert request(
                port, "GET", "/comments/1/labels?pluck=subject_type,name", 200
            ) == [["Comment", "Shore report"]]
            request(port, "GET", "/labels?pluck=via_subject_post_id", 400)
        else:
            tasks = request(port, "GET", "/projects/1/tasks?pluck=title,done", 200)
            assert tasks == [["Draw the cover", True], ["Proofread the index", False]]
            assert tasks[0][1] is True and tasks[1][1] is False
            assert (
                request(port, "GET", "/api/v1/tasks?pick=done&offset=1", 200) is False
            )
            assert (
                request(port, "GET", "/projects/1/notes?pick=body", 200)
                == "Check the margins"
            )
            assert (
                request(port, "GET", "/tasks/1/notes?pick=body", 200) == "Use blue ink"
            )
        assert get(f"pick={kind},{measure},lock_version") == [label, amount, 0]
        assert get("pluck=minutes&direction=desc") == [50, 40, 35]
        assert get("pluck=id%2Cminutes&limit=1&offset=1") == [[2, 40]]
        assert get("result=ids&sort=minutes&direction=desc") == [3, 2, 1]
        assert get("result=count&offset=1&limit=5") == 2
        assert get("result=exists&offset=3") is False
        assert get("result=exists&limit=0") is False
        assert get("result=exists&offset=2") is True
        assert get("pick=minutes&limit=0") is None
        assert get("pick=id&offset=3") is None
        assert get("pluck=id&limit=0") == []
        query = "q=" + label.split()[0] + "&sort=minutes&direction=desc"
        assert get(query + "&result=count") == 2
        assert get(query + "&result=first")["minutes"] == 40
        assert get(query + "&result=last")["minutes"] == 35
        assert get(query + "&result=last&limit=1")["minutes"] == 40
        assert get(query + "&pick=minutes&offset=1") == 35
        assert get("result=last&sort=" + measure)["minutes"] == 50
        assert (
            get("result=last&sort=" + measure + "&direction=desc&limit=2")["minutes"]
            == 40
        )
        request(port, "GET", f"/{parent}/999999/{child}?result=exists", 404)
        for bad in [
            "pluck=",
            "pick=missing",
            "result=unknown",
            "result=ids&result=ids",
            "pick=id%2C",
            "pluck=id,id",
            "pluck=id,,minutes",
            "pick=*",
            "pluck=COUNT(id)",
            "pluck=id%20AS%20key",
            "pick=id&pluck=id",
            "pick=id&p%69ck=id",
            "result=count&pick=id",
            "result=first&group=id",
            "stats=minutes&pluck=id",
            "pluck=minutes&min_count=1",
            "result=count&max_sum[minutes]=2",
            "result=exists&sort=missing",
            "result=count&direction=up",
            "result=ids&offset=1&offset=2",
            "result=last&limit=1001",
            "result=exists&limit=-1",
            "pick=id&q=a&q=b",
        ]:
            request(port, "GET", path + "?" + bad, 400)
        title = 'Page <two> "A" & B'
        created = request(
            port, "POST", path, 201, {kind: title, measure: amount, "minutes": 50}
        )
        assert get("result=last&sort=minutes") == created
        assert get("pick=" + kind + "&direction=desc") == title
    with server(app, **options) as port:
        assert request(port, "GET", path + "?pluck=id&q=Page", 200) == [created["id"]]
        request(port, "DELETE", f"{path}/{created['id']}?lock_version=0", 204)
        assert request(port, "GET", path + "?result=exists&q=Page", 200) is False
    print(
        app.name,
        "scoped projections, typed values, page boundaries, parent isolation and restart passed",
    )


def check_duration_reports(app, options):
    journal = app.name == "journal"
    if journal:
        feed, parent, resource, report, category, metric = (
            "/read",
            "/posts/1",
            "outings",
            "/outing-totals",
            "trail",
            "distance",
        )
        first, second, expected, other = "Lake loop", "Ridge", "5.375", "6.250"
        display, translated = "5.375 km", "5,375 km"
    else:
        feed, parent, resource, report, category, metric = (
            "/board",
            "/projects/1",
            "shifts",
            "/shift-totals",
            "activity",
            "cost",
        )
        first, second, expected, other = "Printing", "Binding", "5375", "6250"
        display, translated = "53.75 USD", "53,75 USD"
    path = parent + "/" + resource
    group = path + f"?group={category}"
    stats = group + f"&stats={metric}"
    minutes = stats + "&min_sum%5Bminutes%5D=60"
    selected = report + "?min=60&max=75"
    with server(app, **options) as port:

        def get(url):
            return request(port, "GET", url, 200)

        assert f"href='{report}'" in page(port, feed)
        assert f"href='{path}/new'" in page(port, feed)
        assert display in page(port, selected) and translated in page(
            port, selected, "tr"
        )
        assert second not in page(port, selected)
        assert "No results." in page(port, report + "?min=76")
        both = get(report)
        assert [r["key"][0] for r in both] == [second, first]
        assert [r["stats"]["sum"] for r in both] == [other, expected]
        (chosen,) = get(selected)
        assert chosen == both[1] and chosen["stats"]["count"] == 2
        assert get(minutes + "&max_sum[minutes]=75&min_count=2") == [chosen]
        assert get(minutes + "&max_sum[minutes]=74.999") == []
        assert get(minutes + f"&max_sum={expected}") == [chosen]
        assert get(minutes + f"&min_sum[{metric}]={other}") == []
        assert get(minutes + "&q=" + second) == []
        assert get(group + "&min_sum[minutes]=60") == [{"key": [first], "count": 2}]
        assert get(stats + "&sort=sum[minutes]&direction=desc") == both[::-1]
        assert (
            get(stats + "&sort=sum[minutes]&direction=desc&limit=1&offset=1")
            == both[:1]
        )
        assert get(stats + "&sort=_sum&direction=desc") == both
        assert get(stats + "&limit=0&min_sum[minutes]=1") == []
        assert get(group + "&sort=sum[minutes]&limit=1") == [
            {"key": [second], "count": 1}
        ]
        assert get(group + "&min_sum[minutes]=1&sort=_sum&direction=desc&limit=1") == [
            {"key": [first], "count": 2}
        ]
        for bad in [
            "min_sum[minutes]=1",
            "max_sum[minutes]=1",
            f"group={category}&min_sum[id]=1",
            f"group={category}&min_sum[{category}]=2",
            f"group={category}&min_sum[minutes]=1&min_sum%5Bminutes%5D=2",
            f"group={category}&min_sum[minutes]=5&max_sum[minutes]=4",
            f"group={category}&max_sum[minutes]=1e2",
            f"group={category}&min_sum[minutes]=",
            f"group={category}&min_sum[minutes=2",
            f"group={category}&min_sum[]=1",
            f"group={category}&min_sum[minutes][cost]=1",
            f"group={category}&sort=sum[missing]",
            f"group={category}&sort=sum[id]",
            f"group={category}&sort=sum[minutes]bad",
            f"group={category}&min_sum[{metric}]=1&min_sum[minutes]=2&sort=_sum",
            f"group={category}&stats={metric}&min_sum=0&max_sum[{metric}]=1",
        ]:
            request(port, "GET", path + "?" + bad, 400)
        for bad in ["min=-1", "max=1.5", "min=81&max=80", "min=1&min=2", "offset=-1"]:
            request(port, "GET", report + "?" + bad, 400)
        data = {
            category: "Test <north>",
            metric: "0.001" if journal else 1,
            "minutes": 75,
        }
        before = get(path)
        bad = {category: " ", "minutes": 0, metric: "-1.125" if journal else -1}
        errors = validation_errors(port, path, bad, language="tr")
        assert errors == {
            (category, "blank"): "Bir değer girin.",
            ("minutes", "positive"): "Sıfırdan büyük bir değer girin.",
            (metric, "nonnegative"): "Sıfır veya pozitif bir değer girin.",
        }, errors
        form = {**bad, metric: "-1.125" if journal else "-0.01"}
        rejected = post_form(port, path, form, 422, language="tr")
        for (field, _), message in errors.items():
            assert f"aria-errormessage='invalid-{field}'" in rejected
            assert f"id='invalid-{field}'>{message}</small>" in rejected
        assert f"value='{form[metric]}'" in rejected
        assert get(path) == before
        assert set(validation_errors(port, path, {**bad, metric: False})) == {
            (category, "blank"),
            ("minutes", "positive"),
            (metric, "type"),
        }
        for invalid in (
            {"minutes": 0},
            {"minutes": -1},
            {metric: "-0.001" if journal else -1},
        ):
            request(port, "POST", path, 422, {**data, **invalid})
        row = request(port, "POST", path, 201, data)
        url = f"{path}/{row['id']}"
        assert validation_errors(
            port, url, {"lock_version": 0, "minutes": -1}, "PATCH"
        ) == {("minutes", "positive"): "Enter a value greater than zero."}
        assert get(url) == row
        assert "Test &lt;north&gt;" in page(port, selected)
        assert len(get(minutes)) == 2
        request(port, "PATCH", url, 200, {"lock_version": 0, "minutes": 25})
        assert get(minutes) == [chosen]
        saved = []
        # Reach an exact integer total above the range of a signed 64-bit column.
        for i in range(2):
            saved.append(
                request(
                    port,
                    "POST",
                    path,
                    201,
                    {**data, category: "Wide", "minutes": 2**63 - 1},
                )
            )
        wide = stats + "&min_sum[minutes]=18446744073709551614"
        (combined,) = get(wide)
        assert combined["key"] == ["Wide"] and combined["stats"]["count"] == 2
        assert get(wide + "1") == []
        for i in range(21):
            saved.append(
                request(
                    port,
                    "POST",
                    path,
                    201,
                    {**data, category: f"Sample {i:02}", "minutes": 110},
                )
            )
        ranked = (
            stats + "&q=Sample&min_sum[minutes]=110&sort=sum[minutes]&direction=desc"
        )
        assert get(ranked + "&limit=1&offset=20")[0]["key"] == ["Sample 20"]
        paging = report + "?min=110&max=110"
        assert "rel='next'" in page(port, paging)
        batch = get(path + "?q=Sample&batch=10")
        assert batch["records"] == saved[2:12]
    with server(app, **options) as port:
        assert get(wide) == [combined]
        assert get(selected) == [chosen]
        last = paging + "&offset=20"
        assert "rel='prev'" in page(port, last) and "rel='next'" not in page(port, last)
        assert get(last) == get(ranked + "&offset=20")
        boundary = saved.pop(11)
        request(port, "DELETE", f"{path}/{boundary['id']}?lock_version=0", 204)
        following = get(batch["next"])
        assert following["records"] == saved[11:21]
        assert get(following["next"]) == {"records": saved[21:], "next": None}
        request(port, "DELETE", url + "?lock_version=1", 204)
        for item in saved:
            request(port, "DELETE", f"{path}/{item['id']}?lock_version=0", 204)
        assert get(report) == both
    print(
        app.name,
        "independent filters, result and ordering fields, exact totals, report and restart passed",
    )


def check_spending(app, options):
    if app.name == "journal":
        feed, path, day, money, unit = (
            "/read",
            "/posts/1/visits",
            "visited_on",
            "cost",
            "TRY",
        )
        extra = {}
    else:
        feed, path, day, money, unit = (
            "/board",
            "/projects/1/expenses",
            "spent_on",
            "amount",
            "USD",
        )
        extra = {"description": "Materials"}
    report = "/spending"
    amounts = report + "?min=1.00&max=1.20"
    with server(app, **options) as port:
        assert "href='/spending'" in page(port, feed)
        assert f"1,234.50 {unit}" in page(port, report)
        assert f"1.234,50 {unit}" in page(port, report, "tr")
        assert "No results." in page(port, amounts)
        for invalid in [
            "min=1&max=0",
            "max=1.234",
            "min=x",
            "min=1&min=2",
            "offset=-1",
            "offset=1&offset=0",
        ]:
            request(port, "GET", report + "?" + invalid, 400)
        fixtures = [(i + 1, 100 + i) for i in range(21)]
        fixtures.extend(
            [(22, -500), (23, 2**63 - 1), (23, 2**63 - 1), (24, 101), (24, -1)]
        )
        created = [
            request(
                port,
                "POST",
                path,
                201,
                {day: f"2025-01-{n:02d}", money: amount, **extra},
            )
            for n, amount in fixtures
        ]
        top = request(port, "GET", report + "?min=184467440737095516.14", 200)
        assert len(top) == 1 and top[0]["stats"]["sum"] == "18446744073709551614"
        assert f"184,467,440,737,095,516.14 {unit}" in page(port, report)
        (refund,) = request(port, "GET", report + "?max=-5", 200)
        assert refund["stats"]["sum"] == "-500"
        first = page(port, amounts)
        assert (
            "rel='next' href='/spending?min=1.00&amp;max=1.20&amp;offset=20'" in first
        )
        assert first.count("<time ") == 20
        assert request(port, "GET", amounts, 200)[-1]["key"] == ["2025-01-02"]
    with server(app, **options) as port:
        last = amounts + "&offset=20"
        html = page(port, last)
        assert "rel='prev' href='/spending?min=1.00&amp;max=1.20&amp;offset=0'" in html
        assert "rel='next'" not in html
        assert html.count("<time ") == 2
        a, b = request(port, "GET", last, 200)
        assert [a["key"], b["key"]] == [["2025-01-01"], ["2025-01-24"]]
        assert b["stats"]["count"] == 2 and b["stats"]["sum"] == "100"
        assert request(port, "GET", report + "?min=1,00&max=1", 200) == [a, b]
        grouped = (
            path
            + f"?group={day}&stats={money}&min_sum=100&max_sum=120&sort=_sum&direction=desc&offset=20"
        )
        assert request(port, "GET", grouped, 200) == [a, b]
        for row in created:
            request(port, "DELETE", f"{path}/{row['id']}?lock_version=0", 204)
        assert request(port, "GET", amounts, 200) == []
    print(app.name, "daily totals, exact filters, ties, refunds and restart passed")


def check_formats(app, options):
    journal = app.name == "journal"
    if journal:
        owner, child, date, money = "/posts/1", "visits", "visited_on", "cost"
        feed, english, turkish, unit = (
            "/read",
            "February 29, 2024",
            "29 Şubat 2024",
            "₺",
        )
        extra = {}
    else:
        owner, child, date, money = "/projects/1", "expenses", "spent_on", "amount"
        feed, english, turkish, unit = "/board", "March 1, 2024", "1 Mart 2024", "$"
        extra = {"description": "Field <lunch>"}
    path = f"{owner}/{child}"
    with server(app, **options) as port:
        first = request(port, "GET", path + "/1", 200)
        assert first[money] == 123450
        assert request(port, "GET", path + f"?group={date}&stats={money}", 200) == [
            {
                "key": [first[date]],
                "stats": {
                    "count": 1,
                    "sum": "123450",
                    "minimum": "123450",
                    "maximum": "123450",
                    "average": "123450",
                    "span": "0",
                },
            }
        ]
        assert first["lock_version"] == 0
        for lang, label, value in (
            ("en", english, unit + "1,234.50"),
            ("tr", turkish, "1.234,50 " + unit),
        ):
            html = page(port, feed, lang)
            assert label in html and value in html and f"href='{path}/1'" in html
            assert value in page(port, path + "/1", lang)
            form = page(port, path + "/1/edit", lang)
            assert "value='1234.50'" in form and f"value='{first[date]}'" in form
            assert "name='lock_version' value='0'" in form
        data = {**extra, date: "2000-02-29", money: -1}
        for bad in (
            {date: "1900-02-29"},
            {date: "2025-04-31"},
            {money: "2.25"},
            {money: 1.25},
        ):
            request(port, "POST", path, 422, {**data, **bad})
            request(port, "PATCH", path + "/1", 422, {**bad, "lock_version": 0})
        request(port, "POST", path, 422, {**data, "lock_version": 0})
        assert request(port, "GET", path + "/1", 200) == first
        assert request(port, "GET", path, 200) == [first]
        created = request(port, "POST", path, 201, data)
        member = f"{path}/{created['id']}"
        assert f"-{unit}0.01" in page(port, member)
        assert created["lock_version"] == 0
        form = {**data, money: "98,70", "_method": "patch", "lock_version": 0}
        for bad, message in [
            ({date: "2024-02-30"}, "Geçerli bir tarih"),
            ({money: "1.234"}, "ondalık basamak"),
            ({money: "92233720368547758.08"}, "ondalık basamak"),
        ]:
            rejected = post_form(port, member, {**form, **bad}, 422, language="tr")
            assert message in rejected and "role='alert'" in rejected
        assert request(port, "GET", member, 200) == created
        post_form(port, member, form, 303, member, language="tr")
        winner = request(port, "GET", member, 200)
        assert winner == {**created, money: 9870, "lock_version": 1}
        before = channel_revisions(port)
        for version in [-1, None, "1", 1.5, True]:
            request(port, "PATCH", member, 422, {money: 1, "lock_version": version})
        request(port, "PATCH", member, 422, {money: 2})
        request(port, "PUT", member, 422, data)
        request(port, "DELETE", member, 422)
        request(port, "DELETE", member + "?lock_version=1&lock_version=1", 422)
        request(port, "DELETE", member + "?lock_version=0", 409)
        request(port, "PUT", member, 409, {**data, "lock_version": 0})
        request(port, "PATCH", member, 409, {money: 20, "lock_version": 0})
        post_form(port, member, [*form.items(), ("lock_version", "1")], 422)
        stale = post_form(port, member, {**form, money: "22.10"}, 409, language="tr")
        assert "Kayıt değişti." in stale and "value='22.10'" in stale
        assert "Güncel kaydı aç" in stale and ">Kaydet</button>" not in stale
        stale = post_form(port, member, {"_method": "delete", "lock_version": 0}, 409)
        assert "Review it before deleting." in stale
        assert request(port, "GET", member, 200) == winner
        assert channel_revisions(port) == before
        assert "98,70 " + unit in page(port, feed, "tr")
        if extra:
            assert "Field &lt;lunch&gt;" in page(
                port, feed
            ) and "Field <lunch>" not in page(port, feed)
        current = request(port, "GET", owner, 200)
        fields = {k: v for k, v in current.items() if k != "id"}
        changes = {child + "_attributes": [data, {**data, date: "2023-02-29"}]}
        request(
            port, "PATCH", owner, 422, {**changes, **{k: "Changed" for k in fields}}
        )
        assert request(port, "GET", owner, 200) == current
        assert len(request(port, "GET", path, 200)) == 2
        changed = {key: "Rolled back" for key in fields}
        for edit in [{money: 400}, {"_destroy": True}]:
            stale_child = {"id": created["id"], "lock_version": 0, **edit}
            request(
                port,
                "PATCH",
                owner,
                409,
                {**changed, child + "_attributes": [data, stale_child]},
            )
            assert request(port, "GET", owner, 200) == current
            assert request(port, "GET", member, 200) == winner
            assert len(request(port, "GET", path, 200)) == 2
            assert channel_revisions(port) == before
        fresh = request(
            port, "PUT", member, 200, {**data, money: 9870, "lock_version": 1}
        )
        assert fresh == {**winner, "lock_version": 2}
        request(
            port,
            "PATCH",
            owner,
            200,
            {
                child + "_attributes": [
                    {"id": created["id"], money: 9870, "lock_version": 2}
                ]
            },
        )
        assert request(port, "GET", member, 200) == {**winner, "lock_version": 3}
        prefix = child + "_attributes[3]"
        nested = {f"{prefix}[{k}]": v for k, v in {**data, money: "0.05"}.items()}
        payload = {**fields, "_method": "patch", **nested}
        post_form(port, owner, {**payload, f"{prefix}[{money}]": "0.005"}, 422)
        post_form(port, owner, payload, 303, owner)
    with server(app, **options) as port:
        rows = request(port, "GET", path, 200)
        assert sorted(row[money] for row in rows) == [5, 9870, 123450]
        assert request(port, "GET", member, 200) == {**winner, "lock_version": 3}
        for row in rows:
            if row["id"] == created["id"]:
                request(port, "DELETE", member + "?lock_version=3", 204)
            elif row["id"] != 1:
                request(
                    port,
                    "PATCH",
                    owner,
                    200,
                    {
                        child + "_attributes": [
                            {"id": row["id"], "lock_version": 0, "_destroy": True}
                        ]
                    },
                )
        assert request(port, "GET", path, 200) == [first]
    print(
        child,
        "dates, exact amounts, form and JSON validation, rollback and restart passed",
    )


def singular_paths(app, options, base):
    routes = subprocess.check_output(
        ["./app-server", "routes"], cwd=app, env={**ENV, **options}, text=True
    ).splitlines()
    actual = [line for line in routes if line.split()[-1].startswith(base)]
    expected = [f"{verb} {base}" for verb in ("GET", "PUT", "PATCH", "POST", "DELETE")]
    expected.extend((f"GET {base}/new", f"GET {base}/edit"))
    assert sorted(actual) == sorted(expected), actual


def masthead(port):
    path = "/masthead"
    row = request(port, "GET", path, 200)
    assert row == {"id": 1, "title": "Field journal"}
    assert "href='/masthead'>Field journal" in page(port, "/read")
    for missing in (
        "/mastheads",
        "/mastheads/1",
        "/masthead/1",
        "/masthead/attachment",
    ):
        request(port, "GET", missing, 404)
    request(port, "POST", path, 409, {"title": "Duplicate"})
    request(port, "PUT", path, 422, {"title": ""})
    request(port, "PATCH", path, 422, {"title": "Rejected", "id": 1})
    assert request(port, "PATCH", path, 200, {"title": "Ink <lake>"}) == {
        **row,
        "title": "Ink <lake>",
    }
    assert "Ink &lt;lake&gt;" in page(port, "/read")
    assert "href='/masthead/edit'" in page(port, path)
    assert "action='/masthead'" in page(port, path + "/edit")
    post_form(
        port, path, {"_method": "patch", "_record_id": "1", "title": "Rain"}, 303, path
    )
    assert request(port, "GET", path, 200)["title"] == "Rain"
    request(port, "DELETE", path, 204)
    for method in ("GET", "PATCH", "PUT", "DELETE"):
        request(
            port,
            method,
            path,
            404,
            {"title": "Missing"} if method in ("PATCH", "PUT") else None,
        )
    assert "href='/masthead/new'" in page(port, "/read")
    post_form(port, path, {"title": "New name"}, 303, path)
    replacement = request(port, "GET", path, 200)
    assert replacement["id"] != row["id"]
    for method in ("patch", "delete"):
        post_form(
            port, path, {"_method": method, "_record_id": "1", "title": "Stale"}, 409
        )
    assert request(port, "GET", path, 200) == replacement
    post_form(
        port, path, {"_method": "delete", "_record_id": replacement["id"]}, 303, "/"
    )
    new = request(port, "POST", path, 201, {"title": "Lake notes"}, location=path)
    assert new["title"] == "Lake notes"


def singular_location(port):
    path = "/posts/2/location"
    other = "/posts/1/location"
    first = request(port, "GET", other, 200)
    assert first["post_id"] == 1 and "href='/posts/1/location'" in page(port, "/read")
    for missing in (
        path,
        path + "/edit",
        path + "/1",
        "/posts/0/location",
        "/posts/999/location/new",
    ):
        request(port, "GET", missing, 404)
    request(port, "POST", "/posts/999/location", 404, {"place": "Unknown"})
    form = page(port, path + "/new")
    assert "name='post_id'" not in form and f"action='{path}'" in form
    post_form(port, path, {"place": "Rejected", "post_id": 1}, 422)
    request(port, "POST", path, 422, {"post_id": 1, "place": "Rejected"})
    post_form(port, path, {"_method": "patch", "place": "Missing"}, 404)
    created = request(port, "POST", path, 201, {"place": "Lagoon"}, location=path)
    assert created["post_id"] == 2
    request(port, "POST", path, 409, {"place": "Duplicate"})
    for verb in ("PUT", "PATCH"):
        request(port, verb, path, 422, {"post_id": 1, "place": "Moved"})
        request(port, verb, path, 422, {"id": 1, "place": "Wrong"})
    assert request(port, "GET", path, 200) == created
    assert request(port, "PUT", path, 200, {"place": "Quarry"}) == {
        **created,
        "place": "Quarry",
    }
    assert request(port, "PATCH", path, 200, {"place": "Grove"}) == {
        **created,
        "place": "Grove",
    }
    assert f"href='{path}/edit'" in page(port, path)
    assert "value='Grove'" in page(port, path + "/edit")
    raw = post_form(port, path, {"_method": "patch", "place": " "}, 422)
    assert "role='alert'" in raw and f"action='{path}'" in raw
    post_form(
        port, path, [("_method", "patch"), ("_method", "delete"), ("place", "No")], 405
    )
    post_form(port, path, {"_method": "delete"}, 303, "/posts/2")
    request(port, "GET", path, 404)
    post_form(port, path, {"place": "Willow"}, 303, path)
    post_form(port, path, {"_method": "delete", "_record_id": created["id"]}, 409)
    assert request(port, "GET", path, 200)["place"] == "Willow"
    request(port, "DELETE", path, 204)
    assert request(port, "GET", other, 200) == first


def singular_brief(port):
    path = "/projects/1/brief"
    api = "/api/v1" + path
    current = request(port, "GET", path, 200)
    assert current["project_id"] == 1 and f"href='{path}'" in page(port, "/board")
    assert request(port, "GET", api, 200) == current
    assert "Delete" not in page(port, api) and "/edit" not in page(port, api)
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        request(port, method, api, 405, {"summary": "Blocked"})
    post_form(port, api, {"_method": "delete"}, 405)
    request(port, "GET", api + "/edit", 404)
    assert request(port, "GET", path, 200) == current


def locations(port):
    first = request(port, "GET", "/locations/1", 200)
    assert first == {"id": 1, "post_id": 1, "place": "Reed pond"}
    edit = page(port, "/posts/1/edit")
    assert "name='location_attributes[id]' value='1'" in edit
    assert "name='location_attributes[place]' value='Reed pond'" in edit
    assert "location_attributes[post_id]" not in edit
    assert "location_attributes[_replace]" not in edit
    request(port, "POST", "/locations", 409, {"post_id": 1, "place": "Duplicate"})
    before = request(port, "GET", "/posts/1", 200)
    revision = request(port, "GET", "/_leaves/revision", 200)
    key = "location_attributes"
    for invalid in (
        None,
        [],
        [{"place": "One"}],
        {"post_id": 1},
        {"place": " "},
        {"id": 0},
        {"_destroy": True},
        {"id": first["id"], "_replace": True, "place": "Rejected"},
        {"unknown": 2},
    ):
        request(port, "PATCH", "/posts/1", 422, {"title": "Rejected", key: invalid})
    request(port, "PATCH", "/posts/2", 404, {key: {"id": 1, "place": "Other"}})
    request(port, "PATCH", "/posts/2", 404, {key: {"id": 1, "_destroy": True}})
    request(
        port,
        "PATCH",
        "/posts/1",
        422,
        {
            "title": "Rejected",
            key: {"place": "Hill"},
            "comments_attributes": [{"author": "N", "body": ""}],
        },
    )
    assert request(port, "GET", "/posts/1", 200) == before
    assert request(port, "GET", "/locations/1", 200) == first
    assert request(port, "GET", "/_leaves/revision", 200) == revision
    request(port, "PATCH", "/posts/1", 200, {key: {"place": "North <pond>"}})
    request(port, "PATCH", "/posts/1", 200, {"body": before["body"]})
    assert request(port, "GET", "/locations/1", 200) == {
        **first,
        "place": "North <pond>",
    }
    assert "North &lt;pond&gt;" in page(port, "/read")
    request(port, "PATCH", "/posts/2", 200, {key: {"place": "Hill"}})
    record = request(port, "GET", "/locations?q=Hill", 200)[0]
    assert record["post_id"] == 2
    request(
        port, "PATCH", "/posts/2", 200, {key: {"id": record["id"], "_destroy": True}}
    )
    request(port, "GET", f"/locations/{record['id']}", 404)
    assert "location_attributes[id]" not in page(port, "/posts/2/edit")


def briefs(port):
    key = "brief_attributes"
    first = request(port, "GET", "/briefs/1", 200)
    assert first["summary"] in page(port, "/board")
    request(
        port,
        "PATCH",
        "/projects/1",
        409,
        {"name": "Rejected", key: {"summary": "No ID"}},
    )
    assert request(port, "GET", "/projects/1", 200)["name"] == "Field guide"
    assert request(port, "GET", "/briefs/1", 200) == first
    request(
        port, "PATCH", "/projects/1", 200, {key: {"id": 1, "summary": "Print <proofs>"}}
    )
    assert "Print &lt;proofs&gt;" in page(port, "/board")
    assert "Print &lt;proofs&gt;" in page(port, "/projects/1/edit")
    return replace_brief(port)


def replace_brief(port):
    parent = "/projects/1"
    path = parent + "/brief"
    key = "brief_attributes"
    before = request(port, "GET", path, 200)
    old = before["id"]
    assert "name='brief_attributes[_replace]'" in page(port, parent + "/edit")
    revision = request(port, "GET", "/_leaves/revision", 200)
    channels = channel_revisions(port)
    change = {"id": old, "_replace": True, "summary": "Second edition"}
    for invalid in (
        {"_replace": True, "summary": "No ID"},
        {**change, "_destroy": True},
        {**change, "_replace": "true"},
        {**change, "project_id": 1},
        {**change, "summary": " "},
        {"id": old, "_replace": True},
    ):
        request(port, "PATCH", parent, 422, {"name": "Rejected", key: invalid})
    request(
        port,
        "PATCH",
        parent,
        422,
        {"name": "Rejected", key: change, "tasks_attributes": [{"done": True}]},
    )
    assert request(port, "GET", parent, 200)["name"] == "Field guide"
    assert request(port, "GET", path, 200) == before
    assert channel_revisions(port) == channels
    assert request(port, "GET", "/_leaves/revision", 200) == revision
    other = request(port, "POST", "/projects", 201, {"name": "Other"})
    other_path = f"/projects/{other['id']}"
    request(port, "PATCH", other_path, 404, {key: change})
    request(port, "DELETE", other_path, 204)
    request(port, "PATCH", parent, 200, {key: change})
    assert channel_revisions(port)["BoardChannel"] > channels["BoardChannel"]
    saved = request(port, "GET", path, 200)
    assert saved["id"] != old and saved["project_id"] == 1
    assert saved["summary"] == change["summary"]
    request(port, "GET", f"/briefs/{old}", 404)
    request(port, "PATCH", parent, 404, {key: change})
    form = {
        "_method": "patch",
        "name": "Field guide",
        f"{key}[id]": str(saved["id"]),
        f"{key}[_replace]": "true",
        f"{key}[summary]": "Revised <brief>",
    }
    rejected = post_form(port, parent, {**form, "name": ""}, 422)
    assert "Revised &lt;brief&gt;" in rejected
    assert "name='brief_attributes[_replace]' value='true' checked" in rejected
    post_form(port, parent, {**form, f"{key}[_destroy]": "true"}, 422)
    assert request(port, "GET", path, 200) == saved
    post_form(port, parent, form, 303, parent)
    updated = request(port, "GET", path, 200)
    assert updated["id"] != saved["id"] and updated["summary"] == "Revised <brief>"
    post_form(port, parent, {**form, "name": "Stale"}, 404)
    assert request(port, "GET", parent, 200)["name"] == "Field guide"
    assert request(port, "GET", "/briefs", 200) == [updated]
    assert "Revised &lt;brief&gt;" in page(port, "/board")
    return updated


def nested_tasks(port):
    existing = request(port, "GET", "/tasks", 200)
    task = {"title": "Plan", "done": False}
    project = request(
        port,
        "POST",
        "/projects",
        201,
        {
            "name": "Next",
            "tasks_attributes": [task, {**task, "title": "Review"}, {"_destroy": True}],
        },
    )
    path = f"/projects/{project['id']}"
    tasks = request(port, "GET", "/tasks", 200)
    first, second = [t for t in tasks if t["project_id"] == project["id"]]
    edit = {"id": first["id"], "done": True}
    remove = {"id": second["id"], "_destroy": True}
    recent = f"href='{path}/tasks/{second['id']}'>Open recent task"
    assert recent in page(port, "/board")
    rev = request(port, "GET", "/_leaves/revision", 200)
    for code, last in (
        (422, edit),
        (422, {"title": "Missing flag"}),
        (404, {"id": existing[0]["id"], "_destroy": True}),
        (404, {"id": 99999999, "done": False}),
    ):
        request(
            port,
            "PATCH",
            path,
            code,
            {"name": "Rejected", "tasks_attributes": [edit, remove, task, last]},
        )
        assert recent in page(port, "/board")
        assert request(port, "GET", path, 200) == project
        assert request(port, "GET", "/tasks", 200) == tasks
        assert request(port, "GET", "/_leaves/revision", 200) == rev
    request(
        port,
        "PATCH",
        path,
        200,
        {
            "name": "Final",
            "tasks_attributes": [edit, remove, {"title": "Print", "done": True}],
        },
    )
    request(port, "GET", f"/tasks/{second['id']}", 404)
    assert request(port, "GET", f"/tasks/{first['id']}", 200) == {**first, **edit}
    printed = request(port, "GET", f"{path}/tasks?q=Print", 200)[0]
    assert f"href='{path}/tasks/{printed['id']}'>Open recent task" in page(
        port, "/board"
    )
    assert "Print" in page(port, "/board")
    return project["id"]


def polymorphic(port, first, other, table, field, page_path):
    parent = f"/{first.lower()}s/1"
    child = f"/{other.lower()}s/1"
    base = f"/{table}"
    path, second = parent + base, child + base
    key = f"{table}_attributes"
    a, b = request(port, "GET", base, 200)
    assert a["subject_type"] == first and b["subject_type"] == other
    assert a["subject_id"] == b["subject_id"] == 1
    assert set(a) == {"id", field, "subject_type", "subject_id"}
    assert request(port, "GET", path, 200) == [a]
    assert request(port, "GET", second, 200) == [b]
    rendered = page(port, page_path)
    assert a[field] in rendered and b[field] not in rendered
    assert f"href='{path}/{a['id']}'" in rendered
    assert f"href='{path}/new'" in rendered
    assert f"href='{parent}{second}'" in rendered
    assert f"href='{second}'" in page(port, child)
    assert f"href='{parent}{second}'" in page(port, parent + child)
    assert request(port, "GET", parent + second, 200) == [b]
    assert f"href='{parent}{child}'" in page(port, f"{parent}{second}/{b['id']}")
    request(port, "GET", f"{parent}{second}/{a['id']}", 404)
    assert f"href='{parent}'" in page(port, f"{path}/{a['id']}")
    assert f"href='{child}'" in page(port, f"{base}/{b['id']}")
    assert f"href='{child}'" in page(port, f"{second}/{b['id']}")
    assert request(port, "GET", path + "?limit=1&offset=1", 200) == []
    form = page(port, base + "/new")
    assert "<select name='subject_type'" in form and f"value='{other}'" in form
    assert f"value='{first}' selected" in page(port, f"{base}/{a['id']}/edit")
    for form_path in (path + "/new", f"{path}/{a['id']}/edit", parent + "/edit"):
        html = page(port, form_path)
        assert "subject_type" not in html and "subject_id" not in html
    request(port, "GET", f"/{other.lower()}s/999999/{table}", 404)
    request(port, "DELETE", child, 409)
    data = {field: "Water <bird>"}
    wrong = f"{second}/{a['id']}"
    for method in ["GET", "PUT", "PATCH", "DELETE"]:
        request(port, method, wrong, 404, data if method in ("PUT", "PATCH") else None)
    for tag, ident, status in [
        (first.lower(), 1, 422),
        ("Other", 1, 422),
        (other, 0, 422),
        (other, 999999, 409),
    ]:
        request(
            port,
            "POST",
            base,
            status,
            {**data, "subject_type": tag, "subject_id": ident},
        )
    for field_name, value in [("subject_type", other), ("subject_id", 1)]:
        invalid = {**data, field_name: value}
        request(port, "PATCH", f"{base}/{a['id']}", 422, invalid)
        request(port, "POST", path, 422, invalid)
        for method in ("PUT", "PATCH"):
            request(port, method, f"{path}/{a['id']}", 422, invalid)
        request(port, "PATCH", parent, 422, {key: [invalid]})
        post_form(port, path, invalid, 422)
    before = request(port, "GET", parent, 200)
    rev = request(port, "GET", "/_leaves/revision", 200)
    request(
        port,
        "PATCH",
        parent,
        404,
        {
            "title" if first == "Post" else "name": "Rollback",
            key: [data, {"id": b["id"], "_destroy": True}],
        },
    )
    assert request(port, "GET", parent, 200) == before
    assert request(port, "GET", base, 200) == [a, b]
    assert request(port, "GET", "/_leaves/revision", 200) == rev
    saved = request(port, "POST", path, 201, data)
    assert request(port, "GET", path + f"?q=water&sort={field}&limit=1", 200) == [saved]
    assert request(port, "GET", second + "?q=water", 200) == []
    rendered = page(port, page_path)
    assert "Water &lt;bird&gt;" in rendered and "Water <bird>" not in rendered
    member = f"{path}/{saved['id']}"
    updated = request(port, "PUT", member, 200, {field: "Change"})
    assert updated == {**saved, field: "Change"}
    post_form(port, member, {field: "Form", "_method": "patch"}, 303, member)
    assert request(port, "GET", member, 200)[field] == "Form"
    assert request(port, "PATCH", member, 200, data) == saved
    move = {"subject_id": 1, "subject_type": other}
    moved = request(port, "PATCH", f"{base}/{saved['id']}", 200, move)
    assert moved == {**saved, **move}
    request(port, "GET", member, 404)
    request(port, "PATCH", child, 422, {key: [{"id": saved["id"], "_destroy": True}]})
    request(port, "DELETE", f"{second}/{saved['id']}", 204)
    request(port, "PATCH", parent, 200, {key: [data]})
    row = request(port, "GET", path, 200)[-1]
    assert row == {**saved, "id": row["id"]}
    request(port, "PATCH", parent, 200, {key: [{"id": row["id"], field: "Changed"}]})
    assert request(port, "GET", path, 200)[-1][field] == "Changed"
    request(port, "PATCH", parent, 200, {key: [{"id": row["id"], "_destroy": True}]})
    assert request(port, "GET", base, 200) == [a, b]


def check_sqlite(app):
    db = sqlite3.connect(app / "development.sqlite3")
    try:
        db.execute("PRAGMA foreign_keys = ON")
        for invalid in [
            "1.23",
            "1.2345678",
            "01.234567",
            "-0.000000",
            "--2.012345",
            "1e3.004321",
            "a.000001",
            "5.000000\x00junk",
            "1234567890123456789.000000",
        ]:
            try:
                db.execute(
                    "INSERT INTO readings(elevation,site,post_id) VALUES (?,'Bad',1)",
                    (invalid,),
                )
            except sqlite3.IntegrityError as error:
                assert "CHECK" in str(error)
            else:
                raise AssertionError(f"Invalid decimal stored: {invalid}")
        for stamp in [
            "2023-02-29T00:00:00Z",
            "2024-03-01T24:00:00Z",
            "2024-03-01T02:15:30",
            "2024-03-01T02:15:30+00:00",
            "0000-01-01T00:00:00Z",
        ]:
            try:
                db.execute(
                    "INSERT INTO observations(observed_at,description,post_id) VALUES (?,'Bad',1)",
                    (stamp,),
                )
            except sqlite3.IntegrityError as error:
                assert "CHECK" in str(error)
            else:
                raise AssertionError(f"Invalid timestamp stored: {stamp}")
        for date, cost in [("2023-02-29", 15), ("2024-01-01", 1.1), ("0000-01-01", 10)]:
            try:
                db.execute(
                    "INSERT INTO visits(visited_on,cost,post_id) VALUES (?,?,1)",
                    (date, cost),
                )
            except sqlite3.IntegrityError as error:
                assert "CHECK" in str(error)
            else:
                raise AssertionError("Invalid visit stored")
        for tag, ident, expected in [
            ("Unknown", 1, "CHECK"),
            ("Comment", 999999, "FOREIGN KEY"),
            ("Post", 999999, "FOREIGN KEY"),
        ]:
            try:
                db.execute(
                    "INSERT INTO labels (name,subject_type,subject_id) VALUES ('Invalid',?,?)",
                    (tag, ident),
                )
            except sqlite3.IntegrityError as exc:
                assert expected in str(exc)
            else:
                raise AssertionError("The database accepted an invalid subject")
        for kind in ("post", "comment"):
            plan = db.execute(
                f"EXPLAIN QUERY PLAN SELECT id FROM labels WHERE via_subject_{kind}_id = 1"
            ).fetchone()
            assert "INDEX leaves_reference_" in plan[-1], plan
        for tag, ident, expected in [
            (None, 1, "CHECK"),
            ("Location", None, "CHECK"),
            ("Unknown", 1, "CHECK"),
            ("Comment", -1, "CHECK"),
            ("Comment", 999999, "FOREIGN KEY"),
            ("Location", 999999, "FOREIGN KEY"),
        ]:
            try:
                db.execute(
                    "INSERT INTO clippings (body, source_type, source_id) VALUES ('Invalid',?,?)",
                    (tag, ident),
                )
            except sqlite3.IntegrityError as exc:
                assert expected in str(exc)
            else:
                raise AssertionError("The database accepted an invalid source")
        for kind in ("comment", "location"):
            plan = db.execute(
                f"EXPLAIN QUERY PLAN SELECT id FROM clippings WHERE via_source_{kind}_id = 1"
            ).fetchone()
            assert "INDEX leaves_link_" in plan[-1], plan
        for tag, parent in [("Post", "posts"), ("Clipping", "clippings")]:
            insert = f"INSERT INTO credits(byline,owner_type,owner_id) SELECT 'Test',?,id FROM {parent} WHERE id=1"
            assert db.execute(insert, (tag,)).rowcount == 1
            try:
                db.execute(insert, (tag,))
            except sqlite3.IntegrityError as exc:
                assert "UNIQUE" in str(exc)
            else:
                raise AssertionError(
                    "The database accepted a second credit for one owner"
                )
    finally:
        db.close()
    with tempfile.TemporaryDirectory() as folder:
        copy = Path(folder) / "missing-index.sqlite3"
        with (
            sqlite3.connect(app / "development.sqlite3") as original,
            sqlite3.connect(copy) as test,
        ):
            original.backup(test)
            name, create = test.execute(
                "SELECT name,sql FROM sqlite_master WHERE type='index' AND tbl_name='credits' AND sql LIKE '%via_owner_post_id%'"
            ).fetchone()
            assert name.startswith("leaves_link_")

            def verify(ok):
                result = subprocess.run(
                    ["./app-server", "db:verify"],
                    cwd=app,
                    env={**ENV, "LEAVES_DATABASE": str(copy)},
                    capture_output=True,
                    check=False,
                    timeout=15,
                )
                assert (result.returncode == 0) == ok, result.stderr

            verify(True)
            for definition in (
                None,
                create.replace("UNIQUE ", ""),
                create + " WHERE byline='Test'",
                create.replace('"via_owner_post_id"', '"via_owner_post_id", byline'),
            ):
                test.execute(f'DROP INDEX "{name}"')
                if definition:
                    test.execute(definition)
                verify(False)
                if definition:
                    test.execute(f'DROP INDEX "{name}"')
                test.execute(create)
                verify(True)
            test.execute(
                "ALTER TABLE taggings RENAME COLUMN context TO missing_context"
            )
            verify(False)
            test.execute(
                "ALTER TABLE taggings RENAME COLUMN missing_context TO context"
            )
            verify(True)
            test.execute("ALTER TABLE leaves_time_zones RENAME TO saved_settings")
            verify(False)
            test.execute(
                "CREATE TABLE leaves_time_zones (authority TEXT, username TEXT PRIMARY KEY, zone_name TEXT)"
            )
            verify(False)
            test.execute("DROP TABLE leaves_time_zones")
            test.execute("ALTER TABLE saved_settings RENAME TO leaves_time_zones")
            verify(True)
            test.execute("ALTER TABLE visits DROP COLUMN lock_version")
            verify(False)


def check_review_hosts(app, options):
    journal = app.name == "journal"
    path = "/review/posts/1/comments" if journal else "/review/projects/1/tasks"
    data = (
        {"body": "Morning light", "author": "Ada"}
        if journal
        else {"title": "Check the map", "done": False}
    )
    with server(app, **options) as port:
        reader = f"localhost:{port}"
        editor = f"desk.localhost:{port}"
        headers = {"X-Leaves-Host": editor, "X-Forwarded-Host": editor}
        request(port, "GET", "/review", 404, **headers)
        request(port, "GET", "/review?offset=-1", 400, Host=reader)
        assert request(port, "GET", "/review?offset=99999", 200, Host=editor) == []
        lists = request(port, "GET", "/review", 200, Host=reader, **headers)
        editable = request(port, "GET", "/review", 200, Host=editor)
        assert any(item["path"] == path for item in lists)
        assert all(item.get("create") is None for item in lists)
        assert all(item["create"] == item["path"] + "/new" for item in editable)
        assert [(x["title"], x["path"]) for x in lists] == [
            (x["title"], x["path"]) for x in editable
        ]
        regular = request(port, "GET", path.removeprefix("/review"), 200)
        assert request(port, "GET", path, 200, Host=reader) == regular
        assert next(x["count"] for x in lists if x["path"] == path) == len(regular)
        group_key = "author" if journal else "done"
        groups = request(port, "GET", path + "?group=" + group_key, 200, Host=reader)
        assert sum(entry["count"] for entry in groups) == len(regular)
        if not journal:
            assert all(entry["key"][0] in ("true", "false") for entry in groups)
        request(port, "GET", path + "?group=" + group_key, 404, **headers)
        request(port, "GET", path, 404, **headers)
        request(port, "POST", path, 404, data, Host=reader, **headers)
        request(port, "GET", path + "/new", 404, Host=reader, **headers)
        item = request(port, "POST", path, 201, data, Host=editor)
        member = path + "/" + str(item["id"])
        updated = request(port, "GET", "/review", 200, Host=editor)
        assert (
            next(x["count"] for x in updated if x["path"] == path) == len(regular) + 1
        )
        request(port, "PATCH", member, 404, data, Host=reader, **headers)
        request(port, "DELETE", member, 404, Host=reader, **headers)
        assert request(port, "GET", member, 200, Host=reader) == item
        for host, writable in [(reader, False), (editor, True)]:
            client = HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                for url, link in ((path, path + "/new"), (member, member + "/edit")):
                    client.request(
                        "GET", url, headers={"Accept": "text/html", "Host": host}
                    )
                    response = client.getresponse()
                    assert response.status == 200
                    html = response.read().decode()
                    assert (f"href='{link}'" in html) == writable
            finally:
                client.close()
    with server(app, **options) as port:
        assert request(port, "GET", member, 200, Host="LOCALHOST.") == item
        request(port, "DELETE", member, 204, Host="desk.localhost")
        assert request(port, "GET", path, 200, Host="localhost") == regular
    print(app.name, "review hosts, forms, spoofed headers and restart passed")


def check_deep_routes(app, options):
    journal = app.name == "journal"
    owner, child, table, field, feed = (
        ("post", "comment", "labels", "name", "/read")
        if journal
        else ("project", "task", "notes", "body", "/board")
    )
    parent = f"/{owner}s"
    with server(app, **options) as port:
        parents = []
        for title in ["First scope", "Next scope"]:
            fields = {"title": title, "body": "A"} if journal else {"name": title}
            parents.append(request(port, "POST", parent, 201, fields)["id"])
        first, next_id = parents
        origin = f"{parent}/{first}"
        destination = f"{parent}/{next_id}"
        values = (
            {"author": "Ada", "body": "View"}
            if journal
            else {"title": "New sign", "done": False}
        )
        row = request(port, "POST", f"{origin}/{child}s", 201, values)
        middle = f"/{child}s/{row['id']}"
        base = f"{origin}{middle}/{table}"
        other = f"{destination}{middle}/{table}"
        data = {field: "Inside <scope>"}
        assert f"href='{base}'" in page(port, feed)
        assert f"action='{base}'" in page(port, base + "/new")
        assert "subject_id" not in page(port, base + "/new")
        assert "subject_type" not in page(port, base + "/new")
        for invalid in (
            other,
            base.replace(origin, parent + "/0"),
            base.replace(origin, parent + "/bad"),
            base.replace(middle, f"/{child}s/99999999"),
        ):
            request(port, "GET", invalid, 404)
            request(port, "GET", invalid + "/new", 404, Accept="text/html")
            request(port, "POST", invalid, 404, data)
        for key, value in (("subject_id", row["id"]), ("subject_type", child.title())):
            request(port, "POST", base, 422, {**data, key: value})
            post_form(port, base, {**data, key: value}, 422)
        saved = request(port, "POST", base, 201, data)
        assert (
            saved["subject_type"] == child.title() and saved["subject_id"] == row["id"]
        )
        member = f"{base}/{saved['id']}"
        assert request(port, "GET", base + "?q=inside&limit=1", 200) == [saved]
        assert "Inside &lt;scope&gt;" in page(port, base)
        assert f"href='{origin}{middle}'" in page(port, member)
        assert f"action='{member}'" in page(port, member + "/edit")
        request(port, "PUT", member, 200, {field: "Replace"})
        request(port, "PATCH", member, 422, {"subject_id": row["id"]})
        changed = request(port, "PATCH", member, 200, {field: "Keep"})
        stale = {field: "Stale", "_method": "patch"}
        request(port, "PATCH", middle, 200, {owner + "_id": next_id})
        moved = member.replace(origin, destination)
        for method in ("GET", "PATCH", "PUT", "DELETE"):
            request(
                port, method, member, 404, data if method in ("PUT", "PATCH") else None
            )
        post_form(port, member, stale, 404)
        post_form(port, member, {"_method": "delete"}, 404)
        assert request(port, "GET", moved, 200) == changed
        assert f"href='{other}'" in page(port, feed)
    with server(app, **options) as port:
        request(port, "GET", base, 404)
        assert request(port, "GET", other, 200) == [changed]
        post_form(port, moved, {field: "Updated", "_method": "patch"}, 303, moved)
        assert request(port, "GET", moved, 200)[field] == "Updated"
        post_form(port, moved, {"_method": "delete"}, 303, other)
        assert request(port, "GET", other, 200) == []
        for path in (middle, origin, destination):
            request(port, "DELETE", path, 204)
    print(f"{table} full parent paths, forms, reassignment and restart passed")


def check_join(app, options):
    journal = app.name == "journal"
    if journal:
        owner, target, join = "post", "topic", "taggings"
        primary, extra, listing = "title", {"body": "Rain"}, "/read"
        channel, seed = "JournalChannel", "Waterways"
    else:
        owner, target, join = "project", "member", "memberships"
        primary, extra, listing = "name", {}, "/board"
        channel, seed = "BoardChannel", "Ece Yilmaz"
    owners, targets = f"/{owner}s", f"/{target}s"
    key, field, reverse = target + "_ids", target + "_id", owner + "_ids"
    with server(app, **options) as port:

        def get(path):
            return request(port, "GET", path, 200)

        assert seed in page(port, listing)
        shared = request(port, "POST", targets, 201, {"name": "Shared <test>"})["id"]
        item = {**extra, primary: "Linked <owner>"}
        first = request(port, "POST", owners, 201, {**item, key: [1, shared]})
        path = f"{owners}/{first['id']}"
        related = path + "/" + join
        target_path = f"{targets}/{shared}"
        values = get(related)
        assert [v[field] for v in values] == [1, shared]
        assert "Shared &lt;test&gt;" in page(port, listing)
        assert "Linked &lt;owner&gt;" in page(port, target_path)
        child, summary, fields, heading = (
            ("comments", "body", {"author": "Sam"}, "Bu yazılardaki yorumlar")
            if journal
            else ("tasks", "title", {"done": False}, "Bu projelerdeki görevler")
        )
        assert "id='related'" not in page(port, target_path)
        children = []
        for index in range(11):
            row = request(
                port,
                "POST",
                f"{path}/{child}",
                201,
                {**fields, summary: f"Entry <{index}>"},
            )
            children.append(f"/{child}/{row['id']}")
        preview = f"href='{children[-1]}'>"
        last_label = "Latest comment" if journal else "Latest task"
        assert page(port, targets).count(preview + last_label) == 2
        assert preview + last_label in page(port, targets + "?q=Shared")
        assert f"href='{children[0]}'>" not in page(port, targets)
        markup = page(port, target_path, "tr")
        assert f"{heading} (11)" in markup
        assert f"href='{children[-1]}'>Entry &lt;10&gt;" in markup
        assert "Entry &lt;0&gt;" not in markup and "Entry <10>" not in markup
        assert f"href='{target_path}?offset=10#related'" in markup
        assert "rel='prev'" not in markup and markup.count("Entry &lt;") == 10
        last = page(port, target_path + "?offset=10")
        assert f"href='{children[0]}'>Entry &lt;0&gt;" in last
        assert (
            f"href='{target_path}?offset=0#related'" in last
            and "rel='next'" not in last
        )
        assert "Entry &lt;" not in page(port, f"{targets}/2")
        request(port, "GET", target_path + "?offset=-1", 400, Accept="text/html")
        assert "Entry &lt;" not in page(port, target_path + "?offset=11")
        assert page(port, path + "/edit").count(f"name='{key}[]'") == 3

        def selection_stamp():
            match = re.search(
                rf"name='{key}\[original\]' value='([^']+)'", page(port, path + "/edit")
            )
            assert match
            return match[1]

        attribute, default, label = (
            ("context", "Related", "Bağlam")
            if journal
            else ("role", "Contributor", "Görev")
        )
        assert all(v[attribute] == default for v in values)
        assert f"value='{default}'" in page(port, related + "/new")
        link = related + f"/{values[1]['id']}"
        inverse = target_path + f"/{join}/{values[1]['id']}"
        assert label in page(port, inverse + "/edit", "tr")
        assert get(link) == get(inverse)
        stamp = selection_stamp()
        request(port, "PATCH", link, 422, {attribute: "  "})
        request(port, "PATCH", link, 422, {attribute: None})
        assert get(related) == values
        revision = channel_revisions(port)[channel]
        changed = {**values[1], attribute: "Lead <A>"}
        assert request(port, "PATCH", link, 200, {attribute: "Lead <A>"}) == changed
        assert (
            channel_revisions(port)[channel] > revision and selection_stamp() != stamp
        )
        for url, href in [(listing, link), (target_path, inverse)]:
            markup = page(port, url)
            assert (
                f"href='{href}'>Lead &lt;A&gt;" in markup and "Lead <A>" not in markup
            )
        post_form(
            port,
            path,
            {
                **item,
                "_method": "patch",
                primary: "Stale",
                key + "[original]": stamp,
                key + "[]": 1,
            },
            422,
        )
        assert get(path) == first and get(inverse) == changed
        post_form(
            port,
            inverse,
            {"_method": "patch", owner + "_id": first["id"], attribute: "Editor"},
            303,
            inverse,
        )
        values[1] = {**values[1], attribute: "Editor"}
        assert get(link) == values[1] and get(related) == values
        original = selection_stamp()
        before = channel_revisions(port)
        for invalid in [
            None,
            1,
            {},
            [1, 1],
            [0],
            [True],
            ["1"],
            [{}],
            [-1],
            [1.2],
            list(range(1, 102)),
        ]:
            request(port, "PATCH", path, 422, {primary: "Invalid", key: invalid})
        request(port, "PATCH", path, 422, {"other_ids": []})
        request(port, "PATCH", path, 409, {primary: "Invalid", key: [2, 999999]})
        request(port, "POST", related, 409, {field: shared})
        request(port, "DELETE", target_path, 409)
        request(port, "DELETE", path, 409)
        assert get(path) == first and get(related) == values
        assert channel_revisions(port) == before
        request(port, "PATCH", path, 200, {primary: item[primary]})
        assert get(related) == values
        request(port, "PATCH", path, 200, {key: [shared, 2]})
        assert "Entry &lt;10&gt;" in page(port, f"{targets}/2")
        kept, added = get(related)
        assert kept == values[1] and added[field] == 2
        form = {**item, "_method": "patch", key + "[original]": original, key + "[]": 1}
        post_form(port, path, {**form, primary: "Stale"}, 422)
        assert get(path) == first and get(related) == [kept, added]
        assert kept[attribute] == "Editor" and added[attribute] == default
        form[key + "[original]"] = selection_stamp()
        retry = post_form(port, path, {**form, primary: ""}, 422)
        assert f"name='{key}[]' value='1' checked" in retry
        post_form(port, path, [*form.items(), (key + "[]", shared)], 303, path)
        assert {v[field] for v in get(related)} == {shared, 1}
        old = channel_revisions(port)[channel]
        request(port, "PATCH", target_path, 200, {reverse: [1, first["id"]]})
        assert channel_revisions(port)[channel] > old
        assert get(inverse) == kept
        assert page(port, listing).count("Shared &lt;test&gt;") == 2
        request(port, "PATCH", path, 200, {key: []})
        assert "Entry &lt;" not in page(port, target_path)
        assert preview + last_label not in page(port, targets)
        assert get(children[-1])[summary] == "Entry <10>"
        for url in children:
            request(port, "DELETE", url, 204)
        assert get(related) == [] and get(target_path)["name"] == "Shared <test>"
        assert page(port, listing).count("Shared &lt;test&gt;") == 1
        request(
            port,
            "POST",
            "/imports" + owners,
            422,
            [{**item, key: list(range(1, 101))}, {**item, key: [shared]}],
        )
        result = request(
            port,
            "POST",
            "/imports" + owners,
            200,
            [
                {**item, primary: "Unlinked", key: [1, 999999]},
                {**item, primary: "Duplicate", key: [shared, shared]},
                {**item, primary: "New link", key: [shared]},
            ],
        )
        assert [r["status"] for r in result] == [409, 422, 201], result
        imported = f"{owners}/{result[2]['id']}"
        assert not get(owners + "?q=Unlinked")
        imported_link = get(imported + "/" + join)[0]
        assert imported_link[attribute] == default
        request(
            port,
            "PATCH",
            imported + f"/{join}/{imported_link['id']}",
            200,
            {attribute: "Lead"},
        )
    with server(app, **options) as port:
        assert get(imported + "/" + join)[0] == {**imported_link, attribute: "Lead"}
        assert imported_link[field] == shared
        assert len(get(target_path + "/" + join)) == 2
        assert "Entry &lt;" not in page(port, target_path)
        request(port, "PATCH", target_path, 200, {reverse: []})
        assert get(imported + "/" + join) == [] and get(owners + "/1")["id"] == 1
        for url in [target_path, imported, path]:
            request(port, "DELETE", url, 204)
    print(
        f"{join} shared links, inverse forms, stale updates, imports and restart passed"
    )


def check_import(app, options, parent, child, primary, values, detail, page_path):
    url = f"/imports/{parent}"
    routes = subprocess.check_output(
        ["./app-server", "routes"], cwd=app, env={**ENV, **options}, text=True
    ).splitlines()
    assert routes.count(f"POST {url}") == 1
    key = f"{child}_attributes"
    single, column, route = (
        ("location_attributes", "place", "/locations")
        if parent == "posts"
        else ("brief_attributes", "summary", "/briefs")
    )
    poly, text = ("labels", "name") if parent == "posts" else ("notes", "body")
    owned, field, optional = (
        ("credit", "byline", "clippings_attributes")
        if parent == "posts"
        else ("contact", "person", "ideas_attributes")
    )
    owned_key = owned + "_attributes"
    poly_key = f"{poly}_attributes"
    extra = {text: "Imported text"}
    first = {
        poly_key: [extra],
        **values,
        primary: "Imported A",
        key: [detail],
        single: {column: "Imported detail"},
        owned_key: {field: "Imported person"},
    }
    second = {**values, primary: "Imported B", key: [detail]}
    failed = {
        **values,
        primary: "Incomplete",
        poly_key: [{text: "Not saved"}],
        single: {column: "Rolled back"},
        owned_key: {field: "No person"},
        key: [detail, {}],
    }
    with server(app, **options) as port:
        start = request(port, "GET", f"/{parent}", 200)
        children = request(port, "GET", f"/{child}", 200)
        singles = request(port, "GET", route, 200)
        revision = request(port, "GET", "/_leaves/revision", 200)
        request(port, "GET", url, 405)
        request(port, "POST", url, 415, [first], "text/plain")
        for bad in [[], {}, [first] * 101, [first, {**second, key: [detail] * 100}]]:
            request(port, "POST", url, 422, bad)
        request(port, "POST", url, 422, [{**first, poly_key: [extra] * 99}])
        request(port, "POST", url, 422, [{**first, optional: [{}] * 97}])
        invalid = [
            None,
            {},
            {**first, "unknown": True},
            {**first, poly_key: [{**extra, "subject_id": 1}]},
            {**first, poly_key: [{**extra, "subject_type": "Post"}]},
            {**first, key: [{"id": 1}]},
            {**first, single: {"id": 1}},
            {**first, single: {"_destroy": True}},
            {**first, single: {"_replace": True, column: "Invalid replacement"}},
            {**first, single: []},
            {**first, single: {column: ""}},
            {**first, owned_key: []},
            {**first, owned_key: {field: "Injected", "owner_type": "Post"}},
            {**first, owned_key: {field: "Injected", "owner_id": 1}},
            {**first, key: [{"_destroy": True}]},
            failed,
        ]
        rejected = request(port, "POST", url, 200, invalid)
        assert len(rejected) == len(invalid)
        assert all(row["status"] == 422 and row.get("id") is None for row in rejected)
        assert request(port, "GET", f"/{parent}", 200) == start
        assert request(port, "GET", f"/{child}", 200) == children
        assert request(port, "GET", "/_leaves/revision", 200) == revision
        results = request(port, "POST", url, 200, [first, first, second, failed])
        assert [row["status"] for row in results] == [201, 409, 201, 422], results
        assert results[1].get("id") is None and results[3].get("id") is None
        ids = [results[i]["id"] for i in [0, 2]]
        assert ids[0] > 0 and ids[1] > ids[0]
        assert request(port, "GET", "/_leaves/revision", 200) > revision
    with server(app, **options) as port:
        after = request(port, "GET", f"/{parent}", 200)
        assert after == start + [
            {**values, primary: "Imported " + label, "id": i}
            for label, i in zip("AB", ids)
        ]
        records = request(port, "GET", route, 200)
        assert len(records) == len(singles) + 1
        assert (
            records[-1][column] == "Imported detail"
            and records[-1][parent[:-1] + "_id"] == ids[0]
        )
        (attached,) = request(port, "GET", f"/{parent}/{ids[0]}/{poly}", 200)
        assert attached[text] == "Imported text" and attached["subject_id"] == ids[0]
        assigned = request(port, "GET", f"/{parent}/{ids[0]}/{owned}", 200)
        assert assigned[field] == "Imported person" and assigned["owner_id"] == ids[0]
        assert request(port, "GET", f"/{owned}s?q=No%20person", 200) == []
        assert request(port, "GET", f"/{poly}?q=Not%20saved", 200) == []
        saved_children = request(port, "GET", f"/{child}", 200)
        assert len(saved_children) == len(children) + 2
        for i in ids:
            (item,) = request(port, "GET", f"/{parent}/{i}/{child}", 200)
            assert all(item[k] == v for k, v in detail.items())
        assert f"href='/{parent}/{ids[1]}/{child}/{item['id']}'>Open recent" in page(
            port, page_path
        )
    print(f"{parent} import saved valid rows and rolled back failed groups")


def verify_assets(port, app, route):
    output = app / "public/assets"
    manifest = json.loads((output / ".manifest.json").read_text())
    markup = page(port, route)
    assert "data-leaves-build" not in markup
    for name in ("application.css", "favicon.svg", "leaves.js"):
        assert "/assets/" + manifest[name] in markup
    for name, file in manifest.items():
        data = page(port, "/assets/" + file)
        assert data == (output / file).read_text()
        if name == "application.css":
            imports = [
                "/assets/" + manifest[f]
                for f in (
                    "base.css",
                    app.name + ".css",
                    "spending.css",
                    "assignment.css",
                )
            ]
            assert (
                data.index(imports[0])
                < data.index(imports[1])
                < data.index(imports[2])
                < data.index(imports[3])
            )


def check_journal_metrics(app, options):
    """The journal has a mail queue but does not register jobs."""
    with tempfile.TemporaryDirectory() as tmp:
        gate = Path(tmp) / "gateway.key"
        key = secrets.token_hex(32)
        gate.write_text(key)
        gate.chmod(0o600)
        env = {**options, "LEAVES_ENV": "production", "LEAVES_GATE_FILE": str(gate)}
        if "PGDATABASE" not in options:
            env["LEAVES_DATABASE"] = str(app / "development.sqlite3")
        headers = {"Authorization": f"Gateway {key}", "X-Leaves-Role": "reader"}
        with server(app, **env) as port:
            for path in (
                "/_leaves/mailers",
                "/_leaves/mailers/comments_receipt/saved?view=eml",
            ):
                request(port, "GET", path, 404, **headers)
            path = "/_leaves/metrics"
            request(port, "GET", path, 401)
            request(port, "GET", path, 404, **headers)
            headers["X-Leaves-Poll"] = "metrics"
            assert request(port, "GET", path, 200, **headers) == {
                "ready": 0,
                "delayed": 0,
                "failed": 0,
                "schedules": 0,
                "mail_pending": 0,
                "mail_claimed": 0,
                "mail_held": 0,
                "mail_failed": 0,
                "mail_callback": 0,
                "mail_suppressed": 0,
            }


def check_optional_reference(app, options):
    if app.name == "journal":
        section, parent, child, key, text = (
            "/read",
            "posts",
            "clippings",
            "post_id",
            "body",
        )
        values = {"title": "Notebook <river>", "body": "Trip"}
        channel = "JournalChannel"
    else:
        section, parent, child, key, text = (
            "/board",
            "projects",
            "ideas",
            "project_id",
            "title",
        )
        values = {"name": "Notebook <river>"}
        channel = "BoardChannel"
    path = f"/{child}"
    group = child + "_attributes"
    item = {text: "Water <map>"}
    label = "Water &lt;map&gt;"
    with server(app, **options) as port:
        owner = request(port, "POST", f"/{parent}", 201, values)
        owner_url = f"/{parent}/{owner['id']}"
        scoped = owner_url + path
        unassigned = request(port, "POST", path, 201, item)
        record = f"{path}/{unassigned['id']}"
        member = owner_url + record
        assert unassigned[key] is None
        assert request(
            port, "GET", path + f"?group={key}&q=Water%20%3Cmap%3E", 200
        ) == [{"key": [None], "count": 1}]
        assert request(port, "GET", scoped, 200) == []
        request(port, "GET", member, 404)
        request(port, "PATCH", member, 404, item)
        request(port, "DELETE", member, 404)
        assert f"name='{key}'" not in page(port, scoped + "/new")
        assert "Notebook &lt;river&gt;" in page(port, record + "/edit")
        assert f"<select name='{key}'>" in page(port, record + "/edit")
        assert f"href='{owner_url}'" not in page(port, record)
        assert label in page(port, section).split("Unassigned ")[-1]
        revision = channel_revisions(port)
        for value in (0, -3):
            request(port, "PATCH", record, 422, {key: value})
        request(port, "PATCH", record, 409, {key: 99999999})
        request(port, "POST", scoped, 422, {**item, key: None})
        request(
            port,
            "PATCH",
            owner_url,
            404,
            {**values, group: [{"id": unassigned["id"], **item}]},
        )
        rejected = post_form(
            port, record, {"_method": "patch", **item, key: "bad"}, 422
        )
        assert f"aria-errormessage='invalid-{key}'" in rejected
        assert request(port, "GET", record, 200) == unassigned
        assert channel_revisions(port) == revision
        linked = request(port, "PATCH", record, 200, {key: owner["id"]})
        assert linked[key] == owner["id"]
        assert channel_revisions(port)[channel] == revision[channel] + 1
        assert request(port, "PATCH", record, 200, item) == linked
        assert request(port, "GET", scoped, 200) == [linked]
        assert request(port, "GET", member, 200) == linked
        assert f"href='{owner_url}'>Notebook &lt;river&gt;" in page(port, record)
        assert f"value='{owner['id']}' selected" in page(port, record + "/edit")
        request(port, "PATCH", member, 422, {key: None})
        request(
            port, "PATCH", owner_url, 422, {group: [{"id": linked["id"], key: None}]}
        )
        assert request(port, "GET", member, 200) == linked
        before, after = page(port, section).split("Unassigned " + child)
        assert label in before and label not in after
        assert request(port, "PATCH", record, 200, {key: None}) == unassigned
        request(port, "GET", member, 404)
        post_form(
            port, record, {"_method": "patch", **item, key: owner["id"]}, 303, record
        )
        assert request(port, "GET", member, 200) == linked
        post_form(port, record, {"_method": "patch", **item, key: ""}, 303, record)
        assert request(port, "GET", record, 200) == unassigned
        assert request(port, "PUT", record, 200, {**item, key: owner["id"]}) == linked
        assert request(port, "PUT", record, 200, item) == unassigned
        request(port, "PATCH", record, 200, {key: owner["id"]})
        second = request(port, "POST", scoped, 201, {text: "Survey"})
        request(port, "PATCH", owner_url, 200, {group: [{text: "Photo"}]})
        rows = request(port, "GET", scoped, 200)
        assert len(rows) == 3 and all(r[key] == owner["id"] for r in rows)
        assert second in rows
        revision = channel_revisions(port)[channel]
        request(port, "DELETE", owner_url, 204)
        assert channel_revisions(port)[channel] > revision
    with server(app, **options) as port:
        request(port, "GET", scoped, 404)
        assert label in page(port, section).split("Unassigned " + child)[1]
        for row in rows:
            url = f"{path}/{row['id']}"
            assert request(port, "GET", url, 200) == {**row, key: None}
            request(port, "DELETE", url, 204)
    print(f"{child} assignment, ownership, clearing, nullification and restart passed")


def check_singular_owner(app, options):
    journal = app.name == "journal"
    if journal:
        first, second, model, field = "Post", "Clipping", "credit", "byline"
        listing, channel = "/read", "JournalChannel"
        primary, secondary = {"title": "Lookup", "body": "Trip"}, {"body": "Clip"}
    else:
        first, second, model, field = "Project", "Idea", "contact", "person"
        listing, channel = "/board", "BoardChannel"
        primary, secondary = {"name": "Lookup"}, {"title": "Sketch"}
    table = f"/{model}s"
    one, two = (f"/{t.lower()}s" for t in (first, second))
    for target in (first, second):
        singular_paths(app, options, f"/{target.lower()}s/:{target.lower()}_id/{model}")
    attr = model + "_attributes"
    with server(app, **options) as port:
        # Equal primary keys in two tables must resolve to different children.
        for target, base, text in [(first, one, "Mira Tan"), (second, two, "Cem Kaya")]:
            path = base + "/1"
            url = f"{path}/{model}"
            entry = request(port, "GET", url, 200)
            assert entry["owner_id"] == 1 and entry["owner_type"] == target
            assert entry[field] == text
            assert f"href='{path}'" in page(port, url)
            assert f"href='{url}'" in page(port, listing if target == first else path)
            form = page(port, path + "/edit")
            assert f"name='{attr}[id]' value='{entry['id']}'" in form
            assert f"name='{attr}[{field}]'" in form and text in form
            assert f"{attr}[owner_type]" not in form and f"{attr}[owner_id]" not in form
            assert "name='owner_" not in page(port, url + "/edit")
            request(port, "GET", url + "/1", 404)
            request(port, "POST", url, 409, {field: "Duplicate"})
            assert request(port, "GET", url, 200) == entry

        a = request(port, "POST", one, 201, {**primary, attr: {field: "Lake <north>"}})
        b = request(port, "POST", two, 201, secondary)
        left, right = f"{one}/{a['id']}", f"{two}/{b['id']}"
        lpath, rpath = f"{left}/{model}", f"{right}/{model}"
        original = request(port, "GET", lpath, 200)
        assert "Lake &lt;north&gt;" in page(port, listing)
        request(port, "GET", rpath, 404)
        assert f"href='{rpath}/new'" in page(port, right)
        data = {field: "South"}
        changed = request(port, "POST", rpath, 201, data, location=rpath)
        assert changed["owner_type"] == second and changed["owner_id"] == b["id"]
        direct = f"{table}/{changed['id']}"
        assert request(port, "GET", direct, 200) == changed
        revision = channel_revisions(port)
        for key in ("owner_id", "owner_type"):
            request(port, "PATCH", rpath, 422, {key: changed[key]})
            request(port, "PATCH", right, 422, {attr: {**data, key: changed[key]}})
            post_form(port, rpath, {"_method": "patch", **data, key: changed[key]}, 422)
        request(port, "PATCH", right, 422, {attr: [data]})
        for action in [data, {"_destroy": True}, {**data, "_replace": True}]:
            request(port, "PATCH", right, 404, {attr: {"id": original["id"], **action}})
        request(port, "PATCH", right, 409, {attr: {field: "No replacement flag"}})
        request(port, "PATCH", direct, 409, {"owner_id": a["id"], "owner_type": first})
        assert request(port, "GET", lpath, 200) == original
        assert request(port, "GET", rpath, 200) == changed
        assert channel_revisions(port) == revision
        request(port, "PATCH", left, 200, {attr: {field: "New"}})
        assert request(port, "GET", lpath, 200) == {**original, field: "New"}
        assert channel_revisions(port)[channel] > revision[channel]
        assert request(port, "PUT", rpath, 200, {field: "West"})["id"] == changed["id"]
        replacement = {"id": changed["id"], "_replace": True, field: "East"}
        request(port, "PATCH", right, 200, {attr: replacement})
        after = request(port, "GET", rpath, 200)
        assert after["id"] != changed["id"] and after[field] == "East"
        request(port, "GET", direct, 404)
        post_form(
            port, rpath, {"_method": "patch", "_record_id": changed["id"], **data}, 409
        )
        request(port, "PATCH", right, 404, {attr: replacement})
        assert request(port, "GET", rpath, 200) == after
        post_form(
            port,
            rpath,
            {"_method": "patch", "_record_id": after["id"], **data},
            303,
            rpath,
        )
        assert request(port, "GET", rpath, 200) == {**after, **data}
        request(
            port, "PATCH", left, 200, {attr: {"id": original["id"], "_destroy": True}}
        )
        request(port, "GET", lpath, 404)
        request(port, "DELETE", left, 204)
        if journal:
            loose = [request(port, "POST", table, 201, data) for _ in range(2)]
            request(port, "DELETE", right, 204)
            for row in [after, *loose]:
                url = f"{table}/{row['id']}"
                assert request(port, "GET", url, 200) == {
                    "id": row["id"],
                    **data,
                    "owner_type": None,
                    "owner_id": None,
                }
                request(port, "DELETE", url, 204)
        else:
            request(port, "POST", table, 422, data)
            request(port, "DELETE", right, 409)
            request(port, "DELETE", rpath, 204)
            request(port, "DELETE", right, 204)
    print(
        f"Singular {model} ownership, forms, uniqueness, replacement and deletion passed"
    )


def check_sources(app, options):
    if app.name == "journal":
        parent, child, text, owner = "posts", "clippings", "body", "post_id"
        first, second = "Comment", "Location"
        values = {"title": "Lake", "body": "Walk"}
        detail, summary = {"author": "Ada"}, {"place": "Inlet <north>"}
        channel = "JournalChannel"
    else:
        parent, child, text, owner = "projects", "ideas", "title", "project_id"
        first, second = "Task", "Brief"
        values = {"name": "Lake"}
        detail, summary = {"done": True}, {"summary": "Inlet <north>"}
        channel = "BoardChannel"
    base = f"/{child}"
    group = child + "_attributes"
    item = {text: "Saved"}
    empty = {"source_type": None, "source_id": None}
    with server(app, **options) as port:
        root = request(port, "POST", f"/{parent}", 201, values)
        owner_id = root["id"]
        a, b = f"/{first.lower()}s", f"/{second.lower()}s"
        left = request(
            port, "POST", a, 201, {**detail, text: "Shore <east>", owner: owner_id}
        )
        right = request(port, "POST", b, 201, {**summary, owner: owner_id})
        origin = f"{a}/{left['id']}"
        other = f"{b}/{right['id']}"
        pair = {"source_type": first, "source_id": left["id"]}
        alternate = {"source_type": second, "source_id": right["id"]}
        for source, label in [
            (origin, "Shore &lt;east&gt;"),
            (other, "Inlet &lt;north&gt;"),
        ]:
            new = source + base + "/new"
            assert f"href='{new}'" in page(port, source)
            html = page(port, new)
            assert label in html and f"value='{owner_id}' selected" in html
            assert "name='source" not in html
            post_form(port, source + base, {**item, "source": ""}, 422)
        saved = request(port, "POST", base, 201, {**item, owner: owner_id})
        url = f"{base}/{saved['id']}"
        assert saved == {"id": saved["id"], **item, owner: owner_id, **empty}
        revision = channel_revisions(port)
        for bad in [
            {"source_type": first},
            {"source_id": left["id"]},
            {**pair, "source_type": "Other"},
            {**pair, "source_id": 0},
            {**pair, "source_id": None},
            {**pair, "source_type": None},
        ]:
            request(port, "POST", base, 422, {**item, **bad})
            request(port, "PATCH", url, 422, bad)
        request(port, "PATCH", url, 409, {**pair, "source_id": 99999999})
        request(port, "PATCH", origin, 422, {group: [{**item, **pair}]})
        request(port, "PATCH", origin, 404, {group: [{**item, "id": saved["id"]}]})
        post_form(port, url, {"_method": "patch", **item, "source": "bad"}, 422)
        rejected = post_form(
            port, url, {"_method": "patch", **item, "source": "Other:1"}, 422
        )
        assert "aria-errormessage='invalid-source'" in rejected
        assert request(port, "GET", url, 200) == saved
        assert channel_revisions(port) == revision
        linked = request(port, "PATCH", url, 200, pair)
        assert linked == {**saved, **pair}
        assert request(port, "PATCH", url, 200, item) == linked
        assert request(port, "GET", origin + base, 200) == [linked]
        assert request(port, "GET", other + base, 200) == []
        request(port, "GET", other + url, 404)
        request(port, "PATCH", origin + url, 422, empty)
        for key in pair:
            request(port, "PATCH", url, 422, {key: None})
        assert f"href='{origin}'>{first} · Shore &lt;east&gt;" in page(port, url)
        assert f"value='{first}:{left['id']}' selected" in page(port, url + "/edit")
        assert request(port, "PATCH", url, 200, empty) == saved
        form = {"_method": "patch", **item, owner: owner_id}
        post_form(port, url, {**form, "source": f"{second}:{right['id']}"}, 303, url)
        assert request(port, "GET", other + url, 200) == {**saved, **alternate}
        post_form(port, url, {**form, "source": ""}, 303, url)
        assert request(port, "GET", url, 200) == saved
        request(port, "PUT", url, 200, {**item, **alternate})
        assert request(port, "PUT", url, 200, {**item, owner: owner_id}) == saved
        request(port, "PATCH", url, 200, pair)
        request(port, "PATCH", other, 200, {group: [{text: "Nested"}]})
        (nested,) = request(port, "GET", other + base, 200)
        assert nested == {"id": nested["id"], text: "Nested", owner: None, **alternate}
        revision = channel_revisions(port)[channel]
        request(port, "DELETE", origin, 204)
        assert channel_revisions(port)[channel] > revision
        assert request(port, "GET", other + base, 200) == [nested]
    with server(app, **options) as port:
        assert request(port, "GET", url, 200) == saved
        request(port, "DELETE", other, 204)
        ref = f"{base}/{nested['id']}"
        assert request(port, "GET", ref, 200) == {**nested, **empty}
        for path in [ref, url, f"/{parent}/{owner_id}"]:
            request(port, "DELETE", path, 204)
        remaining = request(port, "GET", base, 200)

    def task(action, ok=True):
        result = subprocess.run(
            ["./app-server", action],
            check=False,
            cwd=app,
            env={**ENV, **options},
            capture_output=True,
            text=True,
            timeout=25,
        )
        assert (result.returncode == 0) == ok, (action, result.stderr)
        return result.stdout

    target, join = (
        ("topic", "taggings") if app.name == "journal" else ("member", "memberships")
    )
    dated = "visits" if app.name == "journal" else "expenses"
    column = "context" if app.name == "journal" else "role"
    timed = "observations" if app.name == "journal" else "milestones"
    decimal = "readings" if app.name == "journal" else "estimates"
    log = "outings" if app.name == "journal" else "shifts"
    assert f"lock_{log}" in task("db:rollback")
    assert f"create_{log}" in task("db:rollback")
    assert f"lock_{decimal}" in task("db:rollback")
    assert f"create_{decimal}" in task("db:rollback")
    assert f"lock_{timed}" in task("db:rollback")
    assert f"create_{timed}" in task("db:rollback")
    assert f"add_{column}_to_{join}" in task("db:rollback")
    assert f"lock_{dated}" in task("db:rollback")
    assert f"create_{dated}" in task("db:rollback")
    assert f"index_{target}_id" in task("db:rollback")
    assert f"create_{join}" in task("db:rollback")
    assert f"create_{target}s" in task("db:rollback")
    if app.name == "journal":
        assert "add_owner_to_credits" in task("db:rollback")
        assert "create_credits" in task("db:rollback")
    else:
        assert "create_contacts" in task("db:rollback")
    assert f"add_source_to_{child}" in task("db:rollback")
    task("db:verify", False)
    count = 15 if app.name == "journal" else 14
    assert f"Applied {count} migration" in task("db:migrate")
    assert "Applied 0" in task("db:migrate")
    task("db:verify")
    with server(app, **options) as port:
        assert request(port, "GET", f"/{log}", 200) == []
        assert request(port, "GET", f"/{decimal}", 200) == []
        assert request(port, "GET", f"/{timed}", 200) == []
        assert request(port, "GET", f"/{dated}", 200) == []
        assert request(port, "GET", base, 200) == remaining
    print(f"{child} source forms, scopes, validation, deletion and restart passed")


def verify_previews(app, options, prefix):
    index = "/_leaves/mailers"
    report = index + "/activity_mailer/report"
    receipt = index + "/" + prefix + "_receipt/saved"
    default = "reader@example.invalid"

    development = {**options, "LEAVES_ENV": "development"}

    def cli(*args, ok=True, **extra):
        proc = subprocess.run(
            ["./app-server", *args],
            cwd=app,
            env={**ENV, **development, **extra},
            check=False,
            capture_output=True,
            timeout=15,
        )
        assert (proc.returncode == 0) == ok, (args, proc.stderr)
        return proc.stdout

    def get(path, code=200, **headers):
        conn = HTTPConnection("127.0.0.1", port, timeout=8)
        try:
            conn.request("GET", path, headers=headers)
            res = conn.getresponse()
            raw = res.read()
            assert res.status == code, (path, res.status, raw[:120])
            if code == 200:
                assert res.getheader("Cache-Control") == "no-store"
                assert res.getheader("X-Content-Type-Options") == "nosniff"
                if res.getheader("Content-Type").startswith("text/html"):
                    assert "frame-src data:" in res.getheader("Content-Security-Policy")
                    assert b"data-leaves-build" in raw
                else:
                    assert res.getheader("Content-Disposition").startswith(
                        "attachment;"
                    )
            return raw
        finally:
            conn.close()

    before = cli("mail:status")
    assert before == b"ID State\n"
    assert cli("mail:previews").decode().splitlines() == [receipt, report]
    for env in ("test", "production"):
        cli("mail:previews", LEAVES_ENV=env, ok=False)
        cli("mail:preview", "activity_mailer/report", LEAVES_ENV=env, ok=False)
    cli("mail:preview", "unknown/saved", ok=False)
    cli("mail:preview", prefix + "_receipt/saved", "-1", ok=False)
    cli("mail:enqueue", prefix + "_receipt/saved", default, "1", ok=False)
    cli("mail:enqueue", "activity_mailer/report", default, "2,bad", ok=False)
    repeated = ",".join(["11"] * 1000)
    assert cli("mail:preview", "activity_mailer/report", repeated) == cli(
        "mail:preview", "activity_mailer/report", "11"
    )
    cli("mail:enqueue", "activity_mailer/report", default, repeated + ",11", ok=False)
    with server(app, **options) as port:
        get(index, 404)
        get(report, 404)
    with server(
        app, **{**options, "LEAVES_ENV": "test", "LEAVES_DEV_REVISION": "ab" * 64}
    ) as port:
        get(index, 404)
        get(report, 404)
    with server(app, **development, LEAVES_DEV_REVISION="ab" * 64) as port:
        get(index, 404, Host="unlisted.example")
        listing = get(index)
        assert report.encode() in listing and receipt.encode() in listing
        get(index + "/unknown/report", 404)
        get(report + "?view=part", 400)
        get(report + "?value=1&value=2", 400)
        get(report + "?value=%0A", 400)
        get(report + "?value=" + "2" * 513, 400)
        get(report + "?value=1,0", 422)
        get(receipt + "?value=0", 422)
        get(receipt + "?view=file&file=0", 404)
        sample = get(receipt + "?value=29&view=eml")
        assert sample == cli("mail:preview", prefix + "_receipt/saved", "29")
        parsed = BytesParser(policy=policy.default).parsebytes(sample)
        assert (
            parsed["To"] == default
            and parsed["In-Reply-To"] == "<preview@example.invalid>"
        )
        verify_receipt(parsed, prefix[:-1], 29)
        empty = get(report + "?value=&view=eml")
        assert empty == cli("mail:preview", "activity_mailer/report", "")
        assert (
            BytesParser(policy=policy.default).parsebytes(empty)["Subject"]
            == "Saved " + prefix + " (0) - empty CSV"
        )
        html = get(report + "?value=11,23")
        assert b"sandbox=''" in html
        frame = base64.b64decode(
            re.search(rb"src='data:text/html;base64,([^']+)'", html)[1]
        )
        assert b"<strong>2</strong>" in frame and b"img-src data:" in frame
        assert b"<h1" in frame and ("Saved " + prefix).encode() in frame
        assert b"contains 2" in get(report + "?value=11,23&view=text")
        assert b"multipart/mixed" in get(report + "?value=11,23&view=source")
        download = get(report + "?value=11,23&view=eml")
        assert download == cli("mail:preview", "activity_mailer/report", "11,23")
        assert get(report + "?value=11,%2023,11&view=eml") == download
        assert get(report + "?value=23,11,23&view=file&file=0") == b"id\r\n23\r\n11\r\n"
        subject = "Saved " + prefix + " (2)"
        assert subject.encode() in frame and subject.encode() in html
        msg = BytesParser(policy=policy.default).parsebytes(download)
        assert msg["Subject"] == subject
        (attached,) = msg.iter_attachments()
        assert attached.get_filename() == prefix + ".csv"
        data = get(report + "?value=11,23&view=file&file=0")
        assert data == attached.get_payload(decode=True) == b"id\r\n11\r\n23\r\n"
        get(report + "?view=file&file=1", 404)
    assert cli("mail:status") == before
    print(
        prefix,
        "preview routes, input validation, receipt, download and unchanged queue passed",
    )


def verify_mailbox(app, options, prefix, channel):
    verify_previews(app, options, prefix)

    def command(action, *args, data=None, ok=True):
        result = subprocess.run(
            ["./app-server", f"mailbox:{action}", *args],
            check=False,
            env={**ENV, **options},
            cwd=app,
            capture_output=True,
            timeout=20,
            input=data,
        )
        assert (result.returncode == 0) == ok, (action, result.stdout, result.stderr)
        return result.stdout

    sender = "ada@example.invalid"
    raw = b"From: ada@example.invalid\r\nSubject: New task\r\n\r\nMail <text>\r\n"

    def receive(local, *, ok=True, source=raw, receipt=False):
        recipient = f"{local}@inbox.example.invalid"
        # Exercise the trusted input contract, including builds without the Go gateway.
        envelope = {
            "sender": sender,
            "recipient": recipient,
            "subject": "New task",
            "body": "Mail <text>",
            "source": base64.b64encode(source).decode(),
            "digest": hashlib.sha256(recipient.encode() + source).hexdigest(),
        }
        if receipt:
            envelope["reply_id"] = "<abc@example.invalid>"
        return command("receive", data=json.dumps(envelope).encode(), ok=ok)

    def letters():
        return subprocess.check_output(
            ["./app-server", "mail:status"], cwd=app, env={**ENV, **options}
        ).splitlines()[1:]

    for suffix in ("", "+0", "+01", "+-1", "+1+2", "+9223372036854775808"):
        receive(prefix + suffix, ok=False)
    receive("unregistered+1", ok=False)
    assert receive(prefix + "+1", receipt=True) == b"Queued\n"
    assert receive(prefix + "+1") == b"Duplicate\n"
    assert command("source", "1") == raw
    assert b"1 pending 0" in command("status")
    assert receive(prefix + "+999999", receipt=True) == b"Queued\n"
    path = "/" + prefix
    with server(app, **options) as port:
        request(port, "POST", "/_leaves/inbound", 404, {}, **{"X-Leaves-Relay": "1"})
        before = request(port, "GET", path, 200)
        rev = channel_revisions(port)[channel]
        with ThreadPoolExecutor(2) as workers:
            results = b"".join(workers.map(command, ["work", "work"]))
        assert (
            results.count(b" delivered\n") == 1 and results.count(b" rejected\n") == 1
        ), results
        assert channel_revisions(port)[channel] == rev + 1
    assert receive(prefix + "+1") == b"Duplicate\n"
    command("retry", "1", ok=False)
    status = command("status")
    assert b"1 delivered 1" in status and sender.encode() not in status
    assert letters() == [b"1 pending"]
    subprocess.run(
        ["./app-server", "mail:export"], cwd=app, env={**ENV, **options}, check=True
    )
    receipt = (app / "tmp/mail/1.eml").read_bytes()
    assert b"To: ada@example.invalid\r\n" in receipt
    assert b"Auto-Submitted: auto-replied\r\n" in receipt
    assert b"In-Reply-To: <abc@example.invalid>\r\n" in receipt
    assert b"Mail <text>" not in receipt
    with server(app, **options) as port:
        rows = request(port, "GET", path, 200)
        (new,) = [row for row in rows if row not in before]
        verify_receipt(
            BytesParser(policy=policy.default).parsebytes(receipt),
            prefix[:-1],
            new["id"],
        )
        if prefix == "tasks":
            assert (
                new["title"] == "New task"
                and not new["done"]
                and new["project_id"] == 1
            )
        else:
            assert (
                new["body"] == "Mail <text>"
                and new["author"] == sender
                and new["post_id"] == 1
            )
        assert (
            int(
                subprocess.check_output(
                    ["./app-server", "cache:read", "recent-" + prefix],
                    cwd=app,
                    env={**ENV, **options},
                )
            )
            == new["id"]
        )
        request(port, "DELETE", f"{path}/{new['id']}", 204)
    if "PGDATABASE" in options or "LEAVES_DATABASE_URL" in options or prefix != "tasks":
        return
    # Fail the delivery receipt after the insert, then recover the expired claim.
    db_path = app / "development.sqlite3"
    assert (
        receive(
            "tasks+1",
            source=b"Message-ID: <retry@example.invalid>\r\n" + raw,
            receipt=True,
        )
        == b"Queued\n"
    )
    with sqlite3.connect(db_path) as db:
        db.execute(
            "CREATE TRIGGER fail_receipt BEFORE UPDATE ON leaves_inbound WHEN NEW.state='delivered' BEGIN SELECT RAISE(ABORT,'receipt'); END"
        )
    command("work", ok=False)
    assert command("work") == b""
    assert letters() == [b"1 pending"]
    with sqlite3.connect(db_path) as db:
        assert db.execute(
            "SELECT count(*) FROM tasks WHERE title='New task'"
        ).fetchone() == (0,)
        ident, attempts = db.execute(
            "SELECT id, attempts FROM leaves_inbound WHERE state='processing'"
        ).fetchone()
        assert attempts == 1
        db.execute("DROP TRIGGER fail_receipt")
        db.execute("UPDATE leaves_inbound SET changed=0 WHERE state='processing'")
        db.execute(
            "CREATE TRIGGER fail_task AFTER INSERT ON tasks BEGIN SELECT RAISE(ABORT,'insertion'); END"
        )
    assert b"failed" in command("work", ok=False)
    with sqlite3.connect(db_path) as db:
        assert db.execute(
            "SELECT count(*) FROM tasks WHERE title='New task'"
        ).fetchone() == (0,)
        db.execute("DROP TRIGGER fail_task")
        db.execute("UPDATE leaves_inbound SET changed=0 WHERE state!='failed'")
    command("retry", str(ident))
    assert command("purge") == b"Purged 2 message(s)\n"
    command("source", "1", ok=False)
    assert b"delivered" in command("work")
    assert f"{ident} delivered 3".encode() in command("status")
    assert len(letters()) == 2
    with server(app, **options) as port:
        (new,) = [
            row
            for row in request(port, "GET", "/tasks", 200)
            if row["title"] == "New task"
        ]
        request(port, "DELETE", f"/tasks/{new['id']}", 204)


def verify(base, databases=None):
    journal_options = databases["journal"] if databases else {}
    options = databases["board"] if databases else {}
    check_rich_text(base / "journal", journal_options)
    check_rich_text(base / "board", options)
    check_rich_files(base / "journal", journal_options)
    check_rich_files(base / "board", options)
    check_link_import(base / "journal", journal_options)
    check_link_import(base / "board", options)
    check_assignment(base / "journal", journal_options)
    check_assignment(base / "board", options)
    check_batches(base / "journal", journal_options)
    check_batches(base / "board", options)
    check_projections(base / "journal", journal_options)
    check_projections(base / "board", options)
    check_decimals(base / "journal", journal_options)
    check_decimals(base / "board", options)
    check_zone_preferences(base / "journal", journal_options)
    check_zone_preferences(base / "board", options)
    check_time_zones(base / "journal", journal_options)
    check_time_zones(base / "board", options)
    check_formats(base / "journal", journal_options)
    check_formats(base / "board", options)
    check_duration_reports(base / "journal", journal_options)
    check_duration_reports(base / "board", options)
    check_spending(base / "journal", journal_options)
    check_spending(base / "board", options)
    singular_paths(base / "journal", journal_options, "/masthead")
    singular_paths(base / "journal", journal_options, "/posts/:post_id/location")
    if "LEAVES_DATABASE_URL" not in journal_options:
        check_journal_metrics(base / "journal", journal_options)
    with server(base / "journal", **journal_options) as port:
        verify_assets(port, base / "journal", "/read")
        check_locales(
            port, "/read", "/posts", "Write an entry", "Yazı yaz", "The first frost"
        )
        polymorphic(port, "Post", "Comment", "labels", "name", "/read")
        masthead(port)
        singular_location(port)
        feed = page(port, "/read")
        catalog = channel_revisions(port)
        assert (
            f"data-live='JournalChannel CommentsChannel' data-revisions='{catalog['JournalChannel']} {catalog['CommentsChannel']}'"
            in feed
        )
        assert "<strong>twelve</strong>" in feed
        assert "/posts/2/comments/new" in feed
        assert "name='post_id'" not in page(port, "/posts/2/comments/new")
        assert "value='2'" in page(port, "/comments/new?post_id=2")
        assert "<img" not in page(port, "/comments/new?author=%3Cimg%3E")
        assert "The first frost" in feed and "north shore" in feed
        first = record_revision(port, "/posts/1/comments/1", "CommentsChannel", 1)
        assert "data-live=" not in page(port, "/comments/1/edit")
        request(
            port,
            "POST",
            "/comments",
            201,
            {"post_id": 2, "author": "A", "body": "<b>Hi</b>"},
        )
        assert channel_revisions(port) == {
            **catalog,
            "CommentsChannel": catalog["CommentsChannel"] + 1,
        }
        assert "&lt;b&gt;Hi&lt;/b&gt;" in page(port, "/read")
        assert record_revision(port, "/comments/1", "CommentsChannel", 1) == first
        assert len(request(port, "GET", "/posts?q=frost", 200)) == 1
        rows = request(port, "GET", "/posts?sort=title&direction=desc", 200)
        assert [row["id"] for row in rows] == [1, 2]
        request(port, "DELETE", "/posts/2", 409)
        request(port, "PATCH", "/posts/2", 200, {"body": "**bold** and `<example>`"})
        assert "<strong>bold</strong> and <code>&lt;example&gt;</code>" in page(
            port, "/read"
        )

        locations(port)
        comment_routes(port)
        post = nested_comments(port)
        nested_form(port)
    with server(base / "journal", **journal_options) as port:
        assert request(port, "GET", "/masthead", 200)["title"] == "Lake notes"
        assert request(port, "GET", post, 200)["title"] == "First light"
        assert "North &lt;pond&gt;" in page(port, "/read")
        assert "Two birds" in page(port, "/read")
        assert "&lt;Sam&gt;" in page(port, "/read")
        ice = request(port, "GET", "/comments?q=Ice", 200)[0]
        assert (
            f"href='/posts/{ice['post_id']}/comments/{ice['id']}'>Open recent comment"
            in page(port, "/read")
        )

    board = base / "board"
    singular_paths(board, options, "/projects/:project_id/brief")
    with server(board, **options) as port:
        verify_assets(port, board, "/board")
        check_locales(
            port, "/board", "/projects", "Project board", "Proje panosu", "Proofread"
        )
        polymorphic(port, "Project", "Task", "notes", "body", "/board")
        singular_brief(port)
        assert "Proofread" in page(port, "/board").split("<h3>Done")[0]
        assert "/projects/1/tasks/new" in page(port, "/board")
        assert "data-read='/projects/1'" in page(port, "/board")
        assert "data-read='/projects/1/tasks/1'" in page(port, "/board")
        assert "name='project_id'" not in page(port, "/projects/1/tasks/new")
        assert "value='1'" in page(port, "/tasks/new?project_id=1")
        catalog = channel_revisions(port)
        assert set(catalog) == {"BoardChannel", "TasksChannel"}
        task = "/projects/1/tasks/2"
        before = record_revision(port, task, "TasksChannel", 2)
        assert "data-live=" not in page(port, task + "/edit")
        assert "data-live=" not in page(port, "/projects/1")
        subprocess.run(
            ["./app-server", "broadcast", "TasksChannel", "2"],
            cwd=board,
            check=True,
            env={**ENV, **options},
        )
        assert record_revision(port, "/api/v1/tasks/2", "TasksChannel", 2) == before + 1
        assert channel_revisions(port) == catalog
        assert (
            f"data-live='BoardChannel TasksChannel' data-revisions='{catalog['BoardChannel']} {catalog['TasksChannel']}'"
            in page(port, "/board")
        )
        for args in (["jobs:enqueue", "close_project", "1"], ["jobs:work"]):
            subprocess.run(
                ["./app-server", *args], cwd=board, check=True, env={**ENV, **options}
            )
        assert "Proofread" in page(port, "/board").split("<h3>Done")[1]
        assert record_revision(port, task, "TasksChannel", 2) == before + 2
        changed = channel_revisions(port)
        assert changed["TasksChannel"] > catalog["TasksChannel"]
        assert changed["BoardChannel"] == catalog["BoardChannel"]
        subprocess.run(
            ["./app-server", "broadcast", "BoardChannel"],
            cwd=board,
            check=True,
            env={**ENV, **options},
        )
        assert channel_revisions(port) == {
            **changed,
            "BoardChannel": changed["BoardChannel"] + 1,
        }
        empty = request(port, "POST", "/projects", 201, {"name": "Empty"})
        sections = page(port, "/board").split("<section>")[1:]
        assert len(sections) == 3
        assert "Empty" in sections[0] and "Proofread" not in sections[0]
        assert "Open (0)" in sections[0] and "Proofread" in sections[1]
        assert "Unassigned ideas" in sections[2] and "Proofread" not in sections[2]
        assert "Plan a pocket edition" in sections[2]
        assert all("Plan a pocket edition" not in value for value in sections[:2])
        request(port, "DELETE", f"/projects/{empty['id']}", 204)
        replaced = briefs(port)
        project_id = nested_tasks(port)
        task_routes(port, project_id)
    with server(board, **options) as port:
        assert request(port, "GET", "/projects/1/brief", 200) == replaced
        assert request(port, "GET", f"/projects/{project_id}", 200)["name"] == "Final"
        assert [
            row["title"]
            for row in request(port, "GET", "/tasks", 200)
            if row["project_id"] == project_id
        ] == ["Plan", "Print"]
        assert all(row["done"] for row in request(port, "GET", "/tasks", 200))
    check_import(
        base / "journal",
        journal_options,
        "posts",
        "comments",
        "title",
        {"body": "Notes"},
        {"body": "Tracks", "author": "Ela"},
        "/read",
    )
    check_import(
        board,
        options,
        "projects",
        "tasks",
        "name",
        {},
        {"title": "Check map", "done": True},
        "/board",
    )
    check_optional_reference(base / "journal", journal_options)
    check_optional_reference(board, options)
    check_singular_owner(base / "journal", journal_options)
    check_singular_owner(board, options)
    check_join(base / "journal", journal_options)
    check_join(board, options)
    check_review_hosts(base / "journal", journal_options)
    check_review_hosts(board, options)
    check_deep_routes(base / "journal", journal_options)
    check_deep_routes(board, options)
    check_sources(base / "journal", journal_options)
    check_sources(board, options)
    verify_mailbox(base / "journal", journal_options, "comments", "CommentsChannel")
    verify_mailbox(board, options, "tasks", "TasksChannel")
    if "LEAVES_DATABASE_URL" in options or "PGDATABASE" in options:
        print("Both PostgreSQL example applications passed")
        return
    check_sqlite(base / "journal")
    with tempfile.TemporaryDirectory() as folder:
        backup = Path(folder) / "saved.sqlite3"
        restored = Path(folder) / "restored.sqlite3"
        source = board / "development.sqlite3"
        tool = [sys.executable, str(board / "scripts/database.py")]
        with sqlite3.connect(source) as db:
            db.execute("INSERT INTO leaves_sessions VALUES ('old', 4102444800)")
            db.execute(
                "INSERT INTO leaves_gateway_sessions(digest, username, stamp, expires) VALUES ('old', 'test', 'stamp', 4102444800)"
            )
        subprocess.run([*tool, "backup", source, backup], check=True)
        subprocess.run([*tool, "restore", backup, restored], check=True)
        for path, wanted in [(source, 1), (backup, 1), (restored, 0)]:
            with sqlite3.connect(path) as db:
                for table in ("leaves_sessions", "leaves_gateway_sessions"):
                    assert db.execute(
                        f"SELECT count(*) FROM {table} WHERE digest='old'"
                    ).fetchone() == (wanted,)
        assert (
            subprocess.run(
                [*tool, "restore", backup, restored], check=False, capture_output=True
            ).returncode
            != 0
        )
        with server(board, LEAVES_DATABASE=str(restored)) as port:
            assert "Check the margins" in page(port, "/board")
            assert request(port, "GET", "/projects/1/brief", 200) == replaced
            assert "Revised &lt;brief&gt;" in page(port, "/board")
            assert all(row["done"] for row in request(port, "GET", "/tasks", 200))
    print("Both example applications passed")


def build(base, databases=None, *, seed=True):
    flags = []
    if databases:
        flags = [
            "--database=libpq"
            if "PGDATABASE" in databases["journal"]
            else "--database=postgresql"
        ]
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
        commands = [
            ["blood", "test"],
            ["blood", "build", "--dev", "-o", "app-server"],
        ]
        if seed:
            commands.extend([["./app-server", "db:prepare"]] * 2)
            commands.append(["./app-server", "db:abort_if_pending_migrations"])
        for args in commands:
            subprocess.run(args, cwd=directory, check=True, env=env)


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] != "--production":
        verify(Path(sys.argv[1]))
    else:
        with tempfile.TemporaryDirectory() as tmp:
            build(Path(tmp))
            verify(Path(tmp))
            if "--production" in sys.argv:
                from outgoing import verify_outgoing

                verify_outgoing(Path(tmp) / "board")
                subprocess.run(
                    ["go", "test", "-race", "-count=1", "./..."],
                    cwd=CLI.parent / "gateway",
                    env={**ENV, "LEAVES_TEST_BOARD": str(Path(tmp) / "board")},
                    check=True,
                )

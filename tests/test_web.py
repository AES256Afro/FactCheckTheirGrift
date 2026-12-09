import http.client
import urllib.parse

import pytest

from conftest import FakeClaude, FakeX, submit_response
from factcheck.pipeline import Pipeline
from factcheck.web import serve


@pytest.fixture
def server(settings, store, tweets):
    settings.port = 0
    settings.review_password = "pw"
    settings.backfill = 1
    pipeline = Pipeline(settings, store, FakeX([tweets]), FakeClaude([submit_response()]))
    pipeline.poll_once()
    httpd = serve(settings, store, pipeline)
    yield httpd, store
    httpd.shutdown()


def call(httpd, method, path, form=None, cookie="", csrf=True):
    host, port = httpd.server_address[:2]
    conn = http.client.HTTPConnection(host, port, timeout=5)
    headers = {"Host": f"{host}:{port}"}
    if cookie:
        headers["Cookie"] = cookie
    body = None
    if form is not None:
        if csrf:
            form = {**form, "csrf": httpd.RequestHandlerClass.app.csrf_token()}
        body = urllib.parse.urlencode(form)
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    conn.request(method, path, body=body, headers=headers)
    resp = conn.getresponse()
    return resp.status, dict(resp.getheaders()), resp.read().decode()


def login(httpd):
    status, headers, _ = call(httpd, "POST", "/login", {"password": "pw"})
    assert status == 303
    return headers["Set-Cookie"].split(";")[0]


def test_pages_need_sign_in(server):
    httpd, _ = server
    assert call(httpd, "GET", "/")[0] == 303
    assert call(httpd, "GET", "/health")[0] == 200
    assert call(httpd, "POST", "/login", {"password": "wrong"})[0] == 401


def test_cross_site_post_refused(server):
    httpd, _ = server
    cookie = login(httpd)
    assert call(httpd, "POST", "/a/1/skip", {}, cookie=cookie, csrf=False)[0] == 403


def test_review_list_detail_save_and_skip(server):
    httpd, store = server
    cookie = login(httpd)
    status, _, body = call(httpd, "GET", "/", cookie=cookie)
    assert status == 200 and "Misleading" in body and "/a/1" in body

    status, _, body = call(httpd, "GET", "/a/1", cookie=cookie)
    assert status == 200
    assert "Left out" in body and "x.com/intent/post?in_reply_to=1900000000000000003" in body
    assert "API posting is off" in body
    token = httpd.RequestHandlerClass.app.csrf_token()
    assert body.count("<form") == body.count(f'name=csrf value="{token}"') == 4

    status, _, _ = call(httpd, "POST", "/a/1/save",
                        {"reply": "New reply", "quote": "New quote", "followup0": "src"}, cookie=cookie)
    assert status == 303
    fc = store.factcheck(1)
    assert (fc.reply_text, fc.quote_text, fc.followups) == ("New reply", "New quote", ["src"])

    call(httpd, "POST", "/a/1/skip", {}, cookie=cookie)
    assert store.analysis(1)["status"] == "skipped"


def test_text_is_escaped(server):
    httpd, store = server
    cookie = login(httpd)
    store.update_drafts(1, "<script>alert(1)</script>", "q", [])
    _, _, body = call(httpd, "GET", "/a/1", cookie=cookie)
    assert "<script>alert(1)" not in body and "&lt;script&gt;" in body

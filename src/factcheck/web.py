"""Review page: read each analysis, edit the drafts, then post through the API or open X's composer."""

from __future__ import annotations

import hashlib
import hmac
import html
import json
import logging
import secrets
import threading
import urllib.parse
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .config import Settings
from .pipeline import Pipeline
from .store import Store
from .textlen import LIMIT, weighted_length
from .x_client import post_id_from

log = logging.getLogger(__name__)

COOKIE = "fc_session"
TABS = (
    ("review", "To review"),
    ("posted", "Posted"),
    ("no_action", "No reply needed"),
    ("failed", "Failed"),
    ("queued", "Queued"),
    ("skipped", "Skipped"),
    ("all", "All"),
)
VERDICT_LABEL = {
    "false": "False",
    "misleading": "Misleading",
    "missing_context": "Missing context",
    "framing_only": "Framing only",
    "accurate": "Accurate",
    "unverifiable": "Unverifiable",
}

CSS = """
:root { color-scheme: light dark; --fg:#1b1b1b; --bg:#fafaf8; --muted:#666; --line:#d8d8d4;
  --warn:#9a3412; --ok:#166534; --card:#fff; }
@media (prefers-color-scheme: dark) { :root { --fg:#e8e8e6; --bg:#141414; --muted:#9a9a9a;
  --line:#333; --warn:#f0a070; --ok:#7bd88f; --card:#1c1c1c; } }
* { box-sizing: border-box; }
body { margin:0; font:15px/1.5 system-ui, sans-serif; color:var(--fg); background:var(--bg); }
main { max-width: 920px; margin: 0 auto; padding: 16px; }
header { display:flex; gap:16px; align-items:baseline; flex-wrap:wrap; border-bottom:1px solid var(--line);
  padding-bottom:8px; margin-bottom:16px; }
header h1 { font-size:18px; margin:0; }
nav a { margin-right:12px; color:var(--muted); text-decoration:none; }
nav a.on { color:var(--fg); font-weight:600; text-decoration:underline; }
a { color: inherit; }
.card { background:var(--card); border:1px solid var(--line); border-radius:3px; padding:12px 14px; margin-bottom:12px; }
.meta { color:var(--muted); font-size:13px; }
.verdict { font-weight:600; }
.v-false, .v-misleading, .v-missing_context { color:var(--warn); }
.v-accurate { color:var(--ok); }
blockquote { margin:8px 0; padding:4px 12px; border-left:3px solid var(--line); white-space:pre-wrap; }
textarea { width:100%; font:inherit; padding:6px; border:1px solid var(--line); border-radius:2px;
  background:var(--bg); color:var(--fg); }
button, .button { font:inherit; padding:5px 12px; border:1px solid var(--fg); border-radius:2px;
  background:var(--bg); color:var(--fg); cursor:pointer; text-decoration:none; display:inline-block; }
button.primary { background:var(--fg); color:var(--bg); }
form.inline { display:inline; }
.row { display:flex; gap:8px; flex-wrap:wrap; align-items:center; margin:8px 0; }
.count { font-size:12px; color:var(--muted); }
.over { color:var(--warn); font-weight:600; }
h2 { font-size:16px; margin:18px 0 6px; }
ul { margin:4px 0; padding-left:20px; }
.error { color:var(--warn); white-space:pre-wrap; }
input[type=text], input[type=password] { font:inherit; padding:5px; border:1px solid var(--line);
  background:var(--bg); color:var(--fg); min-width: 320px; }
"""

COUNTER_JS = """
for (const t of document.querySelectorAll('textarea[data-count]')) {
  const out = document.getElementById(t.dataset.count);
  const len = s => { let n = 0; const urls = s.match(/https?:\\/\\/\\S+/gi) || [];
    let rest = s.replace(/https?:\\/\\/\\S+/gi, ''); n += urls.length * 23;
    for (const ch of rest) { const c = ch.codePointAt(0);
      n += (c <= 0x10FF || (c >= 0x2000 && c <= 0x200D) || (c >= 0x2010 && c <= 0x201F) ||
            (c >= 0x2032 && c <= 0x2037)) ? 1 : 2; } return n; };
  const upd = () => { const n = len(t.value); out.textContent = n + ' / 280';
    out.className = n > 280 ? 'count over' : 'count'; };
  t.addEventListener('input', upd); upd();
}
"""


def e(text: object) -> str:
    return html.escape(str(text or ""), quote=True)


def intent_reply(post_id: str, text: str) -> str:
    return "https://x.com/intent/post?" + urllib.parse.urlencode({"in_reply_to": post_id, "text": text})


def intent_quote(post_url: str, text: str) -> str:
    return "https://x.com/intent/post?" + urllib.parse.urlencode({"text": text, "url": post_url})


class App:
    def __init__(self, settings: Settings, store: Store, pipeline: Pipeline):
        self.s = settings
        self.store = store
        self.pipeline = pipeline
        secret = settings.session_secret
        if not secret:
            path = settings.data_dir / "session-secret"
            if not path.exists():
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(secrets.token_hex(32))
                path.chmod(0o600)
            secret = path.read_text().strip()
        self.secret = secret.encode()

    def session_token(self) -> str:
        return hmac.new(self.secret, b"owner", hashlib.sha256).hexdigest()

    def csrf_token(self) -> str:
        return hmac.new(self.secret, b"csrf", hashlib.sha256).hexdigest()

    def csrf_field(self) -> str:
        return f'<input type=hidden name=csrf value="{self.csrf_token()}">'

    def background(self, fn, *args) -> None:
        def run():
            try:
                fn(*args)
            except Exception:
                log.exception("background task failed")

        threading.Thread(target=run, daemon=True).start()

    # -- pages ------------------------------------------------------------------------------

    def page(self, title: str, body: str, tab: str = "") -> str:
        nav = "".join(
            f'<a href="/?status={k}" class="{"on" if k == tab else ""}">{e(v)}</a>' for k, v in TABS
        )
        accounts = ", ".join(f"@{a}" for a in self.s.accounts) or "no accounts set"
        return (
            f"<!doctype html><html lang=en><head><meta charset=utf-8>"
            f'<meta name=viewport content="width=device-width, initial-scale=1">'
            f"<title>{e(title)}</title><style>{CSS}</style></head><body><main>"
            f'<header><h1><a href="/" style="text-decoration:none">Fact-check log</a></h1>'
            f'<span class=meta>Following {e(accounts)}. Posting: {e(self.s.post_mode)}.</span></header>'
            f"<nav>{nav}</nav><div style='height:12px'></div>{body}"
            f"<script>{COUNTER_JS}</script></main></body></html>"
        )

    def login_page(self, failed: bool = False) -> str:
        msg = "<p class=error>Wrong password.</p>" if failed else ""
        return (
            f"<!doctype html><html lang=en><head><meta charset=utf-8><title>Sign in</title>"
            f"<style>{CSS}</style></head><body><main><h1 style='font-size:18px'>Fact-check log</h1>{msg}"
            f"<form method=post action=/login class=row><input type=password name=password "
            f"autofocus placeholder=Password><button class=primary>Sign in</button></form></main></body></html>"
        )

    def list_page(self, status: str) -> str:
        statuses = None if status == "all" else (status,)
        rows = self.store.analyses(statuses)
        check = (
            f"<form method=post action=/check class=row>{self.csrf_field()}<input type=text name=url "
            "placeholder='Post URL to check now'><button>Check</button></form>"
            if self.s.can_read_x
            else "<p class=meta>Set X_BEARER_TOKEN to fetch posts.</p>"
        )
        items = []
        for r in rows:
            fc = self.store.factcheck(r["id"])
            post = self.store.post(r["post_id"])
            text = (post.text if post else "")[:280]
            verdict = r["verdict"] or ""
            extra = ""
            if fc and fc.bigotry.present:
                extra += " · bigotry"
            if fc and fc.targets_private_individual:
                extra += " · targets a private person"
            summary = e(fc.summary) if fc else f"<span class=error>{e(r['error'])}</span>" if r["error"] else ""
            items.append(
                f'<div class=card><div class=meta>@{e(r["author"])} · {e(r["post_created_at"])} · '
                f'<a href="{e(r["post_url"])}" target=_blank rel=noopener>on X</a> · {e(r["status"])}</div>'
                f'<div><span class="verdict v-{e(verdict)}">{e(VERDICT_LABEL.get(verdict, verdict or "Not analysed"))}</span>'
                f'{" (" + e(r["confidence"]) + ")" if r["confidence"] else ""}{e(extra)}</div>'
                f"<blockquote>{e(text)}</blockquote><div>{summary}</div>"
                f'<div class=row><a class=button href="/a/{r["id"]}">Open</a></div></div>'
            )
        body = check + ("".join(items) or "<p class=meta>Nothing here.</p>")
        return self.page("Fact-check log", body, status)

    def detail_page(self, analysis_id: int) -> str | None:
        r = self.store.analysis(analysis_id)
        if r is None:
            return None
        fc = self.store.factcheck(analysis_id)
        post = self.store.post(r["post_id"])
        parts = [
            f'<div class=meta>@{e(r["author"])} · {e(r["post_created_at"])} · '
            f'<a href="{e(r["post_url"])}" target=_blank rel=noopener>open on X</a> · status {e(r["status"])}'
            f' · {e(r["model"])}</div>'
        ]
        if post:
            parts.append(f"<blockquote>{e(post.text)}</blockquote>")
            if post.quoted:
                parts.append(f"<div class=meta>Quoting @{e(post.quoted.author_username)}</div>"
                             f"<blockquote>{e(post.quoted.text)}</blockquote>")
            for m in post.media:
                if m.url:
                    parts.append(f'<a href="{e(m.url)}" target=_blank rel=noopener>{e(m.kind)}</a> ')
        if r["error"]:
            parts.append(f"<p class=error>{e(r['error'])}</p>")
        if r["transcript"]:
            parts.append(f"<details><summary>Video transcript</summary><p>{e(r['transcript'])}</p></details>")

        if fc:
            verdict = VERDICT_LABEL.get(fc.verdict, fc.verdict)
            parts.append(
                f'<h2>Verdict: <span class="verdict v-{e(fc.verdict)}">{e(verdict)}</span> '
                f"({e(fc.confidence)} confidence)</h2><p>{e(fc.summary)}</p>"
            )
            parts.append("<h2>Claims</h2><ul>")
            for c in fc.claims:
                srcs = ", ".join(
                    f'<a href="{e(s.url)}" target=_blank rel=noopener>{e(s.title)}</a>' for s in c.sources
                )
                parts.append(f"<li><b>{e(c.assessment)}</b>: {e(c.claim)}<br>{e(c.explanation)}"
                             f"{'<br><span class=meta>' + srcs + '</span>' if srcs else ''}</li>")
            parts.append("</ul>")
            parts.append("<h2>Left out</h2><ul>" + "".join(f"<li>{e(o)}</li>" for o in fc.omissions) + "</ul>")
            parts.append(f"<h2>What it is selling</h2><p>{e(fc.narrative)}</p>")
            parts.append("<h2>What it takes advantage of</h2><ul>"
                         + "".join(f"<li>{e(x)}</li>" for x in fc.exploits) + "</ul>")
            if fc.bigotry.present:
                parts.append(f"<h2>Bigotry</h2><p>Targets: {e(', '.join(fc.bigotry.targets))}</p>"
                             f"<p>{e(fc.bigotry.explanation)}</p>")
            if fc.targets_private_individual:
                parts.append("<p class=meta>This post singles out a private individual. The drafts "
                             "should not name or locate them; check before posting.</p>")
            parts.append(self.drafts_form(analysis_id, r, fc))
            parts.append("<h2>Sources</h2><ul>" + "".join(
                f'<li><a href="{e(s.url)}" target=_blank rel=noopener>{e(s.title)}</a></li>' for s in fc.sources
            ) + "</ul>")

        actions = self.store.actions(analysis_id)
        if actions:
            parts.append("<h2>Posted</h2><ul>")
            for a in actions:
                link = (f' <a href="https://x.com/i/status/{e(a["x_post_id"])}" target=_blank rel=noopener>view</a>'
                        if a["x_post_id"] else "")
                err = f' <span class=error>{e(a["error"])}</span>' if a["error"] else ""
                parts.append(f"<li>{e(a['kind'])} at {e(a['created_at'])}{link}{err}<br>{e(a['text'])}</li>")
            parts.append("</ul>")

        parts.append(
            f'<div class=row><form class=inline method=post action="/a/{analysis_id}/retry">{self.csrf_field()}'
            f"<button>Run the fact-check again</button></form></div>"
        )
        return self.page(f"Analysis {analysis_id}", "".join(parts), "")

    def drafts_form(self, analysis_id: int, r, fc) -> str:
        def area(name: str, label: str, value: str, rows: int = 3) -> str:
            cid = f"c-{name}"
            return (f"<label><b>{e(label)}</b> <span id={cid} class=count></span><br>"
                    f"<textarea name={name} rows={rows} data-count={cid}>{e(value)}</textarea></label>")

        followups = list(fc.followups) + [""] * (3 - len(fc.followups))
        fields = [area("reply", "Reply", fc.reply_text), area("quote", "Quote post", fc.quote_text)]
        fields += [area(f"followup{i}", f"Follow-up {i + 1} (under the reply)", t, 2)
                   for i, t in enumerate(followups[:3])]
        post_btn = (
            "<button class=primary formaction='/a/%d/post'>Save and post through the API</button>" % analysis_id
            if self.s.can_post_x
            else "<span class=meta>API posting is off (no X user keys). Use the composer links.</span>"
        )
        intents = (
            f'<a class=button href="{e(intent_reply(r["post_id"], fc.reply_text))}" target=_blank rel=noopener>'
            f"Reply in X composer</a>"
            f'<a class=button href="{e(intent_quote(r["post_url"], fc.quote_text))}" target=_blank rel=noopener>'
            f"Quote in X composer</a>"
        )
        verdict_note = "" if fc.should_respond else (
            "<p class=meta>The fact-check found nothing that needs a reply. Drafts are kept in case you disagree.</p>"
        )
        return (
            f"<h2>Drafts</h2>{verdict_note}<form method=post action='/a/{analysis_id}/save'>{self.csrf_field()}"
            + "".join(fields)
            + f"<div class=row><button>Save drafts</button>{post_btn}</div></form>"
            + f"<div class=row>{intents}"
            + f"<form class=inline method=post action='/a/{analysis_id}/manual'>{self.csrf_field()}<button>I posted it myself</button></form>"
            + f"<form class=inline method=post action='/a/{analysis_id}/skip'>{self.csrf_field()}<button>Skip</button></form></div>"
            + "<p class=meta>The composer links open X with the saved text; save first if you edited.</p>"
        )


def make_handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        server_version = "factcheck"

        def log_message(self, fmt, *args):
            log.debug("%s %s", self.address_string(), fmt % args)

        # -- helpers ----------------------------------------------------------------------

        def send(self, status: int, body: str, ctype: str = "text/html; charset=utf-8", headers=None):
            data = body.encode()
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                "img-src https:; form-action 'self'; frame-ancestors 'none'",
            )
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def redirect(self, to: str, headers=None):
            self.send_response(303)
            self.send_header("Location", to)
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def signed_in(self) -> bool:
            if not app.s.review_password:
                return True
            jar = cookies.SimpleCookie(self.headers.get("Cookie", ""))
            got = jar.get(COOKIE)
            return bool(got) and hmac.compare_digest(got.value, app.session_token())

        def form(self) -> dict[str, str]:
            length = min(int(self.headers.get("Content-Length", 0) or 0), 64 * 1024)
            raw = self.rfile.read(length).decode(errors="replace")
            return {k: v[0] for k, v in urllib.parse.parse_qs(raw, keep_blank_values=True).items()}

        # -- routes -----------------------------------------------------------------------

        def do_GET(self):
            url = urllib.parse.urlsplit(self.path)
            if url.path == "/health":
                return self.send(200, "ok", "text/plain")
            if url.path == "/login":
                return self.send(200, app.login_page())
            if not self.signed_in():
                return self.redirect("/login")
            if url.path == "/":
                status = urllib.parse.parse_qs(url.query).get("status", ["review"])[0]
                if status not in dict(TABS):
                    status = "review"
                return self.send(200, app.list_page(status))
            if url.path == "/api/analyses":
                rows = [dict(r) for r in app.store.analyses(limit=100)]
                return self.send(200, json.dumps(rows), "application/json")
            parts = url.path.strip("/").split("/")
            if len(parts) == 2 and parts[0] == "a" and parts[1].isdigit():
                body = app.detail_page(int(parts[1]))
                return self.send(200, body) if body else self.send(404, "Not found", "text/plain")
            return self.send(404, "Not found", "text/plain")

        def do_POST(self):
            url = urllib.parse.urlsplit(self.path)
            form = self.form()
            # A form token rather than an Origin check: behind Tailscale Serve or another proxy the
            # Host header the app sees need not match the address in the browser.
            if url.path != "/login" and not hmac.compare_digest(
                form.get("csrf", "").encode(), app.csrf_token().encode()
            ):
                return self.send(403, "Missing or stale form token. Reload the page.", "text/plain")
            if url.path == "/login":
                ok = app.s.review_password and hmac.compare_digest(
                    form.get("password", "").encode(), app.s.review_password.encode()
                )
                if not ok:
                    return self.send(401, app.login_page(failed=True))
                cookie = f"{COOKIE}={app.session_token()}; HttpOnly; SameSite=Strict; Path=/; Max-Age=2592000"
                return self.redirect("/", {"Set-Cookie": cookie})
            if not self.signed_in():
                return self.redirect("/login")
            if url.path == "/check":
                try:
                    post_id = post_id_from(form.get("url", ""))
                except ValueError as err:
                    return self.send(400, str(err), "text/plain")
                app.background(app.pipeline.check_post_id, post_id)
                return self.redirect("/?status=all")

            parts = url.path.strip("/").split("/")
            if len(parts) != 3 or parts[0] != "a" or not parts[1].isdigit():
                return self.send(404, "Not found", "text/plain")
            aid, action = int(parts[1]), parts[2]
            row = app.store.analysis(aid)
            if row is None:
                return self.send(404, "Not found", "text/plain")

            if action in ("save", "post"):
                followups = [form.get(f"followup{i}", "").strip() for i in range(3)]
                app.store.update_drafts(
                    aid, form.get("reply", "").strip(), form.get("quote", "").strip(),
                    [f for f in followups if f],
                )
                if action == "post":
                    texts = [form.get("reply", ""), form.get("quote", "")] + followups
                    if any(weighted_length(t) > LIMIT for t in texts):
                        return self.send(400, "A draft is over 280 characters. Go back and shorten it.", "text/plain")
                    app.pipeline.publish(aid)
            elif action == "manual":
                app.store.record_action(aid, "manual", "Posted by hand from the X composer")
                app.store.set_status(aid, "posted")
            elif action == "skip":
                app.store.set_status(aid, "skipped")
            elif action == "retry":
                post = app.store.post(row["post_id"])
                if post:
                    app.background(app.pipeline.process, post, aid)
            else:
                return self.send(404, "Not found", "text/plain")
            return self.redirect(f"/a/{aid}")

    Handler.app = app
    return Handler


def serve(settings: Settings, store: Store, pipeline: Pipeline) -> ThreadingHTTPServer:
    if not settings.review_password and settings.host not in ("127.0.0.1", "localhost", "::1"):
        raise SystemExit("Set REVIEW_PASSWORD before binding the review page to a non-loopback address")
    app = App(settings, store, pipeline)
    httpd = ThreadingHTTPServer((settings.host, settings.port), make_handler(app))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    log.info("review page on http://%s:%s", settings.host, settings.port)
    return httpd

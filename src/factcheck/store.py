"""SQLite record of followed accounts, fetched posts, analyses and what was posted, plus a
Markdown copy of each analysis under data/log/<date>/ for reading without the app."""

from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .models import FactCheck, Media, Post

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    username TEXT PRIMARY KEY,
    user_id TEXT,
    since_id TEXT,
    checked_at TEXT
);
CREATE TABLE IF NOT EXISTS posts (
    id TEXT PRIMARY KEY,
    author TEXT NOT NULL,
    created_at TEXT,
    url TEXT NOT NULL,
    post_json TEXT NOT NULL,
    fetched_at TEXT NOT NULL
);
-- status: queued | analysing | review | no_action | posted | skipped | failed
CREATE TABLE IF NOT EXISTS analyses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    post_id TEXT NOT NULL REFERENCES posts(id),
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    model TEXT,
    verdict TEXT,
    confidence TEXT,
    transcript TEXT,
    factcheck_json TEXT,
    notes_json TEXT,
    usage_json TEXT,
    error TEXT
);
CREATE INDEX IF NOT EXISTS analyses_status ON analyses(status);
CREATE INDEX IF NOT EXISTS analyses_post ON analyses(post_id);
-- kind: reply | quote | followup
CREATE TABLE IF NOT EXISTS actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    analysis_id INTEGER NOT NULL REFERENCES analyses(id),
    kind TEXT NOT NULL,
    text TEXT NOT NULL,
    x_post_id TEXT,
    error TEXT,
    created_at TEXT NOT NULL
);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def post_to_json(post: Post) -> str:
    return json.dumps(asdict(post), ensure_ascii=False)


def post_from_json(raw: str) -> Post:
    d = json.loads(raw)
    quoted = d.pop("quoted", None)
    media = [Media(**m) for m in d.pop("media", [])]
    post = Post(**d, media=media)
    if quoted:
        post.quoted = post_from_json(json.dumps(quoted))
    return post


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)

    def _exec(self, sql: str, args: tuple = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self.db.execute(sql, args)
            self.db.commit()
            return cur

    def _all(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self.db.execute(sql, args).fetchall()

    def _one(self, sql: str, args: tuple = ()) -> sqlite3.Row | None:
        with self._lock:
            return self.db.execute(sql, args).fetchone()

    # -- accounts ---------------------------------------------------------------------------

    def account(self, username: str) -> sqlite3.Row | None:
        return self._one("SELECT * FROM accounts WHERE username = ?", (username.lower(),))

    def save_account(self, username: str, user_id: str, since_id: str | None) -> None:
        self._exec(
            "INSERT INTO accounts(username, user_id, since_id, checked_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(username) DO UPDATE SET user_id = excluded.user_id, "
            "since_id = COALESCE(excluded.since_id, accounts.since_id), checked_at = excluded.checked_at",
            (username.lower(), user_id, since_id, now()),
        )

    def accounts(self) -> list[sqlite3.Row]:
        return self._all("SELECT * FROM accounts ORDER BY username")

    # -- posts and analyses -----------------------------------------------------------------

    def save_post(self, post: Post) -> None:
        self._exec(
            "INSERT OR IGNORE INTO posts(id, author, created_at, url, post_json, fetched_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (post.id, post.author_username.lower(), post.created_at, post.url, post_to_json(post), now()),
        )

    def post(self, post_id: str) -> Post | None:
        row = self._one("SELECT post_json FROM posts WHERE id = ?", (post_id,))
        return post_from_json(row["post_json"]) if row else None

    def has_analysis(self, post_id: str) -> bool:
        return self._one("SELECT 1 FROM analyses WHERE post_id = ?", (post_id,)) is not None

    def new_analysis(self, post_id: str, status: str = "queued") -> int:
        t = now()
        cur = self._exec(
            "INSERT INTO analyses(post_id, status, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (post_id, status, t, t),
        )
        return int(cur.lastrowid)

    def set_status(self, analysis_id: int, status: str, error: str | None = None) -> None:
        self._exec(
            "UPDATE analyses SET status = ?, error = ?, updated_at = ? WHERE id = ?",
            (status, error, now(), analysis_id),
        )

    def save_result(
        self,
        analysis_id: int,
        *,
        status: str,
        model: str,
        factcheck: FactCheck,
        transcript: str,
        notes: list[str],
        usage: dict[str, Any],
    ) -> None:
        self._exec(
            "UPDATE analyses SET status = ?, model = ?, verdict = ?, confidence = ?, transcript = ?, "
            "factcheck_json = ?, notes_json = ?, usage_json = ?, error = NULL, updated_at = ? WHERE id = ?",
            (
                status,
                model,
                factcheck.verdict,
                factcheck.confidence,
                transcript,
                factcheck.model_dump_json(),
                json.dumps(notes, ensure_ascii=False),
                json.dumps(usage),
                now(),
                analysis_id,
            ),
        )

    def update_drafts(self, analysis_id: int, reply: str, quote: str, followups: list[str]) -> None:
        fc = self.factcheck(analysis_id)
        if fc is None:
            return
        fc.reply_text, fc.quote_text, fc.followups = reply, quote, followups
        self._exec(
            "UPDATE analyses SET factcheck_json = ?, updated_at = ? WHERE id = ?",
            (fc.model_dump_json(), now(), analysis_id),
        )

    def analysis(self, analysis_id: int) -> sqlite3.Row | None:
        return self._one(
            "SELECT a.*, p.url AS post_url, p.author AS author, p.created_at AS post_created_at "
            "FROM analyses a JOIN posts p ON p.id = a.post_id WHERE a.id = ?",
            (analysis_id,),
        )

    def factcheck(self, analysis_id: int) -> FactCheck | None:
        row = self._one("SELECT factcheck_json FROM analyses WHERE id = ?", (analysis_id,))
        if not row or not row["factcheck_json"]:
            return None
        return FactCheck.model_validate_json(row["factcheck_json"])

    def analyses(self, statuses: tuple[str, ...] | None = None, limit: int = 200) -> list[sqlite3.Row]:
        sql = (
            "SELECT a.*, p.url AS post_url, p.author AS author, p.created_at AS post_created_at "
            "FROM analyses a JOIN posts p ON p.id = a.post_id"
        )
        args: tuple = ()
        if statuses:
            sql += f" WHERE a.status IN ({','.join('?' * len(statuses))})"
            args = statuses
        sql += " ORDER BY a.id DESC LIMIT ?"
        return self._all(sql, args + (limit,))

    def count_today(self) -> int:
        today = datetime.now(timezone.utc).date().isoformat()
        row = self._one(
            "SELECT COUNT(*) AS n FROM analyses WHERE created_at >= ? AND status NOT IN ('queued')",
            (today,),
        )
        return int(row["n"]) if row else 0

    def queued(self) -> list[sqlite3.Row]:
        return self._all("SELECT * FROM analyses WHERE status = 'queued' ORDER BY id")

    # -- actions ----------------------------------------------------------------------------

    def record_action(
        self, analysis_id: int, kind: str, text: str, x_post_id: str = "", error: str = ""
    ) -> None:
        self._exec(
            "INSERT INTO actions(analysis_id, kind, text, x_post_id, error, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (analysis_id, kind, text, x_post_id or None, error or None, now()),
        )

    def actions(self, analysis_id: int) -> list[sqlite3.Row]:
        return self._all("SELECT * FROM actions WHERE analysis_id = ? ORDER BY id", (analysis_id,))


# -- Markdown log ----------------------------------------------------------------------------


def write_markdown(log_dir: Path, post: Post, fc: FactCheck, transcript: str, model: str) -> Path:
    day = (post.created_at or now())[:10]
    path = log_dir / day / f"{post.author_username.lower()}-{post.id}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        f"# @{post.author_username} {post.id}",
        "",
        f"- Post: {post.url}",
        f"- Posted: {post.created_at}",
        f"- Verdict: {fc.verdict} ({fc.confidence} confidence)",
        f"- Respond: {'yes' if fc.should_respond else 'no'}",
        f"- Targets a private individual: {'yes' if fc.targets_private_individual else 'no'}",
        f"- Model: {model}",
        "",
        "## Post text",
        "",
        "> " + post.text.replace("\n", "\n> "),
        "",
    ]
    if post.quoted:
        lines += [f"Quoting @{post.quoted.author_username}:", "", "> " + post.quoted.text.replace("\n", "\n> "), ""]
    if transcript:
        lines += ["## Video transcript (machine generated)", "", transcript, ""]
    lines += ["## Summary", "", fc.summary, "", "## Claims", ""]
    for c in fc.claims:
        lines.append(f"- **{c.assessment}**: {c.claim}")
        lines.append(f"  {c.explanation}")
        for s in c.sources:
            lines.append(f"  - [{s.title}]({s.url})")
    lines += ["", "## Left out", ""] + [f"- {o}" for o in fc.omissions or ["Nothing recorded."]]
    lines += ["", "## What it is selling", "", fc.narrative or "Nothing recorded.", ""]
    lines += ["## What it takes advantage of", ""] + [f"- {x}" for x in fc.exploits or ["Nothing recorded."]]
    lines += ["", "## Bigotry", ""]
    if fc.bigotry.present:
        lines += [f"Targets: {', '.join(fc.bigotry.targets)}", "", fc.bigotry.explanation]
    else:
        lines.append("None found.")
    lines += ["", "## Drafts", "", "Reply:", "", fc.reply_text, "", "Quote:", "", fc.quote_text, ""]
    for i, f in enumerate(fc.followups, 1):
        lines += [f"Follow-up {i}:", "", f, ""]
    lines += ["## Sources", ""] + [f"- [{s.title}]({s.url})" for s in fc.sources]
    path.write_text("\n".join(lines) + "\n")
    return path

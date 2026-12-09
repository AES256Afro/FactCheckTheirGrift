"""Poll followed accounts, fact-check new posts, and post (or queue for review) the drafts."""

from __future__ import annotations

import logging
import threading
from dataclasses import asdict
from typing import Any

from . import analyze, media, textlen
from .config import Settings
from .models import FactCheck, Post
from .store import Store, write_markdown
from .x_client import XClient, XError

log = logging.getLogger(__name__)

RESPOND_VERDICTS = ("false", "misleading", "missing_context")


class Pipeline:
    def __init__(self, settings: Settings, store: Store, x: XClient, claude: Any | None = None):
        self.s = settings
        self.store = store
        self.x = x
        self.claude = claude
        self._work = threading.Lock()

    # -- polling ----------------------------------------------------------------------------

    def poll_once(self) -> int:
        """Fetch new posts from every followed account. Returns how many were analysed."""
        done = 0
        for username in self.s.accounts:
            try:
                done += self._poll_account(username)
            except XError as err:
                log.error("polling @%s failed: %s", username, err)
        done += self.drain_queue()
        return done

    def _poll_account(self, username: str) -> int:
        row = self.store.account(username)
        user_id = row["user_id"] if row and row["user_id"] else self.x.user_id(username)
        since_id = row["since_id"] if row else None
        first_look = since_id is None

        posts = self.x.user_posts(user_id, since_id, max_results=max(5, self.s.backfill or 5))
        posts = [p for p in posts if not p.is_repost]
        if not self.s.include_quotes:
            posts = [p for p in posts if p.quoted is None]
        newest = max((int(p.id) for p in posts), default=None)

        if first_look:
            # Start following from now; only the newest BACKFILL posts are checked.
            posts = sorted(posts, key=lambda p: int(p.id), reverse=True)[: self.s.backfill]
            log.info("following @%s from post %s, backfilling %d", username, newest, len(posts))

        count = 0
        for post in sorted(posts, key=lambda p: int(p.id)):
            self.store.save_post(post)
            if self.store.has_analysis(post.id):
                continue
            if self.s.daily_limit and self.store.count_today() >= self.s.daily_limit:
                self.store.new_analysis(post.id, status="queued")
                log.warning("daily limit of %d reached; queued %s", self.s.daily_limit, post.url)
                continue
            self.process(post)
            count += 1
        self.store.save_account(username, user_id, str(newest) if newest else since_id)
        return count

    def drain_queue(self) -> int:
        count = 0
        for row in self.store.queued():
            if self.s.daily_limit and self.store.count_today() >= self.s.daily_limit:
                break
            post = self.store.post(row["post_id"])
            if post:
                self.process(post, analysis_id=row["id"])
                count += 1
        return count

    # -- one post ---------------------------------------------------------------------------

    def check_post_id(self, post_id: str) -> int:
        post = self.x.get_post(post_id)
        self.store.save_post(post)
        return self.process(post)

    def process(self, post: Post, analysis_id: int | None = None) -> int:
        with self._work:
            return self._process(post, analysis_id)

    def _process(self, post: Post, analysis_id: int | None) -> int:
        if analysis_id is None:
            analysis_id = self.store.new_analysis(post.id, status="analysing")
        else:
            self.store.set_status(analysis_id, "analysing")
        log.info("fact-checking %s", post.url)

        transcript = ""
        if self.s.transcribe_video:
            video = next((m.video_url for p in (post, post.quoted) if p for m in p.media if m.video_url), "")
            if video:
                try:
                    transcript = media.transcribe(video, self.s.whisper_model, self.s.data_dir / "models")
                except Exception as err:  # a failed transcript should not stop the fact-check
                    log.warning("transcription failed for %s: %s", post.url, err)

        try:
            result = analyze.run(post, self.s, transcript=transcript, client=self.claude)
        except Exception as err:
            log.error("analysis failed for %s: %s", post.url, err)
            self.store.set_status(analysis_id, "failed", error=str(err)[:2000])
            return analysis_id

        fc = clean_drafts(result.factcheck)
        status = "review" if fc.should_respond else "no_action"
        self.store.save_result(
            analysis_id,
            status=status,
            model=result.model,
            factcheck=fc,
            transcript=transcript,
            notes=result.research_notes,
            usage=asdict(result.usage),
        )
        write_markdown(self.s.log_dir, post, fc, transcript, result.model)
        log.info("%s: %s (%s), %s", post.url, fc.verdict, fc.confidence, status)

        if status == "review" and self.s.post_mode == "auto" and auto_eligible(fc):
            self.publish(analysis_id)
        return analysis_id

    # -- posting ----------------------------------------------------------------------------

    def publish(self, analysis_id: int) -> list[str]:
        """Post the quote, the reply and its follow-ups. Returns the new post ids."""
        row = self.store.analysis(analysis_id)
        fc = self.store.factcheck(analysis_id)
        if row is None or fc is None:
            raise ValueError(f"no finished analysis {analysis_id}")
        target = row["post_id"]
        posted: list[str] = []
        errors: list[str] = []

        def attempt(kind: str, text: str, **kw) -> str:
            try:
                new_id = self.x.create_post(text, **kw)
            except XError as err:
                self.store.record_action(analysis_id, kind, text, error=str(err))
                errors.append(f"{kind}: {err}")
                return ""
            self.store.record_action(analysis_id, kind, text, x_post_id=new_id)
            posted.append(new_id)
            return new_id

        # A retry after a partial failure must not post the same quote or reply twice.
        already = {a["kind"] for a in self.store.actions(analysis_id) if a["x_post_id"]}
        if self.s.post_quote and fc.quote_text.strip() and "quote" not in already:
            attempt("quote", fc.quote_text, quote_of=target)
        if self.s.post_reply and fc.reply_text.strip() and "reply" not in already:
            parent = attempt("reply", fc.reply_text, reply_to=target)
            for text in fc.followups:
                if not parent or not text.strip():
                    break
                parent = attempt("followup", text, reply_to=parent)

        self.store.set_status(
            analysis_id, "posted" if (posted or already) else "review", error="; ".join(errors) or None
        )
        return posted


def auto_eligible(fc: FactCheck) -> bool:
    return (
        fc.should_respond
        and fc.confidence == "high"
        and (fc.verdict in RESPOND_VERDICTS or fc.bigotry.present)
        and bool(fc.sources)
    )


def clean_drafts(fc: FactCheck) -> FactCheck:
    fc.reply_text = textlen.trim(fc.reply_text.strip())
    fc.quote_text = textlen.trim(fc.quote_text.strip())
    fc.followups = [textlen.trim(f.strip()) for f in fc.followups if f.strip()][:3]
    return fc

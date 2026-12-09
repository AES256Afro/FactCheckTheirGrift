"""X API v2: read a user's posts (app bearer token) and create posts (OAuth 1.0a user context)."""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from . import oauth1
from .config import Settings
from .models import Media, Post

log = logging.getLogger(__name__)

API = "https://api.x.com/2"

POST_FIELDS = (
    "created_at,text,note_tweet,entities,attachments,referenced_tweets,conversation_id,lang,author_id"
)
EXPANSIONS = (
    "attachments.media_keys,referenced_tweets.id,referenced_tweets.id.author_id,"
    "referenced_tweets.id.attachments.media_keys,author_id"
)
MEDIA_FIELDS = "type,url,preview_image_url,variants,alt_text,duration_ms"
USER_FIELDS = "username,name"


class XError(RuntimeError):
    def __init__(self, status: int, body: str):
        super().__init__(f"X API {status}: {body[:500]}")
        self.status = status
        self.body = body


class XClient:
    def __init__(self, settings: Settings, opener=urllib.request.urlopen):
        self.s = settings
        self._open = opener

    # -- transport --------------------------------------------------------------------------

    def _request(self, method: str, url: str, headers: dict[str, str], body: bytes | None = None):
        for attempt in range(3):
            req = urllib.request.Request(url, data=body, method=method, headers=headers)
            try:
                with self._open(req, timeout=30) as resp:
                    return json.loads(resp.read() or b"{}")
            except urllib.error.HTTPError as err:
                text = err.read().decode(errors="replace")
                if err.code == 429 and attempt < 2:
                    reset = err.headers.get("x-rate-limit-reset")
                    wait = max(5, int(reset) - int(time.time())) if reset else 60
                    wait = min(wait, 900)
                    log.warning("X rate limit hit, waiting %ss", wait)
                    time.sleep(wait)
                    continue
                raise XError(err.code, text) from None
        raise XError(429, "rate limited")

    def _get(self, path: str, params: dict[str, Any]) -> dict:
        if not self.s.x_bearer_token:
            raise XError(0, "X_BEARER_TOKEN is not set")
        query = urllib.parse.urlencode({k: v for k, v in params.items() if v not in (None, "")})
        url = f"{API}{path}?{query}" if query else f"{API}{path}"
        return self._request("GET", url, {"Authorization": f"Bearer {self.s.x_bearer_token}"})

    def _post_json(self, path: str, payload: dict) -> dict:
        if not self.s.can_post_x:
            raise XError(0, "X user-context keys (X_API_KEY and the three others) are not set")
        url = f"{API}{path}"
        auth = oauth1.authorization_header(
            "POST",
            url,
            consumer_key=self.s.x_api_key,
            consumer_secret=self.s.x_api_secret,
            token=self.s.x_access_token,
            token_secret=self.s.x_access_token_secret,
        )
        headers = {"Authorization": auth, "Content-Type": "application/json"}
        return self._request("POST", url, headers, json.dumps(payload).encode())

    # -- reads ------------------------------------------------------------------------------

    def user_id(self, username: str) -> str:
        data = self._get(f"/users/by/username/{urllib.parse.quote(username)}", {})
        if "data" not in data:
            raise XError(404, json.dumps(data))
        return data["data"]["id"]

    def user_posts(self, user_id: str, since_id: str | None, max_results: int = 20) -> list[Post]:
        """Newest-first posts after since_id. Reposts are always left out; replies by setting."""
        exclude = ["retweets"] if self.s.include_replies else ["retweets", "replies"]
        posts: list[Post] = []
        token = None
        for _ in range(5):
            data = self._get(
                f"/users/{user_id}/tweets",
                {
                    "max_results": max(5, min(100, max_results)),
                    "since_id": since_id,
                    "pagination_token": token,
                    "exclude": ",".join(exclude),
                    "tweet.fields": POST_FIELDS,
                    "expansions": EXPANSIONS,
                    "media.fields": MEDIA_FIELDS,
                    "user.fields": USER_FIELDS,
                },
            )
            posts.extend(parse_posts(data))
            token = data.get("meta", {}).get("next_token")
            # Without since_id this is the first look at an account: one page is enough.
            if not token or not since_id:
                break
        return posts

    def get_post(self, post_id: str) -> Post:
        data = self._get(
            f"/tweets/{post_id}",
            {
                "tweet.fields": POST_FIELDS,
                "expansions": EXPANSIONS,
                "media.fields": MEDIA_FIELDS,
                "user.fields": USER_FIELDS,
            },
        )
        if "data" not in data:
            raise XError(404, json.dumps(data))
        data = {**data, "data": [data["data"]]}
        return parse_posts(data)[0]

    # -- writes -----------------------------------------------------------------------------

    def create_post(self, text: str, *, reply_to: str = "", quote_of: str = "") -> str:
        payload: dict[str, Any] = {"text": text}
        if reply_to:
            payload["reply"] = {"in_reply_to_tweet_id": reply_to}
        if quote_of:
            payload["quote_tweet_id"] = quote_of
        data = self._post_json("/tweets", payload)
        return data["data"]["id"]


# -- parsing ---------------------------------------------------------------------------------


def _media_from(item: dict) -> Media:
    kind = item.get("type", "")
    video_url = ""
    variants = [v for v in item.get("variants", []) if v.get("content_type") == "video/mp4"]
    if variants:
        # Lowest bitrate is plenty for speech-to-text and keeps the download small.
        video_url = min(variants, key=lambda v: v.get("bit_rate", 0) or 10**9)["url"]
    return Media(
        kind=kind,
        url=item.get("url") or item.get("preview_image_url", ""),
        video_url=video_url,
        alt_text=item.get("alt_text", "") or "",
        duration_ms=int(item.get("duration_ms", 0) or 0),
    )


def _post_from(raw: dict, users: dict, media: dict, refs: dict, depth: int = 0) -> Post:
    author = users.get(raw.get("author_id", ""), {})
    text = (raw.get("note_tweet") or {}).get("text") or raw.get("text", "")
    urls = [
        u.get("unwound_url") or u.get("expanded_url") or u.get("url", "")
        for u in (raw.get("entities") or {}).get("urls", [])
    ]
    urls = [u for u in urls if u and "x.com/" not in u and "twitter.com/" not in u]
    post = Post(
        id=raw["id"],
        author_username=author.get("username", ""),
        author_name=author.get("name", ""),
        created_at=raw.get("created_at", ""),
        text=text,
        lang=raw.get("lang", ""),
        urls=urls,
        media=[_media_from(media[k]) for k in (raw.get("attachments") or {}).get("media_keys", []) if k in media],
        conversation_id=raw.get("conversation_id", ""),
    )
    for ref in raw.get("referenced_tweets", []) or []:
        if ref.get("type") == "replied_to":
            post.replied_to_id = ref.get("id", "")
        elif ref.get("type") == "retweeted":
            post.is_repost = True
        elif ref.get("type") == "quoted" and depth == 0 and ref.get("id") in refs:
            post.quoted = _post_from(refs[ref["id"]], users, media, refs, depth + 1)
    return post


def parse_posts(data: dict) -> list[Post]:
    inc = data.get("includes", {}) or {}
    users = {u["id"]: u for u in inc.get("users", [])}
    media = {m["media_key"]: m for m in inc.get("media", [])}
    refs = {t["id"]: t for t in inc.get("tweets", [])}
    return [_post_from(raw, users, media, refs) for raw in data.get("data", []) or []]


def post_id_from(text: str) -> str:
    """Accept a numeric id or an x.com / twitter.com status URL."""
    text = text.strip()
    if text.isdigit():
        return text
    path = urllib.parse.urlsplit(text).path.rstrip("/").split("/")
    if "status" in path:
        candidate = path[path.index("status") + 1] if path.index("status") + 1 < len(path) else ""
        if candidate.isdigit():
            return candidate
    raise ValueError(f"not a post id or status URL: {text!r}")

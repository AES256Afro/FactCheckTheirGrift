"""Settings read from the environment (and an optional .env file for local runs)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

POST_MODES = ("review", "auto")


def _load_dotenv(path: Path) -> None:
    if not path.is_file():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key.strip(), value)


def _bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    return int(raw) if raw else default


@dataclass
class Settings:
    accounts: list[str] = field(default_factory=list)
    data_dir: Path = Path("data")
    poll_seconds: int = 300
    backfill: int = 0
    include_replies: bool = False
    include_quotes: bool = True
    daily_limit: int = 60
    transcribe_video: bool = True
    whisper_model: str = "small"

    model: str = "claude-opus-5-5"
    effort: str = "high"
    max_searches: int = 8

    post_mode: str = "review"
    post_quote: bool = True
    post_reply: bool = True

    host: str = "127.0.0.1"
    port: int = 8799
    review_password: str = ""
    session_secret: str = ""

    x_bearer_token: str = ""
    x_api_key: str = ""
    x_api_secret: str = ""
    x_access_token: str = ""
    x_access_token_secret: str = ""

    @property
    def can_read_x(self) -> bool:
        return bool(self.x_bearer_token)

    @property
    def can_post_x(self) -> bool:
        return all(
            (self.x_api_key, self.x_api_secret, self.x_access_token, self.x_access_token_secret)
        )

    @property
    def db_path(self) -> Path:
        return self.data_dir / "factcheck.sqlite3"

    @property
    def log_dir(self) -> Path:
        return self.data_dir / "log"


def load_settings(env_file: Path | None = Path(".env")) -> Settings:
    if env_file is not None:
        _load_dotenv(env_file)
    e = os.environ.get
    accounts = [a.strip().lstrip("@") for a in e("WATCH_ACCOUNTS", "").split(",") if a.strip()]
    mode = e("POST_MODE", "review").strip().lower()
    if mode not in POST_MODES:
        raise SystemExit(f"POST_MODE must be one of {POST_MODES}, got {mode!r}")
    return Settings(
        accounts=accounts,
        data_dir=Path(e("DATA_DIR", "data")),
        poll_seconds=max(60, _int("POLL_SECONDS", 300)),
        backfill=_int("BACKFILL", 0),
        include_replies=_bool("INCLUDE_REPLIES", False),
        include_quotes=_bool("INCLUDE_QUOTES", True),
        daily_limit=_int("DAILY_ANALYSIS_LIMIT", 60),
        transcribe_video=_bool("TRANSCRIBE_VIDEO", True),
        whisper_model=e("WHISPER_MODEL", "small"),
        model=e("CLAUDE_MODEL", "claude-opus-5-5"),
        effort=e("CLAUDE_EFFORT", "high"),
        max_searches=_int("MAX_SEARCHES", 8),
        post_mode=mode,
        post_quote=_bool("POST_QUOTE", True),
        post_reply=_bool("POST_REPLY", True),
        host=e("HOST", "127.0.0.1"),
        port=_int("PORT", 8799),
        review_password=e("REVIEW_PASSWORD", ""),
        session_secret=e("SESSION_SECRET", ""),
        x_bearer_token=e("X_BEARER_TOKEN", ""),
        x_api_key=e("X_API_KEY", ""),
        x_api_secret=e("X_API_SECRET", ""),
        x_access_token=e("X_ACCESS_TOKEN", ""),
        x_access_token_secret=e("X_ACCESS_TOKEN_SECRET", ""),
    )

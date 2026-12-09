from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from factcheck.config import Settings
from factcheck.models import FactCheck
from factcheck.store import Store

FIXTURES = Path(__file__).parent / "fixtures"


def sample_factcheck(**overrides) -> FactCheck:
    data = {
        "summary": "The post says a district put a book in every classroom.",
        "verdict": "misleading",
        "confidence": "high",
        "claims": [
            {
                "claim": "The district put the book in every classroom.",
                "assessment": "false",
                "explanation": "The book is in one high school library, per the district on 2026-11-02.",
                "sources": [{"title": "District statement", "url": "https://example.org/district"}],
            }
        ],
        "omissions": ["The board voted to keep it in the library only."],
        "narrative": "Schools are pushing material on children.",
        "exploits": ["A school board meeting that went viral."],
        "bigotry": {"present": False, "targets": [], "explanation": ""},
        "targets_private_individual": True,
        "should_respond": True,
        "reply_text": "The book is in one high school library, not every classroom: https://example.org/district",
        "quote_text": "This is one library copy at one high school, which the board voted to keep there.",
        "followups": ["District statement: https://example.org/district"],
        "sources": [{"title": "District statement", "url": "https://example.org/district"}],
    }
    data.update(overrides)
    return FactCheck.model_validate(data)


class FakeX:
    def __init__(self, pages: list[dict] | None = None):
        from factcheck.x_client import parse_posts

        self.pages = [parse_posts(p) for p in (pages or [])]
        self.created: list[tuple[str, dict]] = []
        self.fail_kinds: set[str] = set()
        self.since_ids: list = []

    def user_id(self, username):
        return "100"

    def user_posts(self, user_id, since_id, max_results=20):
        self.since_ids.append(since_id)
        return self.pages.pop(0) if self.pages else []

    def create_post(self, text, *, reply_to="", quote_of=""):
        from factcheck.x_client import XError

        kind = "quote" if quote_of else "reply"
        if kind in self.fail_kinds:
            raise XError(403, "reply restricted")
        self.created.append((text, {"reply_to": reply_to, "quote_of": quote_of}))
        return str(9000 + len(self.created))


def block(**kw):
    return SimpleNamespace(**kw)


def response(content, stop_reason, model="claude-opus-5-5", container=None):
    usage = SimpleNamespace(
        input_tokens=1000, output_tokens=200, cache_read_input_tokens=0,
        cache_creation_input_tokens=0, server_tool_use=SimpleNamespace(web_search_requests=2, web_fetch_requests=1),
    )
    return SimpleNamespace(content=content, stop_reason=stop_reason, model=model, usage=usage,
                           container=container, stop_details=None)


class FakeClaude:
    """Stands in for anthropic.Anthropic(): returns scripted responses, records each request."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.requests: list[dict] = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.requests.append(json.loads(json.dumps(kwargs, default=lambda o: o.__dict__)))
        return self.responses.pop(0)


def submit_response(fc: FactCheck | None = None):
    fc = fc or sample_factcheck()
    return response(
        [block(type="text", text="Searched the district site."),
         block(type="tool_use", name="submit_factcheck", id="tu_1", input=json.loads(fc.model_dump_json()))],
        "tool_use",
    )


@pytest.fixture
def settings(tmp_path):
    return Settings(accounts=["watched"], data_dir=tmp_path, transcribe_video=False,
                    x_bearer_token="bearer", backfill=0)


@pytest.fixture
def store(settings):
    return Store(settings.db_path)


@pytest.fixture
def tweets():
    return json.loads((FIXTURES / "user_tweets.json").read_text())

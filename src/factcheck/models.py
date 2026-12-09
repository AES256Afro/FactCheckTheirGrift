"""Data shapes shared across the bot: a fetched post, and the fact-check Claude returns."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Strict(BaseModel):
    # Claude's strict tool schemas need additionalProperties: false on every object.
    model_config = ConfigDict(extra="forbid")


@dataclass
class Media:
    kind: str  # photo | video | animated_gif
    url: str = ""  # photo URL, or the preview image for video
    video_url: str = ""  # smallest mp4 variant, for transcription
    alt_text: str = ""
    duration_ms: int = 0


@dataclass
class Post:
    id: str
    author_username: str
    author_name: str = ""
    created_at: str = ""
    text: str = ""
    lang: str = ""
    urls: list[str] = field(default_factory=list)
    media: list[Media] = field(default_factory=list)
    quoted: "Post | None" = None
    replied_to_id: str = ""
    is_repost: bool = False
    conversation_id: str = ""

    @property
    def url(self) -> str:
        return f"https://x.com/{self.author_username}/status/{self.id}"


Verdict = Literal[
    "false", "misleading", "missing_context", "framing_only", "accurate", "unverifiable"
]
ClaimAssessment = Literal[
    "true", "false", "misleading", "missing_context", "unverifiable", "opinion"
]
Confidence = Literal["low", "medium", "high"]


class Source(Strict):
    title: str
    url: str


class Claim(Strict):
    claim: str = Field(description="The factual claim, stated or implied, in neutral words.")
    assessment: ClaimAssessment
    explanation: str = Field(description="What the record shows, with numbers and dates.")
    sources: list[Source]


class Bigotry(Strict):
    present: bool
    targets: list[str] = Field(description="Groups targeted (never private individuals' names).")
    explanation: str = Field(
        description="What in the post is bigoted and why, quoting or describing the specific words "
        "or framing. Empty when present is false."
    )


class FactCheck(Strict):
    summary: str = Field(description="What the post says or implies, in two or three neutral sentences.")
    verdict: Verdict
    confidence: Confidence
    claims: list[Claim]
    omissions: list[str] = Field(
        description="Context left out that changes the meaning (lies by omission)."
    )
    narrative: str = Field(
        description="The story or frame the post is selling, and to whom."
    )
    exploits: list[str] = Field(
        description="Fears, events, prejudices or people the post takes advantage of."
    )
    bigotry: Bigotry
    targets_private_individual: bool = Field(
        description="True when the post singles out someone who is not a public figure."
    )
    should_respond: bool
    reply_text: str = Field(description="Reply to the post, 270 weighted characters or fewer.")
    quote_text: str = Field(description="Quote-post text, 270 weighted characters or fewer.")
    followups: list[str] = Field(
        description="Up to three further replies, each 270 weighted characters or fewer, "
        "carrying the sources."
    )
    sources: list[Source]

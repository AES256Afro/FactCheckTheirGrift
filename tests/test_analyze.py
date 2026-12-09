import pytest

from conftest import FakeClaude, block, response, submit_response
from factcheck import analyze
from factcheck.x_client import parse_posts


def test_submit_on_first_turn(settings, tweets):
    post = parse_posts(tweets)[0]
    claude = FakeClaude([submit_response()])
    result = analyze.run(post, settings, transcript="spoken words", client=claude)
    assert result.factcheck.verdict == "misleading"
    assert result.usage.web_searches == 2 and result.usage.turns == 1
    req = claude.requests[0]
    assert req["model"] == "claude-opus-5-5"
    assert req["output_config"] == {"effort": "high"}
    assert req["fallbacks"] == "default"
    assert "thinking" not in req
    names = [t["name"] for t in req["tools"]]
    assert names == ["web_search", "web_fetch", "submit_factcheck"]
    assert req["tools"][2]["strict"] is True
    content = req["messages"][0]["content"]
    assert "spoken words" in content[0]["text"] and "The quoted post" in content[0]["text"]
    images = [c["source"]["url"] for c in content if c["type"] == "image"]
    assert images == ["https://pbs.twimg.com/preview.jpg", "https://pbs.twimg.com/photo.jpg"]


def test_pause_turn_resumes_with_container(settings, tweets):
    post = parse_posts(tweets)[0]
    paused = response([block(type="text", text="searching")], "pause_turn",
                      container=block(id="cont_1"))
    claude = FakeClaude([paused, submit_response()])
    result = analyze.run(post, settings, client=claude)
    assert result.usage.turns == 2
    assert claude.requests[1]["container"] == "cont_1"
    assert claude.requests[1]["messages"][1]["role"] == "assistant"


def test_end_turn_without_submit_gets_one_nudge(settings, tweets):
    post = parse_posts(tweets)[0]
    talk = response([block(type="text", text="Here is what I found.")], "end_turn")
    claude = FakeClaude([talk, submit_response()])
    analyze.run(post, settings, client=claude)
    assert "submit_factcheck" in claude.requests[1]["messages"][-1]["content"]

    claude = FakeClaude([talk, talk])
    with pytest.raises(analyze.AnalysisError):
        analyze.run(post, settings, client=claude)


def test_refusal_is_an_error(settings, tweets):
    post = parse_posts(tweets)[0]
    claude = FakeClaude([response([], "refusal")])
    with pytest.raises(analyze.AnalysisError, match="declined"):
        analyze.run(post, settings, client=claude)


def test_invalid_submission_is_an_error(settings, tweets):
    post = parse_posts(tweets)[0]
    bad = response([block(type="tool_use", name="submit_factcheck", id="x", input={"verdict": "nope"})],
                   "tool_use")
    with pytest.raises(analyze.AnalysisError, match="did not validate"):
        analyze.run(post, settings, client=FakeClaude([bad]))

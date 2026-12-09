import copy

from conftest import FakeClaude, FakeX, sample_factcheck, submit_response
from factcheck.pipeline import Pipeline, auto_eligible, clean_drafts


def newer_page(tweets):
    page = copy.deepcopy(tweets)
    page["data"][0]["id"] = "1900000000000000010"
    page["data"][1]["id"] = "1900000000000000009"
    return page


def test_first_look_follows_from_now_without_analysing(settings, store, tweets):
    x = FakeX([tweets, newer_page(tweets)])
    claude = FakeClaude([submit_response(), submit_response()])
    p = Pipeline(settings, store, x, claude)

    assert p.poll_once() == 0
    assert store.account("watched")["since_id"] == "1900000000000000003"
    assert claude.requests == []

    assert p.poll_once() == 2
    assert x.since_ids == [None, "1900000000000000003"]
    assert store.account("watched")["since_id"] == "1900000000000000010"
    rows = store.analyses()
    assert {r["status"] for r in rows} == {"review"}
    assert x.created == []  # review mode posts nothing
    logs = list((settings.data_dir / "log").rglob("*.md"))
    assert len(logs) == 2 and "## Left out" in logs[0].read_text()


def test_backfill_checks_newest_posts_on_first_look(settings, store, tweets):
    settings.backfill = 1
    claude = FakeClaude([submit_response()])
    p = Pipeline(settings, store, FakeX([tweets]), claude)
    assert p.poll_once() == 1
    assert store.analyses()[0]["post_id"] == "1900000000000000003"


def test_daily_limit_queues_then_drains(settings, store, tweets):
    settings.daily_limit = 1
    settings.backfill = 2
    claude = FakeClaude([submit_response(), submit_response()])
    p = Pipeline(settings, store, FakeX([tweets]), claude)
    p.poll_once()
    statuses = sorted(r["status"] for r in store.analyses())
    assert statuses == ["queued", "review"]
    settings.daily_limit = 5
    assert p.drain_queue() == 1


def test_auto_mode_posts_quote_reply_and_followups(settings, store, tweets):
    settings.post_mode = "auto"
    settings.backfill = 1
    x = FakeX([tweets])
    p = Pipeline(settings, store, x, FakeClaude([submit_response()]))
    p.poll_once()
    kinds = [(meta["quote_of"], meta["reply_to"]) for _, meta in x.created]
    assert kinds == [("1900000000000000003", ""), ("", "1900000000000000003"), ("", "9002")]
    assert store.analyses()[0]["status"] == "posted"


def test_auto_mode_holds_low_confidence_for_review(settings, store, tweets):
    settings.post_mode = "auto"
    settings.backfill = 1
    x = FakeX([tweets])
    fc = sample_factcheck(confidence="medium")
    p = Pipeline(settings, store, x, FakeClaude([submit_response(fc)]))
    p.poll_once()
    assert x.created == [] and store.analyses()[0]["status"] == "review"


def test_nothing_to_correct_is_logged_without_reply(settings, store, tweets):
    settings.backfill = 1
    fc = sample_factcheck(verdict="accurate", should_respond=False)
    p = Pipeline(settings, store, FakeX([tweets]), FakeClaude([submit_response(fc)]))
    p.poll_once()
    assert store.analyses()[0]["status"] == "no_action"


def test_publish_retry_does_not_repeat_the_quote(settings, store, tweets):
    settings.backfill = 1
    x = FakeX([tweets])
    p = Pipeline(settings, store, x, FakeClaude([submit_response()]))
    p.poll_once()
    aid = store.analyses()[0]["id"]

    x.fail_kinds = {"reply"}
    p.publish(aid)
    assert len(x.created) == 1
    row = store.analysis(aid)
    assert row["status"] == "posted" and "reply restricted" in row["error"]

    x.fail_kinds = set()
    p.publish(aid)
    assert [m["quote_of"] for _, m in x.created].count("1900000000000000003") == 1
    assert len(x.created) == 3


def test_failed_analysis_is_recorded(settings, store, tweets):
    settings.backfill = 1

    class Broken(FakeClaude):
        def _create(self, **kw):
            raise RuntimeError("network down")

    p = Pipeline(settings, store, FakeX([tweets]), Broken([]))
    p.poll_once()
    row = store.analyses()[0]
    assert row["status"] == "failed" and "network down" in row["error"]


def test_auto_eligible_and_clean_drafts():
    assert auto_eligible(sample_factcheck())
    assert not auto_eligible(sample_factcheck(sources=[]))
    assert auto_eligible(sample_factcheck(verdict="framing_only",
                                          bigotry={"present": True, "targets": ["trans people"], "explanation": "slur"}))
    fc = clean_drafts(sample_factcheck(reply_text="x " * 300, followups=["a", " ", "b", "c", "d"]))
    assert len(fc.reply_text) < 300 and fc.followups == ["a", "b", "c"]

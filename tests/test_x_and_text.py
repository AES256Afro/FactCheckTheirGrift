import io
import json

import pytest

from factcheck import oauth1
from factcheck.config import Settings
from factcheck.textlen import trim, weighted_length
from factcheck.x_client import XClient, parse_posts, post_id_from


def test_oauth1_signature_matches_x_documentation_example():
    # The worked example from X's "Creating a signature" page.
    url = "https://api.twitter.com/1.1/statuses/update.json?include_entities=true"
    params = {
        "status": "Hello Ladies + Gentlemen, a signed OAuth request!",
        "oauth_consumer_key": "xvz1evFS4wEEPTGEFPHBog",
        "oauth_nonce": "kYjzVBB8Y0ZFabxSWbWovY3uYSQ2pTgmZeNu2VS4cg",
        "oauth_signature_method": "HMAC-SHA1",
        "oauth_timestamp": "1318622958",
        "oauth_token": "370773112-GmHxMAgYyLbNEtIKZeRNFsMKPR9EyMZeS9weJAEb",
        "oauth_version": "1.0",
    }
    base = oauth1.signature_base("POST", url, params)
    sig = oauth1.sign(base, "kAcSOqF21Fu85e7zjz7ZN2U4ZRhfV3WpwPAoE3Z7kBw",
                      "LswwdoUaIvS8ltyTt5jkRh4J50vUPVVHtR2YPi5kE")
    assert sig == "hCtSmYh+iHYCEqBWrE7C7hYmtUk="


def test_parse_posts_reads_long_text_links_media_and_quote(tweets):
    posts = parse_posts(tweets)
    first, second = posts
    assert first.author_username == "watched"
    assert first.text.startswith("Long text")
    assert first.urls == ["https://example.org/story?full=1"]
    video, photo = first.media
    assert video.video_url == "https://video.twimg.com/low.mp4"
    assert video.url == "https://pbs.twimg.com/preview.jpg"
    assert photo.alt_text == "a flyer"
    assert first.quoted.author_username == "quoted_user"
    assert first.url == "https://x.com/watched/status/1900000000000000003"
    assert second.replied_to_id == "1700000000000000000"


@pytest.mark.parametrize("text,expected", [
    ("1900000000000000003", "1900000000000000003"),
    ("https://x.com/watched/status/1900000000000000003?s=20", "1900000000000000003"),
    ("https://twitter.com/watched/status/1900000000000000003/photo/1", "1900000000000000003"),
])
def test_post_id_from(text, expected):
    assert post_id_from(text) == expected


def test_post_id_from_rejects_other_urls():
    with pytest.raises(ValueError):
        post_id_from("https://x.com/watched")


def test_create_post_sends_signed_json_reply():
    sent = {}

    class Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def opener(req, timeout):
        sent["url"] = req.full_url
        sent["auth"] = req.get_header("Authorization")
        sent["body"] = json.loads(req.data)
        return Resp(b'{"data": {"id": "42", "text": "x"}}')

    s = Settings(x_api_key="k", x_api_secret="s", x_access_token="t", x_access_token_secret="ts")
    new_id = XClient(s, opener=opener).create_post("hello", reply_to="99")
    assert new_id == "42"
    assert sent["url"] == "https://api.x.com/2/tweets"
    assert sent["auth"].startswith("OAuth ") and 'oauth_signature="' in sent["auth"]
    assert sent["body"] == {"text": "hello", "reply": {"in_reply_to_tweet_id": "99"}}


def test_weighted_length_counts_urls_and_wide_characters():
    assert weighted_length("abc") == 3
    assert weighted_length("see https://example.org/a/very/long/path/that/is/long") == 4 + 23
    assert weighted_length("日本") == 4
    assert weighted_length("ok 👍") == 5


def test_trim_cuts_at_a_word():
    text = "word " * 100
    out = trim(text.strip())
    assert weighted_length(out) <= 280 and out.endswith("…") and "wor…" not in out

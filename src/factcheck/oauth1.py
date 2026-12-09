"""OAuth 1.0a request signing (HMAC-SHA1), enough for X's user-context POST /2/tweets.

Written out rather than pulled from a library: it is the only OAuth flow the bot needs, and the
X documentation's worked example is in the tests as a fixed vector.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time
from urllib.parse import quote, urlsplit, urlunsplit, parse_qsl


def _enc(value: str) -> str:
    return quote(str(value), safe="~-._")


def signature_base(method: str, url: str, params: dict[str, str]) -> str:
    parts = urlsplit(url)
    base_url = urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path, "", ""))
    all_params = list(params.items()) + parse_qsl(parts.query, keep_blank_values=True)
    encoded = sorted((_enc(k), _enc(v)) for k, v in all_params)
    param_str = "&".join(f"{k}={v}" for k, v in encoded)
    return "&".join((method.upper(), _enc(base_url), _enc(param_str)))


def sign(base: str, consumer_secret: str, token_secret: str) -> str:
    key = f"{_enc(consumer_secret)}&{_enc(token_secret)}".encode()
    digest = hmac.new(key, base.encode(), hashlib.sha1).digest()
    return base64.b64encode(digest).decode()


def authorization_header(
    method: str,
    url: str,
    *,
    consumer_key: str,
    consumer_secret: str,
    token: str,
    token_secret: str,
    form_params: dict[str, str] | None = None,
    nonce: str | None = None,
    timestamp: str | None = None,
) -> str:
    """Return the Authorization header. JSON bodies are not signed; form bodies are."""
    oauth = {
        "oauth_consumer_key": consumer_key,
        "oauth_nonce": nonce or secrets.token_hex(16),
        "oauth_signature_method": "HMAC-SHA1",
        "oauth_timestamp": timestamp or str(int(time.time())),
        "oauth_token": token,
        "oauth_version": "1.0",
    }
    base = signature_base(method, url, {**oauth, **(form_params or {})})
    oauth["oauth_signature"] = sign(base, consumer_secret, token_secret)
    return "OAuth " + ", ".join(f'{_enc(k)}="{_enc(v)}"' for k, v in sorted(oauth.items()))

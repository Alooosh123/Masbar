from __future__ import annotations

import re

import httpx

# RFC 6750 bearer token characters. The key itself is never logged or returned.
_BEARER_TOKEN_RE = re.compile(r"^[A-Za-z0-9._~+/-]+=*$")
_OUTER_QUOTES = {'"': '"', "'": "'", "“": "”", "‘": "’"}


def _strip_outer_quotes(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] in _OUTER_QUOTES and value[-1] == _OUTER_QUOTES[value[0]]:
        return value[1:-1].strip()
    return value


def normalize_bearer_token(value: str | None) -> str | None:
    """Normalize safe copy/paste whitespace/quotes, then validate header token bytes."""
    token = (value or "").strip()
    if not token:
        return None

    token = _strip_outer_quotes(token)
    if token[:6].lower() == "bearer" and len(token) > 6 and token[6].isspace():
        token = token[6:].lstrip()
    token = _strip_outer_quotes(token)

    # Bearer tokens cannot contain whitespace. Removing pasted line breaks/spaces is
    # safe normalization and avoids sending those characters in an HTTP header.
    token = "".join(token.split())
    if not _BEARER_TOKEN_RE.fullmatch(token):
        return None
    return token


def bearer_token_problem(value: str | None) -> str | None:
    """Return a safe configuration category; never include credential contents."""
    if not (value or "").strip():
        return "missing_auth_key"
    return None if normalize_bearer_token(value) else "invalid_auth_header"


def build_chat_endpoint(base_url: str | None, path: str) -> str | None:
    """Build only an absolute HTTP(S) endpoint, without query or fragment data."""
    raw = (base_url or "").strip().rstrip("/")
    if not raw or not path.startswith("/") or path.startswith("//"):
        return None
    try:
        url = httpx.URL(f"{raw}{path}")
    except (httpx.InvalidURL, ValueError):
        return None
    if url.scheme not in {"http", "https"} or not url.host or url.query or url.fragment:
        return None
    return str(url)


def classify_local_protocol_error(exc: httpx.LocalProtocolError) -> str:
    """Identify Authorization header errors only; don't mislabel other headers."""
    detail = str(exc).lower()
    if "authorization" in detail and "header" in detail:
        return "invalid_auth_header"
    return "local_protocol_error"

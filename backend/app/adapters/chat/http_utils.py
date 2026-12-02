from __future__ import annotations

import re

import httpx

# RFC 6750 bearer token characters. The key itself is never logged or returned.
_BEARER_TOKEN_RE = re.compile(r"^[A-Za-z0-9._~+/-]+=*$")


def normalize_bearer_token(value: str | None) -> str | None:
    """Trim accidental copy/paste wrappers and reject invalid HTTP header data."""
    token = (value or "").strip()
    if token[:7].lower() == "bearer ":
        token = token[7:].strip()
    if not _BEARER_TOKEN_RE.fullmatch(token):
        return None
    return token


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
    """Return a safe category without exposing the exception's possibly sensitive text."""
    detail = str(exc).lower()
    if "header" in detail:
        return "invalid_auth_header"
    return "local_protocol_error"

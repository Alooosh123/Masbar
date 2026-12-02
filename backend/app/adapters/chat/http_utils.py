from __future__ import annotations

import re

import httpx

_OUTER_QUOTES = {'"': '"', "'": "'", "“": "”", "‘": "’"}
_ENV_ASSIGNMENT_RE = re.compile(r"^(?:GEMINI_API_KEY|COHERE_API_KEY|OPENROUTER_API_KEY|API_KEY)\s*=\s*", re.IGNORECASE)
_BEARER_PREFIX_RE = re.compile(r"^Bearer\s*:?[ \t\r\n]+", re.IGNORECASE)


def _strip_outer_quotes(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] in _OUTER_QUOTES and value[-1] == _OUTER_QUOTES[value[0]]:
        return value[1:-1].strip()
    return value


def normalize_bearer_token(value: str | None) -> str | None:
    """Normalize common env-copy formats and reject only unsafe HTTP header bytes."""
    token = _strip_outer_quotes((value or "").strip())
    if not token:
        return None

    token = _ENV_ASSIGNMENT_RE.sub("", token, count=1).strip()
    token = _strip_outer_quotes(token)
    token = _BEARER_PREFIX_RE.sub("", token, count=1).strip()
    token = _strip_outer_quotes(token)

    # API keys are single opaque values. Remove copy/paste line wrapping and spaces.
    token = "".join(token.split())
    if not token:
        return None

    # HTTP header values must not contain control characters or non-ASCII bytes.
    # Do not over-restrict the provider's opaque key alphabet before it reaches
    # the provider: a syntactically valid header can receive a meaningful 401.
    if any(ord(char) < 0x21 or ord(char) > 0x7E for char in token):
        return None
    try:
        httpx.Headers({"Authorization": f"Bearer {token}"})
    except (httpx.LocalProtocolError, UnicodeEncodeError, ValueError):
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
    """Identify Authorization header errors only; don't mislabel unrelated headers."""
    detail = str(exc).lower()
    if "proxy-authorization" in detail:
        return "proxy_auth_header"
    if "authorization" in detail and "header" in detail:
        return "invalid_auth_header"
    return "local_protocol_error"

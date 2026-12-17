"""Narrow requests to anonymous sources. Never forward arbitrary targets or credentials."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from typing import Any, Dict, Optional
from urllib.parse import urlencode

from .discovery import PublicSourceError
from .free_state import retry_after
from .http_utils import HttpTransport, PRIVATE_TEXT, validate_public_url


def require(condition: Any, code: str = "public_identity_mismatch") -> None:
    if not condition:
        raise PublicSourceError(code, {
            "public_identity_mismatch": "The response did not verify the requested target.",
            "public_parse_failed": "The public response did not contain the expected fields.",
            "public_access_required": "This resource is not publicly available.",
            "public_stale": "The published update time is missing, stale or in the future.",
            "public_read_limited": "The source has limited anonymous requests.",
            "unsupported_filter": "This source does not support the selected action or filter.",
            "invalid_target": "Supply only the supported public identifier or a clean public link.",
            "empty_result": "The source returned no verified public records.",
        }.get(code, "Public source unavailable."))


def response(transport: HttpTransport, endpoint: str, params: Optional[dict] = None, *,
             payload: Optional[dict] = None, headers: Optional[Dict[str, str]] = None,
             distinguish_missing: bool = False) -> Any:
    url = endpoint + (("?" + urlencode(params)) if params else "")
    validate_public_url(url, enforce_allowlist=True)
    require(url.startswith("https://") and not PRIVATE_TEXT.search(url), "invalid_target")
    outgoing = {"Accept": "application/json", **(headers or {})}
    body = None
    if payload is not None:
        outgoing["Content-Type"] = "application/json"
        body = json.dumps(payload, separators=(",", ":")).encode()
    r = transport("GET" if body is None else "POST", url, outgoing, body, 18.0, False)
    if distinguish_missing and r.status == 404:
        raise PublicSourceError("public_profile_not_found", "No public profile was returned.")
    if r.status in (429, 999):
        raise PublicSourceError("public_read_limited", "Public source rate limited.", delay=retry_after(r.headers))
    if r.status in (301, 302, 303, 307, 308):
        dest = next((str(v) for k, v in r.headers.items() if k.lower() == "location"), "")
        if any(token in dest.casefold() for token in
               ("/login", "/signin", "/challenge", "/checkpoint", "/captcha", "/consent", "/auth/")):
            raise PublicSourceError("public_access_required", "The public source redirected to an access check.")
    if r.status in (401, 403, 451):
        raise PublicSourceError("public_access_required", "Anonymous access is unavailable.")
    if r.status == 422 and "timeout" in r.text()[:500].lower():
        raise PublicSourceError("public_timeout", "Public source timed out.")
    if r.status != 200:
        raise PublicSourceError("public_search_unavailable", f"Public source returned HTTP {r.status}.")
    return r


def load(transport: HttpTransport, endpoint: str, params: Optional[dict] = None, **kwargs: Any) -> dict:
    data = response(transport, endpoint, params, **kwargs).json()
    require(isinstance(data, dict), "public_parse_failed")
    if str(data.get("code")) in {"429", "-412", "-352", "-509"}:
        raise PublicSourceError("public_read_limited", "The source has limited anonymous requests.")
    return data


def apizero(transport: HttpTransport, route: str, fields: dict) -> dict:
    # Different endpoints use different business codes even for HTTP 200.
    require(route in {"hot-search", "content-extract", "douyin-user"}, "unsupported_filter")
    post = route == "hot-search"
    data = load(transport, "https://v1.apizero.cn/api/" + route,
                None if post else fields, payload=fields if post else None)
    require(str(data.get("code")) == ("200" if post else "0")
            and isinstance(data.get("data"), dict), "public_parse_failed")
    return data["data"]


def fresh(value: Any, *, hours: int = 6) -> str:
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        require(stamp.tzinfo is not None, "public_stale")
        age = (datetime.now(timezone.utc) - stamp).total_seconds()
    except (ValueError, OverflowError):
        raise PublicSourceError("public_stale", "The source did not provide an update time.") from None
    require(-300 <= age <= hours * 3600, "public_stale")
    return stamp.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")

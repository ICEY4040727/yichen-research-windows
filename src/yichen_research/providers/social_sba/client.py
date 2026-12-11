"""Zero-dependency HTTP client for SocialBatchAPI (OpenAPI v1.0.0).

Strictly reads credentials from explicit argument or ``SOCIALBATCH_API_KEY`` env var.
Never stores, logs, or prints secret tokens.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple


DEFAULT_BASE_URL = "https://socialbatchapi.com"
DEFAULT_USER_AGENT = "yichen-research-skill/0.1.0"


class SocialBatchError(RuntimeError):
    """Structured error returned by SocialBatchAPI or transport layer."""

    def __init__(
        self,
        message: str,
        status_code: Optional[int] = None,
        code: Optional[str] = None,
        payload: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.payload = payload or {}


# Callable signature for injectable HTTP transport in unit tests.
TransportFn = Callable[
    [str, str, Dict[str, str], Optional[bytes], float],
    Tuple[int, Dict[str, str], bytes],
]


def _default_transport(
    method: str,
    url: str,
    headers: Dict[str, str],
    body: Optional[bytes],
    timeout: float,
) -> Tuple[int, Dict[str, str], bytes]:
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, dict(resp.headers.items()), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers.items()) if exc.headers else {}, exc.read()
    except urllib.error.URLError as exc:
        raise SocialBatchError(f"Network error contacting SocialBatchAPI: {exc.reason}") from exc


class SocialBatchClient:
    """Thin REST client aligned with live SocialBatchAPI endpoints."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        timeout: float = 65.0,
        transport: Optional[TransportFn] = None,
    ) -> None:
        self.api_key = (api_key if api_key is not None else os.environ.get("SOCIALBATCH_API_KEY", "")).strip()
        raw_base = base_url or os.environ.get("SOCIALBATCH_BASE_URL") or DEFAULT_BASE_URL
        self.base_url = raw_base.rstrip("/")
        self.timeout = timeout
        self._transport = transport or _default_transport

    @property
    def has_api_key(self) -> bool:
        return bool(self.api_key)

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        json_body: Optional[Dict[str, Any]] = None,
        require_auth: bool = False,
        idempotency_key: Optional[str] = None,
    ) -> Tuple[int, Dict[str, Any]]:
        if require_auth and not self.api_key:
            raise SocialBatchError(
                "SOCIALBATCH_API_KEY is not set. Run a zero-cost `quote` or `preview` first, "
                "or get a free signup-bonus key at https://socialbatchapi.com/pricing",
                status_code=401,
                code="missing_api_key",
            )

        url = f"{self.base_url}{path}"
        if params:
            clean_params = {k: v for k, v in params.items() if v is not None}
            if clean_params:
                url = f"{url}?{urllib.parse.urlencode(clean_params)}"

        headers: Dict[str, str] = {
            "User-Agent": DEFAULT_USER_AGENT,
            "Accept": "application/json",
        }
        if self.api_key and require_auth:
            headers["Authorization"] = f"Bearer {self.api_key}"
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key

        body_bytes: Optional[bytes] = None
        if json_body is not None:
            headers["Content-Type"] = "application/json"
            body_bytes = json.dumps(json_body, ensure_ascii=False).encode("utf-8")

        status, _, raw_bytes = self._transport(method, url, headers, body_bytes, self.timeout)
        text = raw_bytes.decode("utf-8", errors="replace").strip()
        try:
            parsed: Dict[str, Any] = json.loads(text) if text else {}
        except json.JSONDecodeError:
            parsed = {"raw_text": text}

        if status >= 400:
            err_obj = parsed.get("detail") if isinstance(parsed.get("detail"), dict) else parsed
            if isinstance(err_obj.get("error"), dict):
                err_obj = err_obj["error"]
            code = err_obj.get("code") if isinstance(err_obj, dict) else None
            msg = (
                err_obj.get("message")
                if isinstance(err_obj, dict) and err_obj.get("message")
                else f"SocialBatchAPI returned HTTP {status}"
            )
            raise SocialBatchError(str(msg), status_code=status, code=code, payload=parsed)

        return status, parsed

    # ---- Public zero-cost endpoints (no API key required) ----

    def pricing(self) -> Dict[str, Any]:
        _, data = self._request("GET", "/v1/pricing", require_auth=False)
        return data

    def status(self) -> Dict[str, Any]:
        _, data = self._request("GET", "/v1/status", require_auth=False)
        return data

    def quote(
        self,
        action: str,
        *,
        urls: Optional[List[str]] = None,
        targets: Optional[List[str]] = None,
        queries: Optional[List[Dict[str, str]]] = None,
        include_transcript: Optional[bool] = None,
        include_posts: Optional[bool] = None,
        limit: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Call zero-cost POST /v1/quote.

        Matches live OpenAPI enum: ``action`` in ``{"post", "profile", "comments", "search"}``.
        """
        action_map = {
            "posts": "post",
            "post": "post",
            "profiles": "profile",
            "profile": "profile",
            "comments": "comments",
            "comment": "comments",
            "search": "search",
        }
        canonical_action = action_map.get(action.strip().lower())
        if not canonical_action:
            raise ValueError(f"Unsupported quote action: {action!r}")

        payload: Dict[str, Any] = {"action": canonical_action}
        if canonical_action == "search":
            if not queries:
                raise ValueError("quote(action='search') requires non-empty queries=[{platform, query}].")
            payload["queries"] = queries
        elif canonical_action == "profile":
            items = targets if targets is not None else urls
            if not items:
                raise ValueError("quote(action='profile') requires targets or urls.")
            payload["targets"] = items
        else:
            if not urls:
                raise ValueError(f"quote(action='{canonical_action}') requires urls.")
            payload["urls"] = urls

        if include_transcript is not None:
            payload["include_transcript"] = bool(include_transcript)
        if include_posts is not None:
            payload["include_posts"] = bool(include_posts)
        if limit is not None:
            payload["limit"] = int(limit)

        _, data = self._request("POST", "/v1/quote", json_body=payload, require_auth=False)
        return data

    # ---- Authenticated endpoints ----

    def account(self) -> Dict[str, Any]:
        _, data = self._request("GET", "/v1/account", require_auth=True)
        return data

    def posts(
        self,
        urls: List[str],
        *,
        include_transcript: bool = False,
        fields: Optional[List[str]] = None,
        wait: bool = True,
        timeout: int = 55,
        idempotency_key: Optional[str] = None,
    ) -> Tuple[int, Dict[str, Any]]:
        payload: Dict[str, Any] = {
            "urls": urls,
            "include_transcript": bool(include_transcript),
            "wait": bool(wait),
            "timeout": int(timeout),
            "format": "json",
        }
        if fields:
            payload["fields"] = fields
        return self._request(
            "POST",
            "/v1/posts",
            json_body=payload,
            require_auth=True,
            idempotency_key=idempotency_key or f"yrs-post-{uuid.uuid4().hex[:16]}",
        )

    def profiles(
        self,
        targets: List[str],
        *,
        include_posts: bool = True,
        limit: int = 20,
        fields: Optional[List[str]] = None,
        wait: bool = True,
        timeout: int = 55,
        idempotency_key: Optional[str] = None,
    ) -> Tuple[int, Dict[str, Any]]:
        payload: Dict[str, Any] = {
            "targets": targets,
            "include_posts": bool(include_posts),
            "limit": int(limit),
            "wait": bool(wait),
            "timeout": int(timeout),
            "format": "json",
        }
        if fields:
            payload["fields"] = fields
        return self._request(
            "POST",
            "/v1/profiles",
            json_body=payload,
            require_auth=True,
            idempotency_key=idempotency_key or f"yrs-prof-{uuid.uuid4().hex[:16]}",
        )

    def comments(
        self,
        urls: List[str],
        *,
        limit: int = 20,
        sort: str = "popular",
        fields: Optional[List[str]] = None,
        wait: bool = True,
        timeout: int = 55,
        idempotency_key: Optional[str] = None,
    ) -> Tuple[int, Dict[str, Any]]:
        payload: Dict[str, Any] = {
            "urls": urls,
            "limit": int(limit),
            "sort": sort,
            "wait": bool(wait),
            "timeout": int(timeout),
            "format": "json",
        }
        if fields:
            payload["fields"] = fields
        return self._request(
            "POST",
            "/v1/comments",
            json_body=payload,
            require_auth=True,
            idempotency_key=idempotency_key or f"yrs-comm-{uuid.uuid4().hex[:16]}",
        )

    def search(
        self,
        queries: List[Dict[str, str]],
        *,
        limit: int = 20,
        sort: str = "relevance",
        fields: Optional[List[str]] = None,
        wait: bool = True,
        timeout: int = 55,
        idempotency_key: Optional[str] = None,
    ) -> Tuple[int, Dict[str, Any]]:
        payload: Dict[str, Any] = {
            "queries": queries,
            "limit": int(limit),
            "sort": sort,
            "wait": bool(wait),
            "timeout": int(timeout),
            "format": "json",
        }
        if fields:
            payload["fields"] = fields
        return self._request(
            "POST",
            "/v1/search",
            json_body=payload,
            require_auth=True,
            idempotency_key=idempotency_key or f"yrs-srch-{uuid.uuid4().hex[:16]}",
        )

    def get_batch(
        self,
        batch_id: str,
        *,
        limit: int = 200,
        offset: int = 0,
        fields: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        params: Dict[str, Any] = {"format": "json", "limit": int(limit), "offset": int(offset)}
        if fields:
            params["fields"] = ",".join(fields)
        _, data = self._request("GET", f"/v1/batches/{batch_id}", params=params, require_auth=True)
        return data

    def get_job(self, job_id: str) -> Dict[str, Any]:
        _, data = self._request("GET", f"/v1/jobs/{job_id}", require_auth=True)
        return data

    def wait_for_batch(
        self,
        batch_id: str,
        *,
        poll_interval: float = 2.0,
        max_wait_sec: float = 120.0,
    ) -> Dict[str, Any]:
        """Poll GET /v1/batches/{batch_id} until completed/failed or timeout."""
        deadline = time.monotonic() + max_wait_sec
        last: Dict[str, Any] = {}
        while True:
            last = self.get_batch(batch_id)
            batch = last.get("batch") or {}
            state = str(batch.get("status") or "").lower()
            queued = int(batch.get("queued") or 0)
            processing = int(batch.get("processing") or 0)
            if state in {"completed", "failed", "partial"} or (queued == 0 and processing == 0 and state):
                return last
            if time.monotonic() >= deadline:
                return last
            time.sleep(max(0.2, poll_interval))

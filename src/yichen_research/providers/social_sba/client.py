"""Zero-dependency HTTP client for SocialBatchAPI (OpenAPI v1.0.0).

Strictly reads credentials from explicit argument or ``SOCIALBATCH_API_KEY`` env var.
Never stores, logs, or prints secret tokens.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple


from ... import __version__
from ..social_free.http_utils import MAX_HTTP_BYTES, redact_secrets, safe_url_for_log, validate_public_url


DEFAULT_BASE_URL = "https://socialbatchapi.com"
DEFAULT_USER_AGENT = f"yichen-research-skill/{__version__}"


class _NoAuthRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        return None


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
    opener = urllib.request.build_opener(_NoAuthRedirectHandler())
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read(MAX_HTTP_BYTES + 1)
            if len(raw) > MAX_HTTP_BYTES:
                raise SocialBatchError("Response exceeded size limit", status_code=502, code="response_too_large")
            return resp.status, dict(resp.headers.items()), raw
    except urllib.error.HTTPError as exc:
        raw = exc.read(MAX_HTTP_BYTES) if exc.fp else b""
        return exc.code, dict(exc.headers.items()) if exc.headers else {}, raw
    except urllib.error.URLError as exc:
        raise SocialBatchError(f"Network error contacting {safe_url_for_log(url)}: {redact_secrets(exc.reason)}") from exc


def valid_cursor(token: Any) -> bool:
    return isinstance(token, str) and re.fullmatch(r"pg_[0-9a-f]{32}", token) is not None


ARTICLE_PRODUCTS = ("content", "metrics", "comments")


def article_products(products):
    """Use CLI ordering for quotes, wire requests and local purchase identities."""
    if (not isinstance(products, (list, tuple)) or not products
            or any(p not in ARTICLE_PRODUCTS for p in products)):
        raise ValueError("Invalid WeChat product selection.")
    return [p for p in ARTICLE_PRODUCTS if p in products]


def projected_fields(fields):
    """A projection is a set of dot paths. Accept the REST comma-separated form."""
    if fields is None:
        return None
    if isinstance(fields, str):
        fields = fields.split(",")
    if not isinstance(fields, (list, tuple)) or not all(isinstance(f, str) for f in fields):
        raise ValueError("Fields must be a list of paths or a comma-separated string.")
    paths = {".".join(part.strip() for part in f.split(".") if part.strip()) for f in fields}
    return sorted(paths - {""}) or None


def order_sort(action, value):
    default = "popular" if action == "comments" else "relevance"
    if value is None:
        return default
    if not isinstance(value, str):
        raise ValueError("Invalid sort order.")
    return value.strip().lower() or default


def search_mode(value=None, sort=None) -> str:
    """Default content retains its historical wire format and journal identity."""
    if value in (None, "content", "posts"):
        return "posts"
    if value not in ("accounts", "collection", "trending") or order_sort("search", sort) != "relevance":
        raise SocialBatchError("Unsupported paid search type or sort.", code="unsupported_filter", status_code=400)
    return value


def _set_search(body: dict, queries: list, mode: str) -> None:
    if not queries or any(not isinstance(q, dict) or "search_type" in q for q in queries):
        raise ValueError("Pass queries=[{platform, query}] and one top-level search_type.")
    if mode == "trending" and any(q.get("query") != "hot" for q in queries):
        raise SocialBatchError("Trending requires query=hot.", code="unsupported_filter")
    body["queries"] = queries
    if mode != "posts":
        body["search_type"] = mode


def search_fields(fields):
    """A projection must still carry the server's settlement and scope metadata."""
    paths = projected_fields(fields)
    if paths:
        paths = sorted(set(paths) | {"platform", "query", "search_type", "count", "billing_basis", "billable_units"})
        if len(paths) > 64:
            raise ValueError("Search field selection exceeds the server limit including receipt fields.")
    return paths


def _set_products(payload: Dict[str, Any], products: Optional[List[str]]) -> None:
    if products is None:
        return
    products = article_products(products)
    if payload.get("include_transcript") or payload.get("include_posts") is False:
        raise ValueError("Invalid WeChat product selection.")
    if "targets" in payload:
        if (not 4 <= payload.get("limit", 20) <= 100
                or not all(re.fullmatch(r"wechat_mp:gh_[a-zA-Z0-9_-]{3,64}", t) for t in payload["targets"])):
            raise ValueError("Use wechat_mp:gh_... and --limit 4–100 with --products.")
    elif not payload.get("urls") or any(urllib.parse.urlsplit(u).hostname != "mp.weixin.qq.com" for u in payload["urls"]):
        raise ValueError("Only WeChat article links can use --products.")
    payload["products"] = products


def _set_page_options(payload: Dict[str, Any], history_only: bool, cursor: Optional[str]) -> None:
    if not history_only and cursor is None:
        return
    targets = payload.get("targets") or []
    if (not targets or not payload.get("include_posts", True) or not 1 <= payload.get("limit", 20) <= (100 if payload.get("products") else 50)
            or any(not isinstance(t, str) or not t.startswith("wechat_mp:") for t in targets)):
        raise ValueError("Use WeChat Official Account targets with posts and a limit from 1 to 50.")
    if history_only:
        if payload.get("limit", 20) > 30:
            raise ValueError("Use at most 30 directory entries, then continue with --cursor.")
        if not all(re.fullmatch(r"wechat_mp:gh_[a-zA-Z0-9_-]{3,64}", t) for t in targets):
            raise ValueError("--history-only requires wechat_mp:gh_... account IDs.")
        payload["history_only"] = True
    if cursor is not None:
        if len(targets) != 1 or not valid_cursor(cursor):
            raise ValueError("Use one WeChat account and its previous next_cursor.")
        payload["cursor"] = cursor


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
        self.guarded_orders = False
        self.timeout = timeout
        self._transport = transport or _default_transport

    @property
    def has_api_key(self) -> bool:
        return bool(self.api_key)

    def _check_origin(self, require_auth: bool) -> None:
        if require_auth and not self.api_key:
            raise SocialBatchError(
                "SOCIALBATCH_API_KEY is not set. Run a zero-cost `quote` or `preview` first, "
                "or get an API key at https://socialbatchapi.com/pricing",
                status_code=401,
                code="missing_api_key",
            )
        if not self.base_url.startswith("https://"):
            raise SocialBatchError("SocialBatchAPI base URL must use https://", status_code=400, code="insecure_base_url")
        if require_auth and self.api_key and self.base_url != DEFAULT_BASE_URL:
            raise SocialBatchError(
                "Refusing to send SOCIALBATCH_API_KEY to a non-official SocialBatchAPI origin.",
                status_code=400,
                code="untrusted_base_url",
            )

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
        self._check_origin(require_auth)
        try:
            validate_public_url(self.base_url, enforce_allowlist=True, check_dns=(self._transport is _default_transport))
        except Exception as exc:
            raise SocialBatchError(f"Blocked untrusted base URL: {redact_secrets(exc)}", status_code=400, code="untrusted_base_url") from exc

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

        try:
            status, response_headers, raw_bytes = self._transport(method, url, headers, body_bytes, self.timeout)
        except (OSError, http.client.HTTPException) as exc:
            raise SocialBatchError("Network read interrupted", code="read_interrupted") from exc
        text = raw_bytes.decode("utf-8", errors="replace").strip()
        if 300 <= status < 400:
            raise SocialBatchError(f"Unexpected redirect HTTP {status} from SocialBatchAPI", status_code=status, code="unexpected_redirect")
        try:
            parsed: Dict[str, Any] = json.loads(text) if text else {}
        except json.JSONDecodeError as exc:
            if status < 400:
                raise SocialBatchError("SocialBatchAPI returned non-JSON response", status_code=502, code="invalid_json") from exc
            parsed = {"raw_text": text[:200]}
        if not isinstance(parsed, dict):
            raise SocialBatchError("SocialBatchAPI returned invalid JSON payload", status_code=502, code="invalid_json")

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

        if idempotency_key:
            # Bind the signal to this POST only. A JSON field or a later poll cannot set it.
            parsed["_idempotent_replayed"] = any(
                name.lower() == "idempotent-replayed" and str(value).strip().lower() in {"1", "true", "yes"}
                for name, value in response_headers.items()
            )
        return status, parsed

    # ---- Public zero-cost endpoints (no API key required) ----

    def plan(self, body: Dict[str, Any], *, check_reuse: bool = False) -> Dict[str, Any]:
        if check_reuse:
            return self._request("POST", "/v1/plan", json_body=body, require_auth=True)[1]
        return self._request("POST", "/v1/plan", json_body=body)[1]

    def run_plan(self, body: Dict[str, Any]) -> Dict[str, Any]:
        # This protocol uses the server's plan quote and durable request ID.
        # A zero cap permits reuse only, never a new charge.
        cap = body.get("max_credits")
        budget = body.get("budget_credits")
        if (type(cap) is not int or cap < 0 or
                (budget is not None and (type(budget) is not int or budget <= 0 or cap > budget))):
            raise SocialBatchError("Plan execution requires an approved credit limit.", code="budget_required")
        if (not isinstance(body.get("plan_id"), str) or not re.fullmatch(r"[a-f0-9]{64}", body["plan_id"])
                or not isinstance(body.get("request_id"), str)
                or not re.fullmatch(r"[a-zA-Z0-9_.:-]{8,90}", body["request_id"])):
            raise SocialBatchError("Use a quoted plan ID and a stable request ID.", code="invalid_plan")
        return self._request("POST", "/v1/plan/run", json_body=body, require_auth=True)[1]

    def plan_status(self, run_id: str) -> Dict[str, Any]:
        return self._request("GET", f"/v1/plan/runs/{run_id}", require_auth=True)[1]

    def pricing(self) -> Dict[str, Any]:
        _, data = self._request("GET", "/v1/pricing", require_auth=False)
        return data

    def status(self) -> Dict[str, Any]:
        _, data = self._request("GET", "/v1/status", require_auth=False)
        caps = data.get("order_safety")
        self.guarded_orders = (isinstance(caps, dict) and type(caps.get("version")) is int and caps["version"] == 1
                               and caps.get("lookup") is True and caps.get("durable") is True)
        return data

    def quote(
        self,
        action: str,
        *,
        urls: Optional[List[str]] = None,
        targets: Optional[List[str]] = None,
        queries: Optional[List[Dict[str, str]]] = None,
        search_type: Optional[str] = None,
        include_transcript: Optional[bool] = None,
        transcript_budget_credits: Optional[int] = None,
        include_posts: Optional[bool] = None,
        products: Optional[List[str]] = None,
        history_only: bool = False,
        cursor: Optional[str] = None,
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
            _set_search(payload, queries, search_mode(search_type))
        elif search_type is not None:
            raise ValueError("Only search accepts search_type.")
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
        if transcript_budget_credits is not None:
            if (canonical_action != "post" or include_transcript is not True
                    or type(transcript_budget_credits) is not int or not 1 <= transcript_budget_credits <= 10**10):
                raise ValueError("Invalid per-video transcript budget.")
            payload["transcript_budget_credits"] = transcript_budget_credits
        if include_posts is not None:
            payload["include_posts"] = bool(include_posts)
        if limit is not None:
            payload["limit"] = int(limit)

        _set_products(payload, products)
        if history_only or cursor is not None:
            if canonical_action != "profile":
                raise ValueError("Only profile quotes accept history parameters.")
            _set_page_options(payload, history_only, cursor)
        _, data = self._request("POST", "/v1/quote", json_body=payload, require_auth=False)
        return data

    # ---- Authenticated endpoints ----

    def account(self) -> Dict[str, Any]:
        _, data = self._request("GET", "/v1/account", require_auth=True)
        return data

    @staticmethod
    def order_body(action: str, targets: list, options: dict) -> dict:
        """Construct the exact REST request once, before journal reservation."""
        key = {"post": "urls", "profile": "targets", "comments": "urls", "search": "queries"}[action]
        body = {key: targets, "wait": bool(options.get("wait", True)),
                "timeout": int(options.get("timeout", 55)), "format": "json"}
        if action == "post":
            body["include_transcript"] = bool(options.get("include_transcript"))
            if options.get("transcript_budget_credits") is not None:
                body["transcript_budget_credits"] = options["transcript_budget_credits"]
        else:
            body["limit"] = int(options.get("limit", 20))
            if action == "profile":
                body["include_posts"] = bool(options.get("include_posts", True))
            elif action == "search":
                mode = search_mode(options.get("search_type"), options.get("sort"))
                _set_search(body, targets, mode)
                if mode == "posts":
                    body["sort"] = order_sort(action, options.get("sort"))
            else:
                body["sort"] = order_sort(action, options.get("sort"))
        if action in ("profile", "post"):
            _set_products(body, options.get("products"))
        if action == "profile":
            _set_page_options(body, options.get("history_only", False), options.get("cursor"))
        fields = projected_fields(options.get("fields"))
        if body.get("search_type"):
            fields = search_fields(fields)
        if fields:
            body["fields"] = fields
        return body

    @staticmethod
    def request_hash(action: str, body: dict) -> str:
        data = json.dumps({"entry": "rest", "action": action, "body": body},
                          sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        return hashlib.sha256(data.encode()).hexdigest()

    def submit_order(self, action, body, key):
        """Legacy raw writes cannot prove a quote or reserve a durable receipt."""
        self._check_origin(True)
        raise SocialBatchError("Use SocialBatchProvider.fetch or .search with an approved max_credits budget.",
                               code="budget_required")

    def _submit_order(self, action, body, key):
        """For the provider only, after quote validation and journal reservation."""
        cap = body.get("max_credits" if body.get("order_safety") else "max_new_hold_credits")
        if type(cap) is not int or cap <= 0 or not key:
            raise SocialBatchError("Missing approved cap or submission key.", code="budget_required")
        path = {"post": "/v1/posts", "profile": "/v1/profiles",
                "comments": "/v1/comments", "search": "/v1/search"}[action]
        return self._request("POST", path, json_body=body, require_auth=True, idempotency_key=key)

    def close_unsubmitted(self, key, request_hash):
        return self._request("POST", "/v1/batches/close-unsubmitted", require_auth=True,
                             idempotency_key=key, json_body={"request_hash": request_hash})[1]

    def lookup_order(self, key):
        """Only this specific authenticated negative response can mean unseen."""
        try:
            return self._request("GET", "/v1/batches/by-idempotency", require_auth=True,
                                 idempotency_key=key)[1]
        except SocialBatchError as exc:
            if exc.status_code == 404 and exc.code == "idempotency_not_found":
                return None
            raise

    def posts(
        self,
        urls: List[str],
        *,
        products: Optional[List[str]] = None,
        include_transcript: bool = False,
        fields: Optional[List[str]] = None,
        wait: bool = True,
        timeout: int = 55,
        idempotency_key: Optional[str] = None,
    ) -> Tuple[int, Dict[str, Any]]:
        body = self.order_body("post", urls, locals())
        return self.submit_order("post", body, idempotency_key or f"yrs-post-{uuid.uuid4().hex[:16]}")

    def profiles(
        self,
        targets: List[str],
        *,
        include_posts: bool = True,
        products: Optional[List[str]] = None,
        history_only: bool = False,
        cursor: Optional[str] = None,
        limit: int = 20,
        fields: Optional[List[str]] = None,
        wait: bool = True,
        timeout: int = 55,
        idempotency_key: Optional[str] = None,
    ) -> Tuple[int, Dict[str, Any]]:
        body = self.order_body("profile", targets, locals())
        return self.submit_order("profile", body, idempotency_key or f"yrs-prof-{uuid.uuid4().hex[:16]}")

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
        body = self.order_body("comments", urls, locals())
        return self.submit_order("comments", body, idempotency_key or f"yrs-comm-{uuid.uuid4().hex[:16]}")

    def search(
        self,
        queries: List[Dict[str, str]],
        *,
        search_type: Optional[str] = None,
        limit: int = 20,
        sort: str = "relevance",
        fields: Optional[List[str]] = None,
        wait: bool = True,
        timeout: int = 55,
        idempotency_key: Optional[str] = None,
    ) -> Tuple[int, Dict[str, Any]]:
        body = self.order_body("search", queries, locals())
        return self.submit_order("search", body, idempotency_key or f"yrs-srch-{uuid.uuid4().hex[:16]}")

    def get_batch(
        self,
        batch_id: str,
        *,
        limit: int = 200,
        offset: int = 0,
        fields: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        if not re.fullmatch(r"[A-Za-z0-9_-]+", batch_id) or int(offset) < 0:
            raise ValueError("Invalid batch ID or offset.")
        params: Dict[str, Any] = {"format": "json", "limit": int(limit), "offset": int(offset)}
        if fields:
            params["fields"] = ",".join(fields)
        _, data = self._request("GET", f"/v1/batches/{batch_id}", params=params, require_auth=True)
        batch = data.get("batch", {})
        rows = data.get("items", [])
        if rows is None and isinstance(batch, dict) and str(batch.get("status")).lower() in {"queued", "processing"}:
            data["items"] = rows = []
        if (not isinstance(batch, dict) or not isinstance(rows, list) or
                not (batch.get("status") or rows or data.get("result")) or
                (batch.get("total") is not None and not str(batch["total"]).isdecimal())):
            raise SocialBatchError("Invalid batch response.", code="invalid_batch")
        if batch.get("id", batch_id) != batch_id or data.get("batch_id", batch_id) != batch_id:
            raise SocialBatchError("Unexpected batch in response.", code="unexpected_batch")
        return data

    def get_all_batch_items(
        self,
        initial_payload: Dict[str, Any],
        *,
        batch_id: Optional[str] = None,
        page_size: int = 200,
        start_offset: int = 0,
    ) -> Dict[str, Any]:
        """Keep every unique job, even when a later page is unreadable."""
        batch = initial_payload.get("batch") or {}
        bid = batch_id or batch.get("id") or initial_payload.get("batch_id")
        rows = initial_payload.get("items") or []
        total = int(batch.get("total") or (start_offset + len(rows)))
        if not bid or str(batch.get("status")).lower() in {"queued", "processing"}:
            return initial_payload
        merged: List[Any] = []
        seen = set()
        out = dict(initial_payload, items=merged)
        offset = start_offset

        def interrupted(reason: str) -> Dict[str, Any]:
            out["_pagination_interrupted_offset"] = start_offset + len(merged)
            out["_pagination_error"] = redact_secrets(reason)
            return out

        while True:
            previous = len(merged)
            for job in rows:
                if not isinstance(job, dict):
                    continue
                jid = job.get("id")
                if jid is not None:
                    if str(jid) in seen:
                        continue
                    seen.add(str(jid))
                merged.append(job)
            offset += len(rows)
            if start_offset + len(merged) >= total:
                return out
            if offset >= total or len(merged) == previous:
                return interrupted(f"Incomplete batch: expected {total} jobs, stopped after {start_offset + len(merged)}")
            try:
                page = self.get_batch(str(bid), limit=page_size, offset=offset)
            except SocialBatchError as exc:
                return interrupted(str(exc))
            if batch.get("action") == "search":
                later = page.get("batch") or {}
                if (later.get("action") != "search" or later.get("scope") != batch.get("scope")
                        or page.get("offset", offset) != offset or later.get("total", total) != total):
                    return interrupted("Search scope or page changed during batch read.")
            rows = page.get("items") or []

    def wait_for_batch(
        self,
        batch_id: str,
        *,
        poll_interval: float = 2.0,
        max_wait_sec: float = 120.0,
        initial: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Poll GET /v1/batches/{batch_id} until completed/failed or timeout."""
        deadline = time.monotonic() + max_wait_sec
        last = initial or {}
        while True:
            try:
                current = self.get_batch(batch_id)
            except SocialBatchError as exc:
                return dict(last, batch_id=batch_id, _poll_interrupted=redact_secrets(exc))
            batch = current.get("batch") or {}
            state = str(batch.get("status") or "").lower()
            # A status-only poll must not discard rows already delivered in this batch.
            if not current.get("items") and last.get("items") and (
                    state in {"queued", "processing"} or batch.get("queued") or batch.get("processing")):
                current = dict(current, items=last["items"])
            last = dict(current, batch_id=batch_id)
            if state in {"completed", "failed", "cancelled", "canceled", "partial"} and not (
                batch.get("queued") or batch.get("processing")
            ):
                return last
            if time.monotonic() >= deadline:
                return dict(last, _poll_interrupted="Polling deadline reached")
            time.sleep(max(0.2, poll_interval))

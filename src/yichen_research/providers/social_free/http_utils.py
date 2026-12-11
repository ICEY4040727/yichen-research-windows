"""Zero-dependency HTTP, SSR extraction, anti-SSRF validation, and optional yt-dlp helpers.

All network calls go through an injectable ``HttpTransport`` so 100% of unit tests
run deterministically offline while production uses pure Python stdlib ``urllib``.
"""

from __future__ import annotations

import gzip
import html as html_lib
import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import urllib.error
import urllib.parse
import urllib.request
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple


DEFAULT_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
MOBILE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_6 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.6 Mobile/15E148 Safari/604.1"
)


@dataclass
class HttpResponse:
    status: int
    url: str
    headers: Dict[str, str]
    body: bytes

    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")

    def json(self) -> Any:
        return json.loads(self.text())


HttpTransport = Callable[
    [str, str, Dict[str, str], Optional[bytes], float, bool],
    HttpResponse,
]
CmdRunner = Callable[[List[str], float], Tuple[int, str, str]]


def validate_public_url(url: str) -> str:
    """Reject non-HTTP(S) schemes and obvious local/private hosts (anti-SSRF guard)."""
    raw = (url or "").strip()
    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme not in {"http", "https"}:
        raise ValueError(f"Only public http/https URLs are allowed: {url!r}")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError(f"URL is missing a hostname: {url!r}")
    if host in {"localhost", "localhost.localdomain"} or host.endswith((".local", ".internal")):
        raise ValueError(f"Blocked non-public host: {host!r}")
    try:
        ip = ipaddress.ip_address(host)
        if not ip.is_global:
            raise ValueError(f"Blocked non-public IP address: {host!r}")
    except ValueError as exc:
        if "Blocked non-public" in str(exc):
            raise
        # Domain name: verify it does not look like bare integer IPv4
        if host.isdigit():
            raise ValueError(f"Blocked numeric host: {host!r}")
    return raw


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        return None


def _decompress_body(raw: bytes, headers: Dict[str, str]) -> bytes:
    enc = ""
    for k, v in headers.items():
        if k.lower() == "content-encoding":
            enc = v.lower().strip()
            break
    if not raw or not enc:
        return raw
    try:
        if "gzip" in enc:
            return gzip.decompress(raw)
        if "deflate" in enc:
            try:
                return zlib.decompress(raw)
            except zlib.error:
                return zlib.decompress(raw, -zlib.MAX_WBITS)
    except Exception:
        return raw
    return raw


def default_http_transport(
    method: str,
    url: str,
    headers: Dict[str, str],
    body: Optional[bytes],
    timeout: float,
    follow_redirects: bool = True,
) -> HttpResponse:
    """Pure stdlib HTTP transport with gzip/deflate decoding and redirect control."""
    safe_url = validate_public_url(url)
    merged_headers = {
        "User-Agent": DEFAULT_UA,
        "Accept-Encoding": "gzip, deflate",
    }
    merged_headers.update(headers)
    req = urllib.request.Request(safe_url, data=body, headers=merged_headers, method=method.upper())
    opener = urllib.request.build_opener() if follow_redirects else urllib.request.build_opener(_NoRedirectHandler())
    try:
        with opener.open(req, timeout=timeout) as resp:
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            raw = _decompress_body(resp.read(), resp_headers)
            return HttpResponse(status=int(resp.status), url=resp.geturl(), headers=resp_headers, body=raw)
    except urllib.error.HTTPError as exc:
        resp_headers = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
        try:
            raw = _decompress_body(exc.read(), resp_headers)
        except Exception:
            raw = b""
        return HttpResponse(status=int(exc.code), url=str(exc.geturl() or safe_url), headers=resp_headers, body=raw)
    except (urllib.error.URLError, socket.timeout, TimeoutError, OSError) as exc:
        raise RuntimeError(f"Network error calling {safe_url}: {exc}") from exc


def default_cmd_runner(argv: List[str], timeout: float = 25.0) -> Tuple[int, str, str]:
    """Run a bounded subprocess with array argv (never shell=True)."""
    proc = subprocess.run(
        argv,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    return proc.returncode, proc.stdout, proc.stderr


def resolve_binary(name: str) -> str:
    """Resolve an executable in PATH or common user bin dirs (~/.local/bin, ~/.npm-global/bin, /opt/homebrew/bin)."""
    found = shutil.which(name)
    if found:
        return found
    home = Path.home()
    for candidate in (
        home / ".local" / "bin" / name,
        home / ".npm-global" / "bin" / name,
        Path("/opt/homebrew/bin") / name,
    ):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return ""


def has_binary(name: str) -> bool:
    return bool(resolve_binary(name))


def run_ytdlp_json(
    target: str,
    *,
    cmd_runner: CmdRunner = default_cmd_runner,
    extra_args: Optional[List[str]] = None,
    timeout: float = 30.0,
) -> Optional[Dict[str, Any]]:
    """Invoke local yt-dlp safely (--ignore-config --no-cookies --dump-single-json)."""
    if cmd_runner is default_cmd_runner:
        yt_bin = resolve_binary("yt-dlp")
        if not yt_bin:
            return None
    else:
        yt_bin = "yt-dlp"
    argv = [
        yt_bin,
        "--ignore-config",
        "--no-cookies",
        "--skip-download",
        "--dump-single-json",
        "--no-warnings",
    ]
    if extra_args:
        argv.extend(extra_args)
    argv.extend(["--", target])
    rc, stdout, _stderr = cmd_runner(argv, timeout)
    if rc != 0 or not stdout.strip():
        return None
    try:
        return json.loads(stdout)
    except ValueError:
        return None


# ---------- Lightweight HTML / SSR / JSON-LD extraction helpers ----------

_SCRIPT_JSON_LD_RE = re.compile(
    r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
    re.IGNORECASE | re.DOTALL,
)
_META_TAG_RE = re.compile(r"<meta\s+([^>]+?)/?>", re.IGNORECASE | re.DOTALL)
_ATTR_RE = re.compile(r'([a-zA-Z0-9_:-]+)\s*=\s*(?:"([^"]*)"|\'([^\']*)\')')
_HTML_TAG_RE = re.compile(r"<[^>]+>")


def strip_html(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    text = re.sub(r"<(?:br|/p|/div|/li)\s*/?>", "\n", raw, flags=re.IGNORECASE)
    text = _HTML_TAG_RE.sub("", text)
    text = html_lib.unescape(text)
    return text.strip() or None


def extract_meta_tags(page_html: str) -> Dict[str, str]:
    """Extract OpenGraph / standard <meta property/name=... content=...> pairs."""
    out: Dict[str, str] = {}
    for match in _META_TAG_RE.finditer(page_html):
        attrs: Dict[str, str] = {}
        for k, v1, v2 in _ATTR_RE.findall(match.group(1)):
            attrs[k.lower()] = html_lib.unescape(v1 if v1 != "" else v2)
        key = attrs.get("property") or attrs.get("name")
        val = attrs.get("content")
        if key and val is not None:
            out[key.lower()] = val
    return out


def extract_json_ld(page_html: str) -> List[Any]:
    """Extract all valid JSON-LD payloads embedded in an HTML document."""
    results: List[Any] = []
    for match in _SCRIPT_JSON_LD_RE.finditer(page_html):
        raw = match.group(1).strip()
        if not raw:
            continue
        try:
            results.append(json.loads(raw))
        except ValueError:
            continue
    return results


def extract_assigned_json(page_html: str, marker: str) -> Optional[Any]:
    """Extract a balanced JSON object assigned after ``marker`` (e.g. ``window.__INITIAL_STATE__=``)."""
    idx = page_html.find(marker)
    if idx < 0:
        return None
    start = page_html.find("{", idx + len(marker))
    if start < 0:
        return None
    depth = 0
    in_str = False
    escape = False
    end = -1
    for i in range(start, len(page_html)):
        ch = page_html[i]
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                end = i + 1
                break
    if end <= start:
        return None
    snippet = page_html[start:end]
    # Handle JS literals common in Vue/Pinia __INITIAL_STATE__ (undefined, new Set([...]), new Map([...]))
    snippet = re.sub(r"\bnew\s+(?:Set|Map)\s*\(\s*(\[[^\]]*\])\s*\)", r"\1", snippet)
    snippet = re.sub(r"\bnew\s+(?:Set|Map)\s*\(\s*\)", "[]", snippet)
    snippet = re.sub(r":\s*undefined\b", ": null", snippet)
    snippet = re.sub(r"(?<=[\[,])\s*undefined\b", " null", snippet)
    try:
        return json.loads(snippet)
    except ValueError:
        return None


def extract_script_by_id(page_html: str, script_id: str) -> Optional[Any]:
    """Extract JSON from <script id="...">...</script>."""
    pattern = re.compile(
        rf'<script[^>]+id=["\']{re.escape(script_id)}["\'][^>]*>(.*?)</script>',
        re.IGNORECASE | re.DOTALL,
    )
    match = pattern.search(page_html)
    if not match:
        return None
    try:
        return json.loads(match.group(1).strip())
    except ValueError:
        return None


def extract_data_sjs_blocks(page_html: str) -> List[Any]:
    """Extract Meta/IG/Threads/FB <script type="application/json" data-sjs> JSON blobs."""
    pattern = re.compile(
        r'<script[^>]+type=["\']application/json["\'][^>]*>(.*?)</script>',
        re.IGNORECASE | re.DOTALL,
    )
    blocks: List[Any] = []
    for match in pattern.finditer(page_html):
        raw = match.group(1).strip()
        if not raw or not raw.startswith("{"):
            continue
        try:
            blocks.append(json.loads(raw))
        except ValueError:
            continue
    return blocks


def deep_find_dicts(obj: Any, predicate: Callable[[Dict[str, Any]], bool], max_hits: int = 20) -> List[Dict[str, Any]]:
    """Iteratively traverse nested JSON structures and return dicts matching predicate."""
    hits: List[Dict[str, Any]] = []
    stack: List[Any] = [obj]
    while stack and len(hits) < max_hits:
        cur = stack.pop()
        if isinstance(cur, dict):
            if predicate(cur):
                hits.append(cur)
                if len(hits) >= max_hits:
                    break
            for val in cur.values():
                if isinstance(val, (dict, list)):
                    stack.append(val)
        elif isinstance(cur, list):
            for val in reversed(cur):
                if isinstance(val, (dict, list)):
                    stack.append(val)
    return hits

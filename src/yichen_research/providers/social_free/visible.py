"""Opt-in public text from visible page elements. No ambient browser use on anonymous reads."""
from __future__ import annotations

import json
import re
import subprocess
from urllib.parse import urlsplit

from ...core.interface import NormalizedItem
from .discovery import PublicSourceError
from .http_utils import CmdRunner, PRIVATE_TEXT, default_cmd_runner, resolve_binary
from .public_data import require
from .quality import visible_body
from .recovery import Result


# The expression is constant. Neither search text nor a page-provided selector is executable.
_VISIBLE = r"""(() => {
  const origin = location.origin, path = location.pathname.replace(/\/$/, "");
  const label = document.title + " " + (document.body?.innerText || "").slice(0, 650);
  const blocked = /安全验证|拖动滑块|完成验证|访问验证|人机验证|captcha|security verification|访问异常|请先登录|登录后|扫码登录|登录即|登录抖音|暂无权限|页面不存在|网络繁忙|请打开.*app|404 Not Found|内容已失效|视频已删除|作品不存在|内容不存在|访问频繁|访问受限/i.test(label);
  if (blocked || document.querySelector('[role="dialog"] input[type="password"]')) return {blocked:true};
  const visible = el => el && el.getBoundingClientRect().height > 0 &&
    el.getBoundingClientRect().width > 0 && getComputedStyle(el).visibility === 'visible';
  const first = (sel, root=document) => [...root.querySelectorAll(sel)].find(visible);
  const text = el => visible(el) ? (el.innerText || '').trim().slice(0, 30000) : '';
  let title = '', body = '', id = path.split('/').pop();
  if (location.hostname === 'www.zhihu.com' && path.startsWith('/people/')) {
    if (first('[role="dialog"], input[type="password"], .Modal, .SignFlow')) return {blocked:true};
    const name = text(first('.ProfileHeader-name, .OrgHeader-name, .UserHeader-name, [class*="ProfileHeader-name"]'));
    const headline = text(first('.ProfileHeader-headline, .OrgHeader-headline, [class*="ProfileHeader-headline"]'));
    return {origin, path, id, page_kind:'profile', title:name, title_matches:!!name && document.title.includes(name),
      body:headline.slice(0, 600), blocked:false};
  }
  if (location.hostname === 'zhuanlan.zhihu.com') {
    title = text(first('h1'));
    body = text(first('article .RichText, .Post-RichTextContainer .RichText, .Post-RichTextContainer'));
  } else if (location.hostname === 'www.zhihu.com') {
    title = text(first('h1'));
    const roots = [...document.querySelectorAll('.AnswerItem')].filter(visible);
    const answer = roots.find(el => [...el.querySelectorAll('a[href]')].some(a =>
      a.origin === origin && a.pathname.replace(/\/$/, '') === path));
    if (!answer) return {blocked:false, origin, path};
    body = text(first('.RichText', answer));
  } else if (location.hostname === 'www.rednote.com' || location.hostname === 'www.xiaohongshu.com') {
    title = text(first('#detail-title'));
    body = text(first('#detail-desc'));
  } else if (location.hostname === 'www.douyin.com') {
    title = text(first('h1'));
    if (!document.querySelector('video') || title.length < 5 ||
        !document.title.includes(title.slice(0, 6))) title = '';
  }
  return {origin, path, id, title:title.slice(0, 600), body, blocked:false};
})()"""

_PATTERNS = {
    "zhihu": r"https://(?:zhuanlan\.zhihu\.com/p/|www\.zhihu\.com/question/[0-9]+/answer/)([0-9]{4,24})/?",
    "xiaohongshu": (r"https://(?:www\.rednote\.com/(?:zh/|en/)?discovery/item/"
                    r"|www\.xiaohongshu\.com/(?:explore|discovery/item)/)([a-f0-9]{24})/?"),
    "douyin": r"https://www\.douyin\.com/video/([0-9]{17,22})/?",
}


def supported(platform: str, url: str) -> bool:
    return bool(platform in _PATTERNS and re.fullmatch(_PATTERNS[platform], url))


def profile_url(target: str) -> str:
    match = re.fullmatch(r"(?:https://www\.zhihu\.com/people/|@)?([A-Za-z0-9_-]{1,80})/?", target)
    return "https://www.zhihu.com/people/" + match[1] if match else ""


def read(platform: str, url: str, runner: CmdRunner, *, profile: bool = False) -> Result:
    if profile:
        require(platform == "zhihu" and url and profile_url(url) == url, "invalid_target")
    else:
        require(supported(platform, url), "invalid_target")
    binary = resolve_binary("ego-flow") if runner is default_cmd_runner else "ego-flow"
    if not binary:
        raise PublicSourceError("browser_unavailable", "Optional ego-flow is unavailable.")
    try:
        rc, stdout, _ = runner([binary, "fetch", "--url", url, "--mode", "eval",
                                "--expr", _VISIBLE, "--wait-ms", "4200", "--json"], 85)
        envelope = json.loads(stdout) if rc == 0 and len(stdout) < 180000 else {}
    except (OSError, ValueError, subprocess.TimeoutExpired):
        envelope = {}
    if not isinstance(envelope, dict) or not envelope.get("ok") or not envelope.get("space_closed"):
        raise PublicSourceError("browser_unavailable", "The optional page read did not finish.")
    data = envelope.get("data") or {}
    if not isinstance(data, dict) or data.get("blocked") is not False:
        raise PublicSourceError("browser_gate", "Public page unavailable or a user verification is required.")
    p = urlsplit(url)
    path = p.path.rstrip("/")
    key = path.rsplit("/", 1)[1]
    require(data.get("origin") == "https://" + p.netloc and data.get("path") == path and data.get("id") == key)
    title, text = visible_body(data.get("title")), visible_body(data.get("body"))
    require(not PRIVATE_TEXT.search((title or "") + " " + (text or "")), "public_parse_failed")
    if profile:
        require(data.get("page_kind") == "profile" and data.get("title_matches") is True and title and len(title) <= 150)
        item = NormalizedItem("social", "social_free", platform, "profile", url, item_id=key,
                              title=title, text=text, author_name=title, author_handle=key,
                              extra={"content_scope": "visible_profile", "public_source": "ego"})
        return [item], {}, {"backend": "visible_profile", "warnings": ["browser_context", "metadata_only"]}
    require(title if platform == "douyin" else text and len(text) >= 12, "empty_result")
    item = NormalizedItem("social", "social_free", platform, "post", url, item_id=key, title=title,
                          text=text, extra={"content_scope": "visible_text" if text else "title",
                                            "public_source": "ego"})
    return [item], {}, {"backend": "visible_page", "warnings": ["browser_context"] + ([] if text else ["title_only"])}

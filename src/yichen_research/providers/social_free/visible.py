"""Opt-in public text from visible page elements. No ambient browser use on anonymous reads."""
from __future__ import annotations

import json
import re
import subprocess
from urllib.parse import urlsplit

from ...core.interface import ACCESS_PROMPT, ACCESS_REQUIRED, NormalizedItem
from ...core.normalize import extract_metrics, normalize_timestamp
from . import frame_text, local_speech
from .discovery import PublicSourceError
from .http_utils import CmdRunner, PRIVATE_TEXT, default_cmd_runner, resolve_binary
from .public_data import require
from .quality import visible_body, without_links
from .recovery import Result


# Only an ASCII video ID may be bound to the optional sampling step. No page code or free-form input.
_VISIBLE = r"""(() => {
  const origin = location.origin, path = location.pathname.replace(/\/$/, "");
  if (location.search || location.hash) return {blocked:true};
  const gated = () => {
    const bodyText = document.body?.innerText || "";
    const label = document.title + " " + bodyText.slice(0, 1000);
    const compactGate = s => s.normalize("NFKC").replace(/[^a-z0-9\u3400-\u9fff]/gi, "");
    if (/__ACCESS_REQUIRED__/i.test(compactGate(bodyText)) ||
        /__ACCESS_PROMPT__/i.test(compactGate(label)) ||
        /^(?:安全(?:检查|檢查)|身份(?:验证|驗證))$/m.test(bodyText)) return true;
    if (/请(?:先)?登录(?:或注册)?(?:以|后|再|继续|查看|浏览|访问)|验证后继续|请完成安全检查|请先登录|sign in to continue/i.test(bodyText)) return true;
    return /安全验证|拖动滑块|完成验证|访问验证|人机验证|captcha|security verification|log in to|sign in to|访问异常|请(?:先)?登录(?:以|后|再|继续|查看|浏览|访问)|请先登录|验证后继续|请完成安全检查|登录后|扫码登录|登录即|登录抖音|暂无权限|页面不存在|网络繁忙|请打开.*app|404 Not Found|内容已失效|视频已删除|作品不存在|内容不存在|访问频繁|访问受限/i.test(label) ||
           !!document.querySelector('[role="dialog"] input[type="password"]');
  };
  if (gated()) return {blocked:true};
  const visible = el => el && el.getBoundingClientRect().height > 0 &&
    el.getBoundingClientRect().width > 0 && getComputedStyle(el).visibility === 'visible' &&
    getComputedStyle(el).opacity !== '0';
  const all = (sel, root=document) => [...root.querySelectorAll(sel)].filter(visible);
  const first = (sel, root=document) => all(sel,root)[0];
  const only = (sel, root=document) => {
    const els = all(sel,root);
    return els.length === 1 ? els[0] : null;
  };
  const text = el => visible(el) ? (el.innerText || '').trim().slice(0, 30000) : '';
  if (all('[role="dialog"]').some(el =>
      /登录|验证|安全检查|扫码|log in|sign in|captcha|verification/i.test(text(el)))) return {blocked:true};
  let title = '', body = '', id = path.split('/').pop();
  if (location.hostname === 'www.douyin.com' && path.startsWith('/user/')) {
    if (first('[role="dialog"], input[type="password"], .Modal, .SignFlow')) return {blocked:true};
    const detail = only('[data-e2e="user-detail"]');
    const info = detail && only('[data-e2e="user-info"]',detail);
    const name = info && text(only('h1',info));
    const counts = [];
    const compact = s => s.normalize('NFKC').replace(/\s+/g,'');
    const title_matches = !!name && compact(document.title) === compact(name+'的抖音 - 抖音');
    if (title_matches) {
      for (const [selector, label] of [['follow','关注'], ['fans','粉丝'], ['like','获赞']]) {
        const node = only('[data-e2e="user-info-'+selector+'"]',info);
        const fields = node ? [...node.children].filter(visible).map(text) : [];
        if (fields.length === 2 && fields[0] === label &&
            compact(text(node)) === compact(fields.join(''))) counts.push({label, value:fields[1]});
      }
    }
    return {origin, path, id, page_kind:'profile', blocked:false, title:name, title_matches, counts};
  }
  if (location.hostname === 'www.zhihu.com' && path.startsWith('/people/')) {
    if (first('[role="dialog"], input[type="password"], .Modal, .SignFlow')) return {blocked:true};
    const name = text(only('.ProfileHeader-name, .OrgHeader-name, .UserHeader-name, [class*="ProfileHeader-name"]'));
    const headline = text(first('.ProfileHeader-headline, .OrgHeader-headline, [class*="ProfileHeader-headline"]'));
    const counts = [];
    for (const a of document.querySelectorAll('.NumberBoard a[href]')) {
      if (!visible(a) || a.origin !== origin) continue;
      const href = a.pathname.replace(/\/$/, '');
      const label = text(first('.NumberBoard-itemName', a));
      const value = text(first('.NumberBoard-itemValue', a));
      if ((label === '关注者' && href === path + '/followers') ||
          (label === '关注了' && href === path + '/following')) counts.push({path:href, value});
    }
    return {origin, path, id, counts, page_kind:'profile', title:name, title_matches:!!name && document.title.includes(name),
      body:headline.slice(0, 600), blocked:false};
  }
  if (location.hostname === 'zhuanlan.zhihu.com') {
    title = text(first('h1'));
    const content = only('.Post-RichTextContainer') || only('article .RichText');
    body = text(content);
  } else if (location.hostname === 'www.zhihu.com') {
    title = text(first('h1'));
    const roots = [...document.querySelectorAll('.AnswerItem')].filter(visible);
    const answers = roots.filter(el => [...el.querySelectorAll('.ContentItem-time a[href], a.ContentItem-time[href]')]
      .some(a => visible(a) && !a.closest('.RichText') && a.origin === origin &&
                 a.pathname.replace(/\/$/, '') === path));
    if (answers.length !== 1) return {blocked:false, origin, path};
    body = text(only('.RichText', answers[0]));
  } else if (location.hostname === 'www.rednote.com' || location.hostname === 'www.xiaohongshu.com') {
    title = text(only('#detail-title'));
    body = text(only('#detail-desc'));
  } else if (location.hostname === 'www.douyin.com') {
    const detail = only('[data-e2e="video-detail"]');
    const info = detail && only('[data-e2e="detail-video-info"]', detail);
    const player = detail && only('[data-e2e="player-container"]', detail);
    title = info ? text(only('h1', info)) : '';
    const videos = player ? [...player.querySelectorAll('video')].filter(visible) : [];
    const compact = s => s.normalize('NFKC').replace(/\s/g,'');
    if (videos.length !== 1 || title.length < 5 ||
        compact(document.title.replace(/\s*-\s*抖音$/, '')) !== compact(title)) title = '';
    if (title) {
      const v = videos[0];
      const time = text(first('[data-e2e="detail-video-publish-time"]', info))
        .match(/^发布时间[：:]\s*(\d{4}-\d\d-\d\d \d\d:\d\d)$/);
      const clock = text(player).match(/\d{1,2}:\d{2}\s*\/\s*(\d{1,2}):([0-5]\d)/);
      if (clock && time && Number.isFinite(v.duration)) {
        const media = {duration:v.duration, width:v.videoWidth, height:v.videoHeight, ready:v.readyState,
          time:time[1], seconds:Number(clock[1])*60 + Number(clock[2])};
        return {origin, path, id, title:title.slice(0, 600), media, blocked:false};
      }
    }
  }
  return {origin, path, id, title:title.slice(0, 600), body, blocked:false};
})()""".replace("__ACCESS_PROMPT__", ACCESS_PROMPT).replace("__ACCESS_REQUIRED__", ACCESS_REQUIRED)

_PATTERNS = {
    "zhihu": r"https://(?:zhuanlan\.zhihu\.com/p/|www\.zhihu\.com/question/[0-9]+/answer/)([0-9]{4,24})/?",
    "xiaohongshu": (r"https://(?:www\.rednote\.com/(?:zh/|en/)?discovery/item/"
                    r"|www\.xiaohongshu\.com/(?:explore|discovery/item)/)([a-f0-9]{24})/?"),
    "douyin": r"https://www\.douyin\.com/video/([0-9]{17,22})/?",
}


def _counts(data: dict, path: str) -> tuple:
    records = data.get("counts")
    values = {}
    if path.startswith("/user/"):
        key, labels = "label", {"followers": "粉丝", "following": "关注", "likes": "获赞"}
    else:
        key, labels = "path", {f: path + "/" + f for f in ("followers", "following")}
    for field, label in labels.items():
        rows = [q.get("value") for q in records if isinstance(q, dict)
                and q.get(key) == label] if isinstance(records, list) else []
        if len(rows) == 1 and isinstance(rows[0], str) and re.fullmatch(
                r"(?:[0-9]{1,12}|[0-9]{1,3}(?:,[0-9]{3}){1,3})(?:\.[0-9]+)?[万亿KkMm]?\+?", rows[0]):
            values[field] = rows[0].replace(",", "")
    return extract_metrics(values)


def _media(data: dict) -> dict:
    media = data.get("media")
    if not isinstance(media, dict):
        return {}
    duration, seconds = media.get("duration"), media.get("seconds")
    if not (type(duration) in (int, float) and 0 < duration <= 86400
            and type(seconds) is int and abs(seconds - duration) <= 1.5
            and type(media.get("ready")) is int and 2 <= media["ready"] <= 4
            and all(type(media.get(k)) is int and 0 < media[k] < 20000 for k in ("width", "height"))):
        return {}
    time = media.get("time")
    if not isinstance(time, str) or not re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d", time):
        return {}
    stamp = normalize_timestamp(time.replace(" ", "T") + ":00+08:00")
    if not stamp:
        return {}
    return {"duration": round(duration, 3), "video_width": media["width"], "video_height": media["height"],
            "publication_time_displayed": time, "frame_loaded": True}


def supported(platform: str, url: str) -> bool:
    return bool(platform in _PATTERNS and re.fullmatch(_PATTERNS[platform], url))


def profile_url(target: str, platform: str = "zhihu") -> str:
    if platform == "douyin":
        match = re.fullmatch(r"(?:https://www\.douyin\.com/user/)?(MS4[A-Za-z0-9_-]{20,140})/?", target)
        return "https://www.douyin.com/user/" + match[1] if match else ""
    if platform != "zhihu":
        return ""
    match = re.fullmatch(r"(?:https://www\.zhihu\.com/people/|@)?([A-Za-z0-9_-]{1,80})/?", target)
    return "https://www.zhihu.com/people/" + match[1] if match else ""


def read(platform: str, url: str, runner: CmdRunner, *, profile: bool = False, transcribe: bool = False) -> Result:
    if profile:
        require(url and profile_url(url, platform) == url, "invalid_target")
    else:
        require(supported(platform, url), "invalid_target")
    binary = resolve_binary("ego-flow") if runner is default_cmd_runner else "ego-flow"
    if not binary:
        raise PublicSourceError("browser_unavailable", "Optional ego-flow is unavailable.")
    player = not profile and platform == "douyin" and runner is default_cmd_runner
    runtime = local_speech.runtime() if player and transcribe else None
    sample = player and not runtime and frame_text.supported()
    try:
        if runtime:
            envelope = local_speech.capture(url, _VISIBLE)
        else:
            key = urlsplit(url).path.rstrip("/").rsplit("/", 1)[1]
            expr = frame_text.expression(_VISIBLE, key) if sample else _VISIBLE
            rc, stdout, _ = runner([binary, "fetch", "--url", url, "--mode", "eval",
                                    "--expr", expr, "--wait-ms", "3100" if sample else "4200", "--json"], 85)
            envelope = json.loads(stdout) if rc == 0 and len(stdout) < (5500000 if sample else 180000) else {}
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
        metrics, approx, missing = _counts(data, path)
        if platform == "douyin":
            require(all(type(metrics.get(field)) is int for field in ("followers", "following")), "empty_result")
        item = NormalizedItem("social", "social_free", platform, "profile", url, item_id=key,
                              metrics=metrics, approx_metrics=approx, missing_fields=missing,
                              title=title, text=text, author_name=title, author_handle=key if platform == "zhihu" else None,
                              author_id=key if platform == "douyin" else None,
                              extra={"content_scope": "visible_profile", "public_source": "ego"})
        return [item], {}, {"backend": "visible_profile", "warnings": ["browser_context", "metadata_only"]}
    if platform != "douyin":
        body = without_links(text or "").strip()
        heading = without_links(title or "").strip()
        require(len((body.replace(heading, "") if heading else body).strip()) >= 12, "empty_result")
    else:
        require(title, "empty_result")
    if platform == "douyin":
        media = _media(data)
        if media:
            scope, warning = "video_metadata", "metadata_only"
            if sample and data.get("same_video") is True:
                lines = frame_text.read(data.get("samples"), title, media["duration"])
                if lines:
                    media.update(frame_text=lines, frame_same_video=True)
                    scope, warning = "video_frame_text", "frame_text_sample"
            transcript = None
            warnings = ["browser_context"]
            if runtime:
                recognized = local_speech.recognize(data.pop("speech", None), runtime, key, title, media["duration"])
                if recognized:
                    transcript, proof = recognized
                    scope, warning = "video_local_asr", "machine_transcript"
                    media.update(speech=proof, transcript_source="local_whisper")
                else:
                    warnings.append("local_transcript_unavailable")
            elif transcribe:
                warnings.append("local_whisper_not_configured")
            item = NormalizedItem("social", "social_free", platform, "post", url.rstrip("/"), item_id=key,
                                  title=title, transcript=transcript,
                                  extra={"content_scope": scope, "public_source": "ego", **media})
            return [item], {}, {"backend": "visible_video", "warnings": [*warnings, warning]}
        text = None
    item = NormalizedItem("social", "social_free", platform, "post", url, item_id=key, title=title,
                          text=text, extra={"content_scope": "visible_text" if text else "title",
                                            "public_source": "ego"})
    return [item], {}, {"backend": "visible_page", "warnings": ["browser_context"] + ([] if text else ["title_only"])}

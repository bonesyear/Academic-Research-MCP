#!/usr/bin/env python3
"""Temporary loopback setup page for academic-research credentials.

Thin shell: every data decision lives in academic_credentials. This module owns only the
security boundary — loopback bind, one-time token, no echo of submitted values, close when
done, and a loud failure when the port is occupied (never a silent port change).

Run: python servers/academic_setup.py [--port N] [--no-browser]
"""

import argparse
import html
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import academic_credentials as creds

HOST = "127.0.0.1"
DEFAULT_PORT = 8765
# An auto-spawned page must not become a standing listener (ADR-0016), so it exits when nobody
# is using it; a manually started page has no such limit.
IDLE_TIMEOUT = 1800
MAX_BODY = 64 * 1024
# Off switches for the daily prompt: a persistent marker written from the page, and an env var
# for headless setups that never open the page. Both turn it off; neither can override the other.
PROMPT_OFF_MARKER = ".setup_prompt_disabled"
PROMPT_ENV = "ACADEMIC_SETUP_PROMPT"
LOOPBACK_CLIENTS = ("127.0.0.1", "::1")
PROMPT_LOCK = threading.Lock()

# Self-contained by design: a loopback page must not fetch fonts or styles from anywhere.
# Palette: cool paper, Prussian ink, one accent; status colour only where it carries meaning.
_STYLE = """
:root{--paper:#F1F5F8;--card:#fff;--ink:#0F2740;--ink-2:#4A657C;--rule:#C9D8E4;
--accent:#1B6CA8;--ok:#1C7A54;--warn:#8A6100;--must:#B3261E;
--sans:system-ui,-apple-system,"PingFang SC","Microsoft YaHei","Noto Sans CJK SC",sans-serif;
--mono:ui-monospace,"Cascadia Mono",Consolas,"SF Mono",Menlo,monospace}
*{box-sizing:border-box}
body{margin:0;padding:32px 20px 72px;background:var(--paper);color:var(--ink);
font-family:var(--sans);line-height:1.6;-webkit-font-smoothing:antialiased}
.slip{max-width:52rem;margin:0 auto}
.eyebrow{margin:0 0 10px;font-family:var(--mono);font-size:.75rem;letter-spacing:.06em;
text-transform:uppercase;color:var(--ink-2)}
h1{margin:0 0 12px;font-size:clamp(1.6rem,3.2vw,2.2rem);line-height:1.2}
.lede{margin:0 0 18px;max-width:44rem;color:var(--ink-2)}
.tally{margin:0 0 28px;padding:10px 0;border-top:1px solid var(--rule);
border-bottom:1px solid var(--rule);font-family:var(--mono);font-size:.8rem;color:var(--ink-2)}
.tally b{color:var(--ink);font-weight:600}
.block{margin:0 0 26px}
.block__title{display:flex;align-items:baseline;gap:10px;margin:0 0 10px;font-size:1rem;font-weight:600}
.block__title span{font-family:var(--mono);font-size:.75rem;font-weight:400;color:var(--ink-2)}
.card{background:var(--card);border:1px solid var(--rule);border-radius:6px;overflow:hidden}
.card--pad{padding:18px 20px}
.row{display:grid;grid-template-columns:4px 1fr;border-top:1px solid var(--rule)}
.row:first-child{border-top:0}
.row__tab{background:var(--rule)}
.row--ok .row__tab{background:var(--ok)}
.row--warn .row__tab{background:var(--warn)}
.row--must .row__tab{background:var(--must)}
.row__body{padding:14px 18px}
.row__head{display:flex;flex-wrap:wrap;align-items:baseline;gap:6px 12px;margin-bottom:8px}
.row__name{margin:0;font-size:1rem;font-weight:600}
.badge{font-size:.72rem;font-weight:600;padding:1px 7px;border:1px solid currentColor;border-radius:3px}
.badge--ok{color:var(--ok)}
.badge--warn{color:var(--warn)}
.badge--must{color:var(--must)}
.badge--plain{color:var(--ink-2)}
.need{font-size:.8rem;color:var(--ink-2)}
.apply{margin-left:auto;font-size:.8rem;color:var(--accent)}
.field{display:block}
.field__name{display:block;margin-bottom:4px;font-family:var(--mono);font-size:.75rem;color:var(--ink-2)}
.field input{width:100%;max-width:26rem;padding:8px 2px;font-family:var(--mono);font-size:.85rem;
color:var(--ink);background:transparent;border:0;border-bottom:1.5px solid var(--rule);border-radius:0}
.field input::placeholder{color:#7E96AB}
.note{margin:8px 0 0;font-size:.8rem;color:var(--ink-2)}
.actions{display:flex;flex-wrap:wrap;align-items:center;gap:8px 14px;margin:26px 0 6px}
button{font:inherit;font-weight:600;padding:10px 22px;color:#fff;background:var(--ink);
border:1px solid var(--ink);border-radius:4px;cursor:pointer}
button:hover{background:#17395C}
.actions p{margin:0;font-size:.8rem;color:var(--ink-2)}
.notes{margin-top:32px;padding-top:20px;border-top:1px solid var(--rule);font-size:.85rem;color:var(--ink-2)}
.notes h2{margin:0 0 6px;font-size:.9rem;color:var(--ink)}
.notes p{margin:0 0 16px}
code{font-family:var(--mono);font-size:.85em;background:#E3ECF3;padding:1px 4px;border-radius:2px;word-break:break-all}
a{color:var(--accent)}
:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.done-list{margin:12px 0 0;padding-left:1.2em}
@media (max-width:560px){body{padding:20px 14px 56px}.row__body{padding:12px 14px}.apply{margin-left:0}}
"""


class SetupError(RuntimeError):
    """The page cannot be served on the requested port; never fall back to another one."""


def _parse_port(value, allow_zero=False):
    minimum = 0 if allow_zero else 1
    message = f"Port must be an integer between {minimum} and 65535"
    if isinstance(value, bool):
        raise ValueError(message)
    if isinstance(value, int):
        port = value
    elif isinstance(value, str):
        text = value.strip()
        digits = text.lstrip("+-")
        if not digits or not digits.isascii() or not digits.isdigit():
            raise ValueError(message)
        port = int(text)
    else:
        raise ValueError(message)
    if not minimum <= port <= 65535:
        raise ValueError(message)
    return port


def _configured_port():
    try:
        return _parse_port(os.environ.get("ACADEMIC_SETUP_PORT", DEFAULT_PORT))
    except ValueError:
        return DEFAULT_PORT


class SetupServer(ThreadingHTTPServer):
    # An occupied port must fail loudly instead of being rebound or silently moved.
    allow_reuse_address = False
    # One stalled client body must never block other requests or hold shutdown hostage.
    daemon_threads = True
    block_on_close = False

    def __init__(self, port, token=None):
        self.token = token or secrets.token_urlsafe(32)
        self.last_request = time.monotonic()
        try:
            port = _parse_port(port, allow_zero=True)
        except ValueError as exc:
            raise SetupError(str(exc)) from exc
        try:
            super().__init__((HOST, port), SetupHandler)
        except (OSError, OverflowError, ValueError) as exc:
            raise SetupError(
                f"Port {port} is unavailable ({exc}). Nothing was started. "
                f"Pick another port with --port or ACADEMIC_SETUP_PORT."
            ) from exc


class SetupHandler(BaseHTTPRequestHandler):
    server_version = "academic-setup"
    # StreamRequestHandler applies this as the connection socket timeout, bounding rfile.read.
    timeout = 15

    def log_message(self, *args):
        # The request line carries the one-time token; never write it anywhere.
        pass

    def _send(self, status, body):
        raw = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        # The page links out to third-party apply pages while the URL holds the token.
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
                         "frame-ancestors 'none'; base-uri 'none'")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(raw)

    def _authorized(self, params):
        if self.client_address[0] not in LOOPBACK_CLIENTS:
            return False
        token = (params.get("token") or [""])[0]
        # compare_digest raises TypeError on non-ASCII str; a bad probe must get a clean 403.
        return (bool(self.server.token) and token.isascii()
                and secrets.compare_digest(token, self.server.token))

    def do_GET(self):
        try:
            parsed = urllib.parse.urlsplit(self.path)
            params = urllib.parse.parse_qs(parsed.query)
            if parsed.path != "/" or not self._authorized(params):
                self._send(403, _page(_sheet(
                    "<h1>403</h1><p>请打开 setup 命令打印的完整链接（URL 里带一次性访问参数）。</p>")))
                return
            self.server.last_request = time.monotonic()
            self._send(200, _form_page(self.server.token))
        except (TimeoutError, OSError):
            # A stalled or disconnected client never logs the URL and never kills the page.
            self.close_connection = True

    def do_POST(self):
        try:
            if urllib.parse.urlsplit(self.path).path != "/":
                self._send(404, _page(_sheet("<h1>404</h1>")))
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            if length <= 0 or length > MAX_BODY:
                self._send(413, _page(_sheet("<h1>413</h1><p>请求体为空或过大。</p>")))
                return
            raw = self.rfile.read(length).decode("utf-8", errors="replace")
            params = urllib.parse.parse_qs(raw, keep_blank_values=True)
            if not self._authorized(params):
                self._send(403, _page(_sheet(
                    "<h1>403</h1><p>链接访问参数缺失或不符，或本页已关闭；请重新运行 setup 命令获取新链接。</p>")))
                return
            self.server.last_request = time.monotonic()
            action = (params.get("action") or [""])[0]
            if action in ("prompt_off", "prompt_on"):
                # The switch action never carries credential fields and never burns the token.
                if sorted(params) != ["action", "token"]:
                    self._send(400, _page(_sheet("<h1>400</h1><p>不支持的字段。</p>")))
                    return
                try:
                    notice = _set_prompt_disabled(action == "prompt_off")
                except OSError:
                    self._send(500, _page(_sheet(
                        "<h1>500</h1><p>开关标记写入失败，未做任何更改；本页仍有效，请重试。</p>")))
                    return
                self._send(200, _form_page(self.server.token, notice))
                return
            allowed = set(creds.writable_names())
            unknown = sorted(k for k in params if k not in allowed and k != "token")
            if unknown:
                self._send(400, _page(_sheet(
                    "<h1>400</h1><p>不支持的字段：" + _esc(", ".join(unknown)) + "</p>")))
                return
            stored = creds.load()
            openaire_changed = False
            # Empty fields leave the store untouched, so an unfilled form never deletes a key.
            for name in allowed:
                value = (params.get(name) or [""])[0].strip()
                if value:
                    if name == "OPENAIRE_REFRESH_TOKEN" and value != stored.get(name):
                        openaire_changed = True
                    stored[name] = value
            try:
                creds.save(stored)
            except OSError:
                # Save before burn: a failed write keeps the token valid so the user can retry.
                self._send(500, _page(_sheet(
                    "<h1>500</h1><p>凭据写入失败，未保存任何内容；本页仍可提交，请检查权限后重试。</p>")))
                return
            if openaire_changed:
                # An unchanged OpenAIRE token keeps its rotated cache, which is still newer.
                creds.invalidate_openaire_token_cache()
            self.server.token = ""  # one-time: the next request is rejected
            self._send(200, _done_page())
            threading.Thread(target=self.server.shutdown, daemon=True).start()
        except (TimeoutError, OSError):
            self.close_connection = True


def _esc(value):
    return html.escape(str(value), quote=True)


def _sheet(body):
    return '<div class="card card--pad">' + body + "</div>"


def _page(body):
    return (
        "<!doctype html><html lang=\"zh\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
        "<meta name=\"referrer\" content=\"no-referrer\">"
        "<title>academic-research 凭据设置</title>"
        "<style>" + _STYLE + "</style></head><body>"
        '<main class="slip">' + body + "</main></body></html>"
    )


def _state_label(info, state):
    if info["kind"] == "none":
        return "无需凭据"
    if state == "ready":
        return "已配置"
    return "未配置（必需）" if info["required"] else "未配置（可选）"


def _row(info, state):
    """One source as a slip row: status tab, name, need, apply link, fill-in line."""
    kind = info["kind"]
    if kind == "none":
        tone = "plain"
    elif state == "ready":
        tone = "ok"
    elif info["backend"] == "pubmed":
        tone = "plain"
    else:
        tone = "must" if info["required"] else "warn"
    if kind == "none":
        need = ""
    elif kind == "email":
        need = "需要 contact email"
    else:
        need = "需要 key" if info["required"] else "可选 key"
    field = ""
    if kind == "key":
        env = info["env"][0]
        field = ('<label class="field"><span class="field__name">' + _esc(env) + "</span>"
                 '<input type="text" name="' + _esc(env) + '" autocomplete="off" '
                 'spellcheck="false"></label>')
    elif kind == "email":
        field = '<p class="note">由上方 contact email 提供</p>'
    notes = []
    if info["anonymous_tools"]:
        notes.append("无 key 时仍可用：" + ", ".join(info["anonymous_tools"]))
    if info["email_helps"]:
        notes.append("contact email 对它有帮助")
    if info["backend"] == "pubmed":
        notes.append("无 key 也能正常检索 PubMed：NCBI 限速约 3 次/秒（填免费 key 后约 10 次/秒），"
                     "日常检索每次仅 1–2 个请求，实测有/无 key 耗时差别很小，仅多路并发齐发时无 key "
                     "略慢约 1 秒以内。此项留空不会触发每日自动弹页。")
    note = '<p class="note">' + _esc("；".join(notes)) + "</p>" if notes else ""
    apply = ('<a class="apply" href="' + _esc(info["apply_url"]) + '" target="_blank" '
             'rel="noopener noreferrer">申请入口</a>') if info["apply_url"] else ""
    return (
        '<div class="row row--' + tone + '"><span class="row__tab" aria-hidden="true"></span>'
        '<div class="row__body"><div class="row__head"><h3 class="row__name">'
        + _esc(info["label"]) + '</h3><span class="badge badge--' + tone + '">'
        + _esc(_state_label(info, state)) + "</span>"
        + ('<span class="need">' + _esc(need) + "</span>" if need else "")
        + apply + "</div>" + field + note + "</div></div>"
    )


def _prompt_section(token):
    off_by_env = _prompt_off_by_env()
    off = _prompt_disabled()
    state = ("当前：<strong>已关闭</strong>" if off else
             "当前：<strong>开启</strong>（除 PubMed 可选 key 外还有未填写的字段时，每天第一次调用工具"
             "自动打开本页一次；仅 PubMed 未填不会弹页）")
    if off_by_env:
        control = ('<p class="note">环境变量 <code>' + PROMPT_ENV
                   + '=0</code> 正在强制关闭，页面按钮不会改变它。</p>')
    else:
        action, label = (("prompt_on", "重新开启每日提醒") if off
                         else ("prompt_off", "不再自动弹出"))
        control = ('<form method="post" action="/">'
                   '<input type="hidden" name="token" value="' + _esc(token) + '">'
                   '<input type="hidden" name="action" value="' + action + '">'
                   '<div class="actions"><button type="submit">' + label + "</button></div></form>")
    return ('<section class="block"><h2 class="block__title">每日自动弹页'
            "<span>只控制提醒，不影响凭据</span></h2><div class=\"card card--pad\"><p>" + state
            + "</p>" + control
            + '<p class="note">无浏览器环境可在连接器里设环境变量 <code>' + PROMPT_ENV
            + "=0</code> 关闭自动弹页。</p></div></section>")


def _form_page(token, notice=""):
    states = creds.availability({name: name for name in creds.SOURCES})
    groups = {"must": [], "opt": [], "free": [], "pubmed": []}
    for name in creds.SOURCES:
        info = creds.source_info(name)
        row = _row(info, states[name]["state"])
        if name == "pubmed":
            groups["pubmed"].append(row)
        elif info["kind"] == "none":
            groups["free"].append(row)
        elif info["required"]:
            groups["must"].append(row)
        else:
            groups["opt"].append(row)
    counted = [n for n in creds.SOURCES if creds.source_info(n)["kind"] != "none"]
    must = [n for n in counted if creds.source_info(n)["required"]]
    opt = [n for n in counted if not creds.source_info(n)["required"]]
    ready = sum(1 for n in counted if states[n]["state"] == "ready")
    must_ready = sum(1 for n in must if states[n]["state"] == "ready")
    opt_ready = sum(1 for n in opt if states[n]["state"] == "ready")

    def section(title, hint, rows):
        if not rows:
            return ""
        return ('<section class="block"><h2 class="block__title">' + title + "<span>" + hint
                + '</span></h2><div class="card">' + "".join(rows) + "</div></section>")

    body = (
        '<header><p class="eyebrow">academic-research · MCP 网关</p>'
        "<h1>凭据设置</h1>"
        '<p class="lede">凭据写入用户级文件 <code>' + _esc(creds.STORE_PATH) + "</code>（0600），"
        "与安装目录分离。留空的字段保持原值不变。保存后<strong>重启 MCP 连接器</strong>才生效。</p>"
        '<p class="tally">已配置 <b>' + f"{ready}/{len(counted)}" + "</b> · 必需 <b>"
        + f"{must_ready}/{len(must)}" + "</b> · 可选 <b>" + f"{opt_ready}/{len(opt)}"
        + "</b></p></header>"
        + ('<p class="tally">' + _esc(notice) + "</p>" if notice else "")
        + _prompt_section(token)
        + '<form method="post" action="/">'
        '<input type="hidden" name="token" value="' + _esc(token) + '">'
        '<section class="block"><h2 class="block__title">Contact email<span>可选</span></h2>'
        '<div class="card card--pad"><label class="field"><span class="field__name">'
        + _esc(creds.CONTACT_EMAIL_ENV) + '</span><input type="email" name="'
        + _esc(creds.CONTACT_EMAIL_ENV) + '" autocomplete="off" spellcheck="false" '
        'placeholder="you@example.org"></label>'
        '<p class="note">填 contact email 可解锁 Unpaywall（其 API 必填 email），并让 Crossref 进入 '
        "polite pool（Crossref REST API 本身无需注册）。NCBI（PubMed 与 PMC ID 转换）把它当作联系邮箱，"
        "不提升速率；PubMed 的速率提升（3→10 次/秒）来自 NCBI API key。</p></div></section>"
        + section("必需凭据", "不填则该源不可用", groups["must"])
        + section("可选凭据", "只影响速率或覆盖范围", groups["opt"])
        + section("无需凭据", "匿名即可用", groups["free"])
        + section("PubMed 可选 key", "放在最后 · 不填不影响检索，也不触发每日弹页", groups["pubmed"])
        + '<div class="actions"><button type="submit">保存并关闭</button>'
        "<p>提交后本页面自动关闭，本次页面链接失效；刚保存的 API key 和 token 不受影响。</p></div></form>"
        '<section class="notes"><h2>这个 email 会发给谁</h2>'
        "<p>它会写入以下主机请求的 User-Agent（<code>AcademicResearchMCP/1.0 (mailto:…)</code>）："
        + _esc(", ".join(creds.EMAIL_UA_HOSTS)) + "。其中 "
        + _esc(", ".join(creds.EMAIL_PARAM_HOSTS))
        + " 还会以 <code>email</code> 查询参数收到它。</p>"
        "<h2>无浏览器环境</h2><p>直接编辑 <code>" + _esc(creds.STORE_PATH)
        + "</code>，键名即环境变量名，例如 <code>{\"CORE_API_KEY\": \"…\"}</code>；"
        "文件缺失时按需新建即可。</p></section>"
    )
    return _page(body)


def _done_page():
    states = creds.availability({name: name for name in creds.SOURCES})
    lines = []
    for name in creds.SOURCES:
        info = creds.source_info(name)
        lines.append(
            "<li>" + _esc(info["label"]) + "：" + _esc(_state_label(info, states[name]["state"]))
            + "</li>"
        )
    return _page(_sheet(
        '<p class="eyebrow">academic-research · MCP 网关</p>'
        "<h1>已保存</h1>"
        "<p>本页面已关闭，本次页面链接已失效；刚保存的凭据不受影响，不会在此显示。</p>"
        "<p>请<strong>重启 MCP 连接器</strong>后生效。</p>"
        '<ul class="done-list">' + "".join(lines) + "</ul>"
    ))


def _prompt_off_by_env():
    return os.environ.get(PROMPT_ENV, "").strip().lower() in ("0", "false", "no", "off")


def _prompt_off_path():
    return creds.STORE_DIR / PROMPT_OFF_MARKER


def _prompt_disabled():
    return _prompt_off_by_env() or _prompt_off_path().exists()


def _set_prompt_disabled(off):
    if off:
        creds.STORE_DIR.mkdir(parents=True, exist_ok=True)
        _prompt_off_path().write_text("off\n", encoding="utf-8")
        return "已关闭每日自动弹页；本页与凭据不受影响，想恢复时点「重新开启每日提醒」。"
    _prompt_off_path().unlink(missing_ok=True)
    if _prompt_off_by_env():
        return "已清除页面上的关闭标记，但环境变量 " + PROMPT_ENV + " 仍强制关闭自动弹页。"
    return "已重新开启每日自动弹页。"


def _page_is_up(port):
    with socket.socket() as probe:
        probe.settimeout(0.5)
        return probe.connect_ex((HOST, port)) == 0


def _page_comes_up(port, wait=5.0):
    """The child binds asynchronously; give it a moment before deciding it failed."""
    deadline = time.monotonic() + wait
    while True:
        if _page_is_up(port):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.2)


def maybe_prompt():
    """Pop the page once per day while a non-PubMed field is unfilled, unless switched off. Never raises.

    PubMed's optional NCBI_API_KEY never triggers or spends the daily prompt. Serialized by a
    process lock so concurrent tool calls offloaded via asyncio.to_thread cannot both pass the
    daily-marker check and spawn duplicate pages.
    """
    try:
        with PROMPT_LOCK:
            if _prompt_disabled():
                return
            states = creds.availability({name: name for name in creds.SOURCES})
            # PubMed works anonymously; a blank optional key is a supported choice, not a gap to chase.
            if all(entry["state"] == "ready"
                   for name, entry in states.items() if name != "pubmed"):
                return
            marker = creds.STORE_DIR / ".setup_prompted"
            today = date.today().isoformat()
            if marker.exists() and marker.read_text(encoding="utf-8").strip() == today:
                return
            # A page already holding the port (ours from earlier, or a stale one) would make the
            # child fail to bind, so probe first and keep today's prompt for when the port is free.
            port = _configured_port()
            if _page_is_up(port):
                return
            creds.STORE_DIR.mkdir(parents=True, exist_ok=True)
            marker.write_text(today, encoding="utf-8")
            detached = ({"creationflags": subprocess.CREATE_NO_WINDOW}
                        if os.name == "nt" else {"start_new_session": True})
            try:
                # Silent and detached: the gateway's stdout is the MCP protocol channel, and the page
                # has to outlive a gateway restart. CREATE_NO_WINDOW, not DETACHED_PROCESS: measured, the
                # latter still gives the child a visible console window, empty because stdio is DEVNULL.
                subprocess.Popen([sys.executable, str(Path(__file__).resolve()),
                                  "--idle-timeout", str(IDLE_TIMEOUT)],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, close_fds=True, **detached)
                # A child that never binds (port taken in the race, interpreter missing) must not spend
                # today's prompt, so take the marker back when nothing came up.
                if not _page_comes_up(port):
                    marker.unlink(missing_ok=True)
            except Exception:
                marker.unlink(missing_ok=True)
    except Exception:
        pass


def _idle_watchdog(server, timeout):
    """Shut the page down once it has gone unused for `timeout` seconds."""
    while True:
        time.sleep(min(timeout, 5.0))
        if time.monotonic() - server.last_request >= timeout:
            server.shutdown()
            return


def _cli_port(value):
    try:
        return _parse_port(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def main(argv=None):
    parser = argparse.ArgumentParser(description="Temporary loopback credential setup page.")
    parser.add_argument("--port", type=_cli_port, default=None,
                        help="port 1-65535 (default: ACADEMIC_SETUP_PORT or 8765)")
    parser.add_argument("--no-browser", action="store_true",
                        help="print the URL only; do not open a browser")
    parser.add_argument("--idle-timeout", type=float, default=0.0,
                        help="exit after this many seconds without a request (0 = never)")
    args = parser.parse_args(argv)
    if args.idle_timeout < 0:
        parser.error("--idle-timeout must be >= 0")
    port = args.port if args.port is not None else _configured_port()
    try:
        server = SetupServer(port)
    except SetupError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if args.idle_timeout > 0:
        threading.Thread(target=_idle_watchdog, args=(server, args.idle_timeout),
                         daemon=True).start()
    url = f"http://{HOST}:{server.server_address[1]}/?token={server.token}"
    print(url, flush=True)
    url_file = None
    if not args.no_browser:
        opened = False
        try:
            opened = bool(webbrowser.open(url))
        except Exception:
            opened = False
        if not opened:
            # Auto-spawned children have stdout on DEVNULL; keep a 0600 copy of the URL so a
            # headless or no-default-browser user can still reach their own setup page.
            try:
                candidate = creds.STORE_DIR / "setup_url.txt"
                creds.STORE_DIR.mkdir(parents=True, exist_ok=True)
                candidate.write_text(url + "\n", encoding="utf-8")
                os.chmod(candidate, 0o600)
                url_file = candidate
            except OSError:
                url_file = None
            if url_file is not None:
                print(f"No browser opened; URL written to {url_file}", file=sys.stderr, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        if url_file is not None:
            try:
                url_file.unlink(missing_ok=True)
            except OSError:
                pass
    return 0


if __name__ == "__main__":
    sys.exit(main())

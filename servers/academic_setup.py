#!/usr/bin/env python3
"""Temporary loopback setup page for academic-research credentials.

Thin shell: every data decision lives in academic_credentials. This module owns only the
security boundary — loopback bind, one-time token, no echo of submitted values, close when
done, and a loud failure when the port is occupied (never a silent port change).

Run: python servers/academic_setup.py [--port N] [--no-browser]
"""

import argparse
import html
import json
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
from email.parser import BytesParser
from email.policy import default as default_email_policy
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
font-family:var(--sans);line-height:1.65;-webkit-font-smoothing:antialiased}
header{margin-bottom:30px}
.slip{max-width:52rem;margin:0 auto}
.eyebrow{margin:0 0 10px;font-family:var(--mono);font-size:.75rem;letter-spacing:.06em;
text-transform:uppercase;color:var(--ink-2)}
h1{margin:0 0 12px;font-size:clamp(1.6rem,3.2vw,2.2rem);line-height:1.2}
.lede{margin:0 0 18px;max-width:44rem;color:var(--ink-2)}
.tally{margin:0 0 20px;padding:12px 0;border-top:1px solid var(--rule);
border-bottom:1px solid var(--rule);font-family:var(--mono);font-size:.8rem;color:var(--ink-2)}
.tally b{color:var(--ink);font-weight:600}
.back-link{margin:12px 0 0;font-size:.86rem;line-height:1.7}
.block{margin:0 0 32px}
.block__title{display:flex;flex-wrap:wrap;align-items:baseline;gap:4px 10px;margin:0 0 12px;font-size:1rem;font-weight:600}
.block__title span{font-family:var(--mono);font-size:.75rem;font-weight:400;color:var(--ink-2)}
.card{background:var(--card);border:1px solid var(--rule);border-radius:6px;overflow:hidden}
.card--pad{padding:22px 24px}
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
.note{margin:10px 0 0;font-size:.8rem;color:var(--ink-2);line-height:1.8}
.actions{display:flex;flex-wrap:wrap;align-items:center;gap:8px 14px;margin:26px 0 6px}
.cred-form{margin-bottom:36px}
button{font:inherit;font-weight:600;padding:10px 22px;color:#fff;background:var(--ink);
border:1px solid var(--ink);border-radius:4px;cursor:pointer}
button:hover{background:#17395C}
button.secondary{background:transparent;color:var(--ink)}
button.secondary:hover{background:#E3ECF3}
.actions p{margin:0;font-size:.8rem;color:var(--ink-2)}
.notes{margin-top:32px;padding-top:20px;border-top:1px solid var(--rule);font-size:.85rem;color:var(--ink-2)}
.notes h2{margin:0 0 6px;font-size:.9rem;color:var(--ink)}
.notes p{margin:0 0 16px}
code{font-family:var(--mono);font-size:.85em;background:#E3ECF3;padding:1px 4px;border-radius:2px;word-break:break-all}
a{color:var(--accent)}
:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.done-list{margin:12px 0 0;padding-left:1.2em}
.report{margin:0 0 34px;border:2px solid var(--ink);border-radius:6px;background:#E6EFF6;overflow:hidden}
.report__head{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:6px 16px;
padding:11px 18px;background:var(--ink);color:#fff}
.report__title{margin:0;font-size:1rem;font-weight:700;color:#fff}
.report__tag{font-family:var(--mono);font-size:.72rem;padding:1px 10px;border:1px solid #8FB3CC;
border-radius:99px;color:#DCEAF5}
.report__sum{display:grid;grid-template-columns:repeat(4,1fr);gap:1px;background:var(--rule);
border-bottom:1px solid var(--rule)}
.report__stat{background:#E6EFF6;padding:8px 14px;font-size:.76rem;color:var(--ink-2)}
.report__stat b{display:block;font-family:var(--mono);font-size:1.25rem;line-height:1.3;color:var(--ink)}
.report__stat--must b{color:var(--must)}
.report__stat--warn b{color:var(--warn)}
.report__sub{margin:0;padding:7px 14px;font-size:.78rem;color:var(--ink-2)}
.report__note{margin:10px 12px;padding:9px 12px;background:#FFF8E6;border-left:4px solid var(--warn);
font-size:.84rem;line-height:1.65}
.rtable-wrap{background:#fff;border-top:1px solid var(--rule)}
.rtable{width:100%;border-collapse:collapse;font-size:.83rem;line-height:1.5}
.rtable th{text-align:left;font-weight:600;color:var(--ink-2);background:#F4F8FB;
padding:6px 14px;border-bottom:1px solid var(--rule);font-size:.75rem}
.rtable td{padding:7px 14px;border-bottom:1px solid #E5EDF3;vertical-align:top}
.rtable tr:last-child td{border-bottom:0}
.rtable tr:nth-child(even) td{background:#FAFCFE}
.rtable .src{font-weight:600;white-space:nowrap}
.rtable .apply{margin-left:12px;font-size:.78rem;white-space:nowrap}
.pill{display:inline-block;font-size:.72rem;font-weight:600;line-height:1.6;padding:0 9px;
border-radius:99px;color:#fff;white-space:nowrap}
.pill--ok{background:var(--ok)}
.pill--warn{background:var(--warn)}
.pill--must{background:var(--must)}
.pill--plain{background:#6A8399}
.report__foot{padding:8px 14px;background:#E6EFF6;font-size:.82rem}
@media (max-width:560px){body{padding:20px 14px 56px}.row__body{padding:12px 14px}.apply{margin-left:0}
.report__sum{grid-template-columns:repeat(2,1fr)}.rtable th,.rtable td{padding:6px 8px}
.rtable .src{white-space:normal}.rtable .apply{margin-left:0;display:block}}
"""


_INTRO_STYLE = """
.slip{max-width:62rem}
code{word-break:normal;overflow-wrap:anywhere}
.steps{display:flex;flex-wrap:wrap;gap:0 22px;margin:0 0 24px;padding:0 0 12px;
list-style:none;border-bottom:2px solid var(--ink);font-family:var(--mono);font-size:.78rem;color:var(--ink-2)}
.steps li{display:flex;align-items:center;gap:8px}
.steps .num{font-weight:700}
.steps .now{color:var(--ink);font-weight:700}
.steps .now .num{color:var(--accent)}
.steps .sep{color:var(--rule)}
.cta-bar{display:flex;flex-wrap:wrap;align-items:center;gap:12px 18px;
margin:0 0 30px;padding:16px 18px;background:var(--card);border:1px solid var(--rule);border-radius:6px}
.btn{display:inline-block;font-weight:600;font-size:.95rem;padding:10px 22px;color:#fff;
background:var(--ink);border:1px solid var(--ink);border-radius:4px;text-decoration:none}
.btn:hover{background:#17395C;border-color:#17395C}
.cta-note{margin:0;font-size:.82rem;color:var(--ink-2);flex:1 1 18rem}
.cta-bar--bottom{margin:26px 0 0;background:transparent;border:0;border-top:1px solid var(--rule);
border-radius:0;padding:22px 0 0}
.matrix{display:grid;grid-template-columns:1fr 1fr;gap:1px;background:var(--rule);
border:1px solid var(--rule);border-radius:6px;overflow:hidden}
.cell{background:var(--card);padding:16px 20px}
.cell__head{display:flex;align-items:baseline;gap:10px;margin-bottom:6px}
.cell__no{font-family:var(--mono);font-size:.78rem;font-weight:600;color:var(--accent)}
.cell__title{margin:0;font-size:.98rem;font-weight:600}
.cell__body{margin:0;font-size:.87rem;color:var(--ink-2)}
.boundary{margin:10px 2px 0;font-size:.8rem;color:var(--ink-2)}
.fig{background:var(--card);border:1px solid var(--rule);border-radius:6px;overflow:hidden}
.diagram-scroll{overflow-x:auto;padding:14px 16px 6px}
.diagram-scroll svg{display:block;width:100%;height:auto;min-width:880px}
.legend{display:flex;flex-wrap:wrap;gap:6px 22px;padding:10px 18px;border-top:1px solid var(--rule);
font-family:var(--mono);font-size:.75rem;color:var(--ink-2);background:var(--paper)}
.legend i{display:inline-block;width:22px;height:0;vertical-align:middle;margin-right:7px;border-top:2px solid var(--accent)}
.legend i.dash{border-top:2px dashed var(--warn)}
.flow-notes{display:grid;grid-template-columns:repeat(3,1fr);gap:18px;margin:12px 2px 0;
font-size:.82rem;color:var(--ink-2)}
.flow-notes p{margin:0}
.flow-notes b{display:block;font-family:var(--mono);font-size:.76rem;font-weight:600;color:var(--ink);margin-bottom:2px}
.foot{margin-top:28px;padding-top:16px;border-top:1px solid var(--rule);font-size:.8rem;color:var(--ink-2)}
.foot p{margin:0 0 6px}
@media (max-width:720px){
.matrix{grid-template-columns:1fr}
.flow-notes{grid-template-columns:1fr;gap:10px}
}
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


def _parse_multipart(content_type, body):
    """Parse a small form-data upload into (params, files) with stdlib only (no cgi/JS).

    Returns None on malformed MIME so the caller can answer a clean 400. Raw part bytes come
    from get_payload(decode=True) so JSON UTF-8 and binary-like content survive untouched.
    """
    try:
        head = ("Content-Type: " + content_type + "\r\nMIME-Version: 1.0\r\n\r\n").encode("utf-8")
        msg = BytesParser(policy=default_email_policy).parsebytes(head + body)
    except Exception:
        return None
    if msg.defects or msg.get_content_type() != "multipart/form-data" or not msg.is_multipart():
        return None
    params, files = {}, {}
    count = 0
    try:
        for part in msg.iter_parts():
            count += 1
            if count > 20 or part.is_multipart() or part.get_content_disposition() != "form-data":
                return None
            name = part.get_param("name", header="content-disposition")
            if not isinstance(name, str) or not name:
                return None
            data = part.get_payload(decode=True) or b""
            filename = part.get_param("filename", header="content-disposition")
            if filename is not None:
                files.setdefault(name, []).append(data)
            else:
                params.setdefault(name, []).append(data.decode("utf-8", errors="replace"))
    except Exception:
        return None
    return params, files


class SetupHandler(BaseHTTPRequestHandler):
    server_version = "academic-setup"
    # StreamRequestHandler applies this as the connection socket timeout, bounding rfile.read.
    timeout = 15

    def log_message(self, *args):
        # The request line carries the one-time token; never write it anywhere.
        pass

    def _send(self, status, body, content_type="text/html; charset=utf-8", extra_headers=()):
        raw = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        # The page links out to third-party apply pages while the URL holds the token.
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
                         "frame-ancestors 'none'; base-uri 'none'")
        self.send_header("X-Frame-Options", "DENY")
        for key, value in extra_headers:
            self.send_header(key, value)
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
            step = (params.get("step") or [""])[0]
            if step == "form":
                self._send(200, _form_page(self.server.token))
            else:
                self._send(200, _intro_page(self.server.token))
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
            body_bytes = self.rfile.read(length)
            content_type = self.headers.get("Content-Type") or ""
            files = {}
            if content_type.split(";", 1)[0].strip().lower() == "multipart/form-data":
                parsed_body = _parse_multipart(content_type, body_bytes)
                if parsed_body is None:
                    self._send(400, _page(_sheet("<h1>400</h1><p>上传请求格式不正确，未做任何更改。</p>")))
                    return
                params, files = parsed_body
            else:
                raw = body_bytes.decode("utf-8", errors="replace")
                params = urllib.parse.parse_qs(raw, keep_blank_values=True)
            if not self._authorized(params):
                self._send(403, _page(_sheet(
                    "<h1>403</h1><p>链接访问参数缺失或不符，或本页已关闭；请重新运行 setup 命令获取新链接。</p>")))
                return
            self.server.last_request = time.monotonic()
            action = (params.get("action") or [""])[0]
            if action in ("prompt_off", "prompt_on"):
                # The switch action never carries credential fields and never burns the token.
                if files or sorted(params) != ["action", "token"]:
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
            if action == "export_credentials":
                # Download-only encrypted export: never renders values into HTML and never burns the token.
                if (files or sorted(params) != [
                        "action", "export_password", "export_password_confirm", "token"]
                        or any(len(values) != 1 for values in params.values())):
                    self._send(400, _page(_sheet("<h1>400</h1><p>不支持的字段。</p>")))
                    return
                password = params["export_password"][0]
                confirm = params["export_password_confirm"][0]
                if password != confirm:
                    self._send(400, _page(_sheet(
                        "<h1>400</h1><p>两次输入的密码不一致，未导出任何内容。</p>")))
                    return
                if not creds.valid_export_password(password):
                    self._send(400, _page(_sheet(
                        "<h1>400</h1><p>导出密码必须是恰好 6 位数字（0-9），未导出任何内容。</p>")))
                    return
                payload = json.dumps(creds.encrypt_export(password), ensure_ascii=False, indent=2) + "\n"
                self._send(
                    200, payload, content_type="application/json; charset=utf-8",
                    extra_headers=((
                        "Content-Disposition",
                        'attachment; filename="academic-research-credentials.json"',
                    ),),
                )
                return
            if action == "import_credentials":
                if (sorted(params) != ["action", "import_password", "token"]
                        or any(len(values) != 1 for values in params.values())
                        or sorted(files) != ["import_file"]
                        or len(files["import_file"]) != 1):
                    self._send(400, _page(_sheet(
                        "<h1>400</h1><p>请选择一个 .json 凭据文件并输入对应的 6 位数字密码，不要附带其他字段。</p>")))
                    return
                password = params["import_password"][0]
                file_bytes = files["import_file"][0]
                if not file_bytes.strip():
                    self._send(400, _page(_sheet(
                        "<h1>400</h1><p>未选择文件或所选文件为空，未写入任何凭据。</p>")))
                    return
                if not creds.valid_export_password(password):
                    self._send(400, _page(_sheet(
                        "<h1>400</h1><p>导入密码必须是恰好 6 位数字（0-9），未写入任何凭据。</p>")))
                    return
                try:
                    data = json.loads(file_bytes.decode("utf-8-sig"))
                except (UnicodeDecodeError, ValueError):
                    self._send(400, _page(_sheet(
                        "<h1>400</h1><p>导入失败：所选文件不是有效的 JSON，未写入任何凭据。</p>")))
                    return
                try:
                    inner = creds.decrypt_export(data, password)
                except ValueError:
                    self._send(400, _page(_sheet(
                        "<h1>400</h1><p>解密失败：密码不正确、文件内容不完整/被篡改，"
                        "或不是本页加密导出的 .json 文件；本次未写入任何凭据（密码与输入内容不在此显示）。</p>")))
                    return
                try:
                    applied, changed = creds.apply_import(inner)
                except ValueError:
                    self._send(400, _page(_sheet(
                        "<h1>400</h1><p>导入失败：解密后的内容含有不支持的字段名、值不是字符串、"
                        "含控制字符、邮箱格式不正确或无有效凭据；本次未写入任何凭据（输入值不在此显示）。</p>")))
                    return
                except OSError:
                    # Like form save: a failed write keeps the token valid and never burns cache.
                    self._send(500, _page(_sheet(
                        "<h1>500</h1><p>凭据写入失败，未保存任何内容；本页仍有效，请检查权限后重试。</p>")))
                    return
                notice = (
                    f"已从文件导入并写入凭据存储：处理 {applied} 个非空字段，其中 {changed} 项写入了新值；"
                    "未包含或留空的字段保持原值。本页未关闭，重启 MCP 连接器后新凭据生效。"
                )
                self._send(200, _form_page(self.server.token, notice))
                return
            if action == "check_credentials":
                # Online check: reads store + non-empty form inputs in memory, never saves,
                # never touches OpenAIRE cache and never burns the page token.
                allowed = set(creds.writable_names()) | {"action", "token"}
                if files or any(k not in allowed for k in params) or any(
                        len(values) != 1 for values in params.values()):
                    self._send(400, _page(_sheet("<h1>400</h1><p>不支持的字段或重复的表单字段，未执行检查。</p>")))
                    return
                submitted = {
                    name: params[name][0].strip()
                    for name in creds.writable_names()
                    if params.get(name) and params[name][0].strip()
                }
                try:
                    report = creds.check_credentials(overrides=submitted)
                except Exception:
                    self._send(500, _page(_sheet(
                        "<h1>500</h1><p>在线检查未能完成，未写入任何凭据；本页仍有效，请稍后重试。</p>")))
                    return
                notice = "已完成在线检查：结果按「无效 / 缺失 / 无法确认」优先排列在下方，未写入任何凭据。"
                self._send(200, _form_page(self.server.token, notice, check_report=report))
                return
            allowed = set(creds.writable_names())
            unknown = sorted(k for k in params if k not in allowed and k != "token")
            if unknown:
                self._send(400, _page(_sheet(
                    "<h1>400</h1><p>不支持的字段：" + _esc(", ".join(unknown)) + "</p>")))
                return
            stored = creds.load()
            openaire_changed = False
            updates = {}
            try:
                for name in allowed:
                    raw = (params.get(name) or [""])[0]
                    value = creds.clean_value(name, raw)
                    if value:
                        updates[name] = value
            except ValueError:
                self._send(400, _page(_sheet(
                    "<h1>400</h1><p>输入格式不正确（凭据含控制字符，或联系邮箱格式不正确），"
                    "本次未写入任何凭据，页面链接仍有效。</p>")))
                return
            # Empty fields leave the store untouched, so an unfilled form never deletes a key.
            for name, value in updates.items():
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


def _page(body, title="academic-research 凭据设置", extra_style=""):
    return (
        "<!doctype html><html lang=\"zh\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
        "<meta name=\"referrer\" content=\"no-referrer\">"
        "<title>" + _esc(title) + "</title>"
        "<style>" + _STYLE + extra_style + "</style></head><body>"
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
                   '<div class="actions" style="margin:0 0 12px"><button type="submit">'
                   + label + "</button></div></form>")
    return ('<section class="block"><h2 class="block__title">每日自动弹页'
            "<span>只控制提醒，不影响凭据</span></h2><div class=\"card card--pad\"><p style=\"margin:0 0 14px\">"
            + state + "</p>" + control
            + '<p class="note" style="margin-top:12px">无浏览器环境可在连接器里设环境变量 <code>' + PROMPT_ENV
            + "=0</code> 关闭自动弹页。</p></div></section>")


def _intro_page(token):
    # Pure HTML + inline SVG by design: the page CSP blocks scripts and external resources,
    # and the plain GET link keeps the one-time token unburned until a credential POST save.
    form_href = _esc("/?token=" + token + "&step=form")
    total_sources = len(creds.SOURCES)
    anon_sources = sum(
        1 for name in creds.SOURCES
        for info in (creds.source_info(name),)
        if info["kind"] == "none" or not info["required"] or info["anonymous_tools"]
    )
    body = f"""
  <ol class="steps" aria-label="设置步骤">
    <li class="now"><span class="num">01</span> 认识这个网关</li>
    <li><span class="sep">──</span> <span class="num">02</span> 填写凭据（可选）</li>
    <li><span class="sep">──</span> <span class="num">03</span> 重启连接器生效</li>
  </ol>

  <header>
    <p class="eyebrow">academic-research · MCP 学术检索网关</p>
    <h1>把 13 个学术与检索数据源，收进一个会规划的入口</h1>
    <p class="lede">面向学术问答与文献调研的 MCP 网关：先用<strong>离线规划</strong>确定主/备数据源、调用预算与停止条件，再由 Agent 按需调用真实检索工具——查论文、追引用、核对 DOI、找合法开放全文，而不是对每个库无差别各搜一遍。</p>
    <p class="tally">后端源 <b>{total_sources}</b>（11 学术 + 2 网页） · 工具 <b>58</b>（56 后端 + 2 网关） · 凭据 <b>零必填即可启动</b> · 运行时 <b>纯 Python</b></p>
  </header>

  <div class="cta-bar">
    <a class="btn" href="{form_href}">我已了解，进入凭据设置 →</a>
    <p class="cta-note">填 key、token 或联系邮箱都可以在这里完成；<strong>也可以全部留空直接进入下一步</strong>——{total_sources} 个源中有 {anon_sources} 个提供匿名工具。</p>
  </div>

  <section class="block" aria-labelledby="adv-title">
    <h2 class="block__title" id="adv-title">为什么用它统一检索<span>4 个直接收益 · 1 条已知边界</span></h2>
    <div class="matrix">
      <div class="cell">
        <div class="cell__head"><span class="cell__no">01</span><h3 class="cell__title">少打无效调用，省上下文</h3></div>
        <p class="cell__body">先离线生成计划（<code>academic_route</code> 本身不发上游请求），常态只调用 2～4 次后端工具，而不是把 8～10 个源的上百条重复题录塞进模型上下文。</p>
      </div>
      <div class="cell">
        <div class="cell__head"><span class="cell__no">02</span><h3 class="cell__title">避开慢源拖累，超预算硬止损</h3></div>
        <p class="cell__body">只查主源与必要的备选源，不被个别慢源（极端可达 200s）拖死整批请求；开启门禁后超 <code>max_backends</code> / <code>max_calls</code> 在上游前拦截。</p>
      </div>
      <div class="cell">
        <div class="cell__head"><span class="cell__no">03</span><h3 class="cell__title">不伪装失败，凭据可自助修复</h3></div>
        <p class="cell__body">缺凭据时返回带申请入口和配置命令的 <code>unconfigured</code>，绝不伪装成「搜到 0 篇」；新存 key 尚未生效会明确提示 <code>restart_required</code>。</p>
      </div>
      <div class="cell">
        <div class="cell__head"><span class="cell__no">04</span><h3 class="cell__title">少撞限流墙，故障不传染</h3></div>
        <p class="cell__body">按需调用减少匿名 429 与共享 IP 限流，也保护 Tavily / Serper 的计量额度。{total_sources} 个后端各自独立子进程运行，单一源故障不影响其余源。</p>
      </div>
    </div>
    <p class="boundary"><strong>已知取舍：</strong>默认计划聚焦 2～3 个优选源（按意图有硬上限），用部分极限查全率换取速度与干净上下文；日常检索足够，系统性综述式穷举需另行显式扩大范围。</p>
  </section>

  <section class="block" aria-labelledby="arch-title">
    <h2 class="block__title" id="arch-title">它是怎么工作的<span>简化链路图 · 一页看懂数据与凭据流向</span></h2>
    <figure class="fig" style="margin:0">
      <div class="diagram-scroll">
        <svg viewBox="0 0 1080 384" role="img" aria-labelledby="svg-title svg-desc" xmlns="http://www.w3.org/2000/svg">
          <title id="svg-title">academic-research 简化架构图</title>
          <desc id="svg-desc">检索主链路从 MCP 宿主经 AcademicGateway 网关（含离线规划与可选门禁）到 13 个后端子进程（内嵌统一 HTTP 层），再经 HTTPS 访问外部上游。下方凭据链路从本地配置页写入 credentials.json，重启后注入子进程。</desc>
          <defs>
            <marker id="arr-blue" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
              <path d="M 0 1 L 9 5 L 0 9 z" fill="#1B6CA8"/>
            </marker>
            <marker id="arr-ink" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
              <path d="M 0 1 L 9 5 L 0 9 z" fill="#4A657C"/>
            </marker>
            <marker id="arr-warn" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
              <path d="M 0 1 L 9 5 L 0 9 z" fill="#8A6100"/>
            </marker>
          </defs>

          <text x="24" y="20" font-family="ui-monospace, Consolas, monospace" font-size="11" letter-spacing="0.8" fill="#4A657C">DATA PLANE · 检索主链路</text>

          <rect x="24" y="86" width="176" height="104" rx="5" fill="#F1F5F8" stroke="#C9D8E4" stroke-width="1.5"/>
          <text x="112" y="122" text-anchor="middle" font-family="system-ui, 'Microsoft YaHei', sans-serif" font-size="15" font-weight="600" fill="#0F2740">MCP 宿主 / Agent</text>
          <text x="112" y="146" text-anchor="middle" font-family="system-ui, 'Microsoft YaHei', sans-serif" font-size="12" fill="#4A657C">Kimi · Claude · Cursor</text>
          <text x="112" y="168" text-anchor="middle" font-family="system-ui, 'Microsoft YaHei', sans-serif" font-size="12" fill="#4A657C">提出自然语言问题</text>

          <line x1="200" y1="138" x2="258" y2="138" stroke="#1B6CA8" stroke-width="2" marker-end="url(#arr-blue)"/>
          <text x="230" y="128" text-anchor="middle" font-family="ui-monospace, Consolas, monospace" font-size="11" fill="#1B6CA8">stdio</text>

          <rect x="266" y="34" width="296" height="212" rx="6" fill="#F7FAFC" stroke="#C9D8E4" stroke-width="1.5" stroke-dasharray="5 4"/>
          <text x="282" y="56" font-family="ui-monospace, Consolas, monospace" font-size="11" fill="#4A657C">网关主进程 · 工具聚合与规划门禁</text>

          <rect x="284" y="68" width="260" height="50" rx="4" fill="#FFFFFF" stroke="#1B6CA8" stroke-width="1.2"/>
          <text x="298" y="89" font-family="ui-monospace, Consolas, monospace" font-size="13" font-weight="600" fill="#0F2740">academic_route 离线规划</text>
          <text x="298" y="108" font-family="system-ui, 'Microsoft YaHei', sans-serif" font-size="11.5" fill="#4A657C">意图 · 主/备源 · 预算与停止条件（零上游请求）</text>

          <line x1="414" y1="118" x2="414" y2="134" stroke="#4A657C" stroke-width="1.5" marker-end="url(#arr-ink)"/>
          <text x="424" y="130" font-family="ui-monospace, Consolas, monospace" font-size="10.5" fill="#4A657C">plan_id</text>

          <rect x="284" y="138" width="260" height="94" rx="4" fill="#FFFFFF" stroke="#0F2740" stroke-width="1.8"/>
          <text x="298" y="164" font-family="ui-monospace, Consolas, monospace" font-size="14.5" font-weight="700" fill="#0F2740">AcademicGateway</text>
          <text x="298" y="186" font-family="system-ui, 'Microsoft YaHei', sans-serif" font-size="12" fill="#4A657C">58 工具聚合 · 工具名前缀 · 会话复用</text>
          <text x="298" y="209" font-family="system-ui, 'Microsoft YaHei', sans-serif" font-size="11.5" fill="#4A657C">route_decision 门禁（<tspan font-family="ui-monospace, Consolas, monospace" fill="#1B6CA8">ENFORCE=1</tspan> 时启用）</text>

          <line x1="562" y1="138" x2="622" y2="138" stroke="#1B6CA8" stroke-width="2" marker-end="url(#arr-blue)"/>
          <text x="592" y="128" text-anchor="middle" font-family="ui-monospace, Consolas, monospace" font-size="11" fill="#1B6CA8">stdio</text>
          <text x="592" y="160" text-anchor="middle" font-family="system-ui, 'Microsoft YaHei', sans-serif" font-size="10.5" fill="#4A657C">每次 1 个源</text>

          <rect x="630" y="34" width="236" height="212" rx="6" fill="#F7FAFC" stroke="#C9D8E4" stroke-width="1.5" stroke-dasharray="5 4"/>
          <text x="646" y="56" font-family="ui-monospace, Consolas, monospace" font-size="11" fill="#4A657C">13 个独立后端子进程 · 56 工具</text>

          <rect x="646" y="68" width="204" height="50" rx="4" fill="#FFFFFF" stroke="#C9D8E4" stroke-width="1.3"/>
          <text x="660" y="89" font-family="system-ui, 'Microsoft YaHei', sans-serif" font-size="13" font-weight="600" fill="#0F2740">11 个学术库适配器</text>
          <text x="660" y="108" font-family="ui-monospace, Consolas, monospace" font-size="10.5" fill="#4A657C">OpenAlex · S2 · PubMed · arXiv…</text>

          <rect x="646" y="126" width="204" height="42" rx="4" fill="#FFFFFF" stroke="#C9D8E4" stroke-width="1.3"/>
          <text x="660" y="152" font-family="system-ui, 'Microsoft YaHei', sans-serif" font-size="12.5" font-weight="600" fill="#0F2740">2 个网页搜索源：Tavily · Serper</text>

          <line x1="748" y1="168" x2="748" y2="180" stroke="#4A657C" stroke-width="1.5"/>
          <rect x="646" y="182" width="204" height="50" rx="4" fill="#EAF2F9" stroke="#1B6CA8" stroke-width="1.2"/>
          <text x="660" y="203" font-family="ui-monospace, Consolas, monospace" font-size="12.5" font-weight="600" fill="#0F2740">academic_http.py 共享层</text>
          <text x="660" y="222" font-family="system-ui, 'Microsoft YaHei', sans-serif" font-size="11" fill="#4A657C">内嵌各子进程：重试 · 限速 · 脱敏</text>

          <line x1="866" y1="138" x2="922" y2="138" stroke="#1B6CA8" stroke-width="2" marker-end="url(#arr-blue)"/>
          <text x="894" y="128" text-anchor="middle" font-family="ui-monospace, Consolas, monospace" font-size="11" fill="#1B6CA8">HTTPS</text>

          <rect x="930" y="86" width="130" height="104" rx="5" fill="#F1F5F8" stroke="#C9D8E4" stroke-width="1.5"/>
          <text x="995" y="120" text-anchor="middle" font-family="system-ui, 'Microsoft YaHei', sans-serif" font-size="14" font-weight="600" fill="#0F2740">外部上游 API</text>
          <text x="995" y="145" text-anchor="middle" font-family="system-ui, 'Microsoft YaHei', sans-serif" font-size="11.5" fill="#4A657C">学术接口 · 全文源</text>
          <text x="995" y="166" text-anchor="middle" font-family="system-ui, 'Microsoft YaHei', sans-serif" font-size="11.5" fill="#4A657C">网页搜索接口</text>

          <text x="24" y="290" font-family="ui-monospace, Consolas, monospace" font-size="11" letter-spacing="0.8" fill="#8A6100">CONFIG PLANE · 凭据链路（下一步进入）</text>

          <rect x="266" y="304" width="236" height="58" rx="5" fill="#FFFFFF" stroke="#8A6100" stroke-width="1.2"/>
          <text x="280" y="328" font-family="system-ui, 'Microsoft YaHei', sans-serif" font-size="13" font-weight="600" fill="#0F2740">本地配置页 academic_setup.py</text>
          <text x="280" y="348" font-family="ui-monospace, Consolas, monospace" font-size="11" fill="#4A657C">127.0.0.1:8765 · 一次性 token</text>

          <line x1="502" y1="333" x2="554" y2="333" stroke="#8A6100" stroke-width="1.6" stroke-dasharray="4 3" marker-end="url(#arr-warn)"/>

          <rect x="562" y="304" width="226" height="58" rx="5" fill="#FFFFFF" stroke="#8A6100" stroke-width="1.2"/>
          <text x="576" y="328" font-family="ui-monospace, Consolas, monospace" font-size="12.5" font-weight="600" fill="#0F2740">credentials.json</text>
          <text x="576" y="348" font-family="system-ui, 'Microsoft YaHei', sans-serif" font-size="11.5" fill="#4A657C">~/.academic-research/（0600）</text>

          <path d="M 788 333 H 840 V 254" fill="none" stroke="#8A6100" stroke-width="1.6" stroke-dasharray="4 3" marker-end="url(#arr-warn)"/>
          <text x="834" y="284" text-anchor="end" font-family="system-ui, 'Microsoft YaHei', sans-serif" font-size="11.5" fill="#8A6100">重启连接器后作为环境变量注入子进程</text>
        </svg>
      </div>
      <figcaption class="legend">
        <span><i></i>检索调用流（stdio MCP / HTTPS）</span>
        <span><i class="dash"></i>凭据写入与环境注入（需重启连接器）</span>
        <span>横向窄屏可左右滑动看图</span>
      </figcaption>
    </figure>
    <div class="flow-notes">
      <p><b>① 先计划，不盲搜</b>计划只是检索策略，本身不是证据；结论必须来自后端真实返回。</p>
      <p><b>② 一次调用只打一个源</b>跨源交叉核对由 Agent 按主/备计划分次执行，网关不做全源并发合并。</p>
      <p><b>③ 凭据与程序目录分离</b>本说明页不读取也不提交任何 key；保存凭据后需重启 MCP 连接器。</p>
    </div>
  </section>

  <div class="cta-bar cta-bar--bottom">
    <a class="btn" href="{form_href}">进入下一步：填写凭据 →</a>
    <p class="cta-note">进入后按需填写 API key / token 和联系邮箱；也可以直接保存（留空不覆盖已存值），并设置是否保留每日自动提醒。</p>
  </div>

  <footer class="foot">
    <p>安全边界：本页仅在本机回环地址 <code>127.0.0.1</code> 提供，链接带一次性访问参数，不写入日志，浏览器与外部链接之间不带 Referer。</p>
    <p>若只想临时关闭提醒而不填任何凭据，进入下一步页面顶部也可设置「不再自动弹出」。</p>
  </footer>
"""
    return _page(body, title="academic-research 使用说明", extra_style=_INTRO_STYLE)


def _transfer_section(token):
    hidden_token = '<input type="hidden" name="token" value="' + _esc(token) + '">'
    pw_attrs = ('type="password" inputmode="numeric" pattern="[0-9]{6}" minlength="6" '
                'maxlength="6" autocomplete="off" required')
    btn_style = 'style="width:15.5rem;max-width:100%"'
    return (
        '<section class="block"><h2 class="block__title">导入 / 导出凭据'
        "<span>6 位密码加密备份 · 不在网页显示已存值 · 操作后本页保持打开</span></h2>"
        '<div class="card card--pad">'
        '<form method="post" action="/">' + hidden_token
        + '<input type="hidden" name="action" value="export_credentials">'
        f'<label class="field"><span class="field__name">设置 6 位数字导出密码</span>'
        f'<input name="export_password" {pw_attrs} placeholder="6 位数字（0-9）"></label>'
        f'<label class="field" style="margin-top:12px"><span class="field__name">再次输入确认</span>'
        f'<input name="export_password_confirm" {pw_attrs} placeholder="再输一次确认"></label>'
        '<div class="actions" style="margin:16px 0 6px">'
        f'<button type="submit" {btn_style}>加密导出凭据（.json）</button>'
        "<p>导出非空凭据字段，加密后仍是 .json 文件。</p></div></form>"
        '<p class="note" style="margin:8px 0 24px;padding-bottom:22px;border-bottom:1px solid var(--rule)">'
        "加密方式：PBKDF2-SHA256（20 万次迭代）派生密钥 + AES-256-GCM 认证加密，"
        "<strong>导出文件中不含明文密钥</strong>，忘记密码无法找回。6 位数字密码只有 100 万种组合，"
        "请务必把密码和导出文件分开保管，迁移完成后及时删除下载文件。密码与导出内容均不会在网页回显。</p>"
        '<form method="post" action="/" enctype="multipart/form-data">' + hidden_token
        + '<input type="hidden" name="action" value="import_credentials">'
        '<label class="field"><span class="field__name">选择本页加密导出的 .json 文件</span>'
        '<input type="file" name="import_file" accept=".json,application/json" required></label>'
        f'<label class="field" style="margin-top:12px"><span class="field__name">输入导出时的 6 位数字密码</span>'
        f'<input name="import_password" {pw_attrs} placeholder="6 位数字密码"></label>'
        f'<div class="actions" style="margin:16px 0 6px"><button type="submit" {btn_style}>解密并导入（.json）</button>'
        "<p>密码正确才解密并合并：未列出的字段保持原值。</p></div></form>"
        '<p class="note" style="margin-top:10px">密码错误、文件被篡改或未加密文件都会整批拒绝、不写入任何内容；解密后还会再次整体校验字段名与格式，'
        "不会写一半；若 OpenAIRE token 变更会自动清理旧轮换缓存。导入成功后凭据已写入存储，"
        "<strong>重启 MCP 连接器即生效</strong>；导入与导出均不会烧毁本次页面链接。</p>"
        "</div></section>"
    )


def _check_section(report):
    counts = report["counts"]
    secondary = (
        "验证通过 " + str(counts["ok"]) + " · 已填写未在线验证 " + str(counts["stored_only"])
        + " · 可选未填 " + str(counts["missing_optional"]) + " · 无需凭据 " + str(counts["no_cred"])
    )
    note_parts = [
        "仅对有效凭据做最小请求验证：Serper 与 Tavily 各消耗约 1 次基础搜索额度；网络超时或源站限流（HTTP 429/5xx）会标为「暂时无法确认」，不会误判为 key 无效。"
    ]
    if report["used_overrides"]:
        note_parts.append("本次检查包含了表单里新填写但未保存的值；检查通过也不会自动写入，确认后仍需点「保存并关闭」。")
    else:
        note_parts.append("本次检查基于已保存的凭据。")
    rows_html = []
    for row in report["rows"]:
        apply = (
            '<a class="apply" href="' + _esc(row["apply_url"]) + '" target="_blank" '
            'rel="noopener noreferrer">申请入口 ↗</a>'
        ) if row["apply_url"] else ""
        rows_html.append(
            '<tr><td class="src">' + _esc(row["label"]) + '</td><td><span class="pill pill--'
            + _esc(row["tone"]) + '">' + _esc(row["status_text"])
            + "</span></td><td>" + _esc(row["detail"]) + apply + "</td></tr>"
        )
    stats = (
        '<div class="report__sum">'
        '<div class="report__stat report__stat--must">源站判定无效<b>' + str(counts["invalid"]) + "</b></div>"
        '<div class="report__stat report__stat--must">必需凭据缺失<b>' + str(counts["missing_required"]) + "</b></div>"
        '<div class="report__stat report__stat--must">格式错误<b>' + str(counts["format_error"]) + "</b></div>"
        '<div class="report__stat report__stat--warn">暂时无法确认<b>' + str(counts["unverified"]) + "</b></div>"
        "</div>"
    )
    return (
        '<section id="check-results"><div class="report">'
        '<div class="report__head"><h2 class="report__title">在线检查报告</h2>'
        '<span class="report__tag">只读结果 · 未写入存储</span></div>'
        + stats +
        '<p class="report__sub">' + _esc(secondary) + "</p>"
        '<div class="report__note"><strong>仍可继续填写 token / key：</strong>'
        "每次检查后输入框会清空、不回显密钥；请到下方「凭据设置」输入框重新填入，"
        '再点「保存并关闭」才会写入（点「检查」只验证、不保存）。</div>'
        '<div class="rtable-wrap"><table class="rtable">'
        "<thead><tr><th>源</th><th>检查结果</th><th>说明（问题源排在最前，密钥不回显）</th></tr></thead>"
        "<tbody>" + "".join(rows_html) + "</tbody></table></div>"
        '<div class="report__foot"><a href="#cred-form"><strong>↓ 跳到下方凭据填写区继续填写 / 保存</strong></a>'
        '<p style="margin:4px 0 0;font-size:.76rem;color:var(--ink-2)">'
        + _esc("".join(note_parts)) + "</p></div>"
        "</div></section>"
    )


def _form_page(token, notice="", check_report=None):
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
        + '</b></p><p class="note back-link"><a href="/?token='
        + _esc(token) + '">← 返回网关介绍与架构说明</a></p></header>'
        + ('<p class="tally">' + _esc(notice) + "</p>" if notice else "")
        + (_check_section(check_report) if check_report is not None else "")
        + '<form method="post" action="/" id="cred-form" class="cred-form">'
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
        '<button type="submit" class="secondary" formnovalidate name="action" value="check_credentials">检查凭据（在线验证）</button>'
        "<p>提交后本页面自动关闭，本次页面链接失效；刚保存的 API key 和 token 不受影响。"
        "点「检查」则验证已保存及本次新填的 key/token 哪些缺失或无效，不写盘、不关页。</p></div></form>"
        + _transfer_section(token)
        + _prompt_section(token)
        + '<section class="notes"><h2>这个 email 会发给谁</h2>'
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

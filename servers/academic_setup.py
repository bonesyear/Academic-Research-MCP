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
import re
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
.lang-bar{display:inline-flex;gap:0;margin:0 0 14px;font-family:var(--mono);font-size:.75rem}
.lang-btn{display:inline-block;padding:3px 12px;line-height:1.6;border:1px solid var(--rule);
background:var(--card);color:var(--ink-2);text-decoration:none}
.lang-btn:first-child{border-radius:99px 0 0 99px}
.lang-btn:last-child{border-radius:0 99px 99px 0;border-left:0}
.lang-btn--on{background:var(--ink);border-color:var(--ink);color:#fff}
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
            lang = _lang(params)
            step = (params.get("step") or [""])[0]
            if step == "form":
                self._send(200, _form_page(self.server.token, lang=lang))
            else:
                self._send(200, _intro_page(self.server.token, lang=lang))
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
                self._send(413, _error_sheet(413, "请求体为空或过大。", "Request body is empty or too large."))
                return
            body_bytes = self.rfile.read(length)
            content_type = self.headers.get("Content-Type") or ""
            files = {}
            if content_type.split(";", 1)[0].strip().lower() == "multipart/form-data":
                parsed_body = _parse_multipart(content_type, body_bytes)
                if parsed_body is None:
                    self._send(400, _error_sheet(
                        400, "上传请求格式不正确，未做任何更改。",
                        "Malformed upload request; nothing was changed."))
                    return
                params, files = parsed_body
            else:
                raw = body_bytes.decode("utf-8", errors="replace")
                params = urllib.parse.parse_qs(raw, keep_blank_values=True)
            lang = _lang(params)
            if not self._authorized(params):
                self._send(403, _error_sheet(
                    403, "链接访问参数缺失或不符，或本页已关闭；请重新运行 setup 命令获取新链接。",
                    "Missing or invalid link token, or this page is already closed; run setup again for a fresh link.",
                    lang))
                return
            self.server.last_request = time.monotonic()
            action = (params.get("action") or [""])[0]
            if action in ("prompt_off", "prompt_on"):
                # The switch action never carries credential fields and never burns the token.
                if files or not _only_fields(params, ["action", "token"]):
                    self._send(400, _error_sheet(400, "不支持的字段。", "Unsupported fields.", lang))
                    return
                try:
                    notice = _set_prompt_disabled(action == "prompt_off", lang=lang)
                except OSError:
                    self._send(500, _error_sheet(
                        500, "开关标记写入失败，未做任何更改；本页仍有效，请重试。",
                        "Failed to write the switch marker; nothing changed and this page is still valid. Retry.",
                        lang))
                    return
                self._send(200, _form_page(self.server.token, notice, lang=lang))
                return
            if action == "export_credentials":
                # Download-only encrypted export: never renders values into HTML and never burns the token.
                if (files or not _only_fields(
                        params, ["action", "export_password", "export_password_confirm", "token"])):
                    self._send(400, _error_sheet(400, "不支持的字段。", "Unsupported fields.", lang))
                    return
                password = params["export_password"][0]
                confirm = params["export_password_confirm"][0]
                if password != confirm:
                    self._send(400, _error_sheet(
                        400, "两次输入的密码不一致，未导出任何内容。",
                        "The two passwords do not match; nothing was exported.", lang))
                    return
                if not creds.valid_export_password(password):
                    self._send(400, _error_sheet(
                        400, "导出密码必须是恰好 6 位数字（0-9），未导出任何内容。",
                        "The export password must be exactly 6 digits (0-9); nothing was exported.", lang))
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
                if (not _only_fields(params, ["action", "import_password", "token"])
                        or sorted(files) != ["import_file"]
                        or len(files["import_file"]) != 1):
                    self._send(400, _error_sheet(
                        400, "请选择一个 .json 凭据文件并输入对应的 6 位数字密码，不要附带其他字段。",
                        "Choose a .json credential file and enter its 6-digit password, with no extra fields.",
                        lang))
                    return
                password = params["import_password"][0]
                file_bytes = files["import_file"][0]
                if not file_bytes.strip():
                    self._send(400, _error_sheet(
                        400, "未选择文件或所选文件为空，未写入任何凭据。",
                        "No file selected or the selected file is empty; no credentials were written.", lang))
                    return
                if not creds.valid_export_password(password):
                    self._send(400, _error_sheet(
                        400, "导入密码必须是恰好 6 位数字（0-9），未写入任何凭据。",
                        "The import password must be exactly 6 digits (0-9); nothing was written.", lang))
                    return
                try:
                    data = json.loads(file_bytes.decode("utf-8-sig"))
                except (UnicodeDecodeError, ValueError):
                    self._send(400, _error_sheet(
                        400, "导入失败：所选文件不是有效的 JSON，未写入任何凭据。",
                        "Import failed: the selected file is not valid JSON; nothing was written.", lang))
                    return
                try:
                    inner = creds.decrypt_export(data, password)
                except ValueError:
                    self._send(400, _error_sheet(
                        400, "解密失败：密码不正确、文件内容不完整/被篡改，"
                             "或不是本页加密导出的 .json 文件；本次未写入任何凭据（密码与输入内容不在此显示）。",
                        "Decryption failed: wrong password, incomplete/tampered content, or not an encrypted "
                        ".json file exported by this page. Nothing was written (passwords and inputs are never shown).",
                        lang))
                    return
                try:
                    applied, changed = creds.apply_import(inner)
                except ValueError:
                    self._send(400, _error_sheet(
                        400, "导入失败：解密后的内容含有不支持的字段名、值不是字符串、"
                             "含控制字符、邮箱格式不正确或无有效凭据；本次未写入任何凭据（输入值不在此显示）。",
                        "Import failed: decrypted content has unsupported field names, non-string values, "
                        "control characters, invalid emails or no usable credentials. Nothing was written "
                        "(input values are not shown).", lang))
                    return
                except OSError:
                    # Like form save: a failed write keeps the token valid and never burns cache.
                    self._send(500, _error_sheet(
                        500, "凭据写入失败，未保存任何内容；本页仍有效，请检查权限后重试。",
                        "Failed to write credentials; nothing was saved. This page is still valid — check permissions and retry.",
                        lang))
                    return
                notice = _t(
                    lang,
                    f"已从文件导入并写入凭据存储：处理 {applied} 个非空字段，其中 {changed} 项写入了新值；"
                    "未包含或留空的字段保持原值。本页未关闭，重启 MCP 连接器后新凭据生效。",
                    f"Imported from file into the credential store: {applied} non-empty fields processed, "
                    f"{changed} updated with new values; omitted or blank fields kept their values. "
                    "This page stays open; restart the MCP connector for new credentials to take effect.",
                )
                self._send(200, _form_page(self.server.token, notice, lang=lang))
                return
            if action == "check_credentials":
                # Online check: reads store + non-empty form inputs in memory, never saves,
                # never touches OpenAIRE cache and never burns the page token.
                allowed = set(creds.writable_names()) | {"action", "token", "lang"}
                if files or any(k not in allowed for k in params) or any(
                        len(values) != 1 for values in params.values()):
                    self._send(400, _error_sheet(
                        400, "不支持的字段或重复的表单字段，未执行检查。",
                        "Unsupported or duplicate form fields; check was not run.", lang))
                    return
                submitted = {
                    name: params[name][0].strip()
                    for name in creds.writable_names()
                    if params.get(name) and params[name][0].strip()
                }
                try:
                    report = creds.check_credentials(overrides=submitted)
                except Exception:
                    self._send(500, _error_sheet(
                        500, "在线检查未能完成，未写入任何凭据；本页仍有效，请稍后重试。",
                        "The online check could not complete; nothing was written and this page is still valid. Retry later.",
                        lang))
                    return
                notice = _t(
                    lang,
                    "已完成在线检查：结果按「无效 / 缺失 / 无法确认」优先排列在下方，未写入任何凭据。",
                    "Online check finished: results are ordered below with invalid / missing / unconfirmed first. "
                    "Nothing was written.",
                )
                self._send(200, _form_page(self.server.token, notice, check_report=report, lang=lang))
                return
            allowed = set(creds.writable_names())
            unknown = sorted(k for k in params if k not in allowed and k not in ("token", "lang"))
            if unknown:
                self._send(400, _page(_sheet(
                    "<h1>400</h1><p>" + _t(lang, "不支持的字段：", "Unsupported fields: ")
                    + _esc(", ".join(unknown)) + "</p>"), lang=lang))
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
                self._send(400, _error_sheet(
                    400, "输入格式不正确（凭据含控制字符，或联系邮箱格式不正确），"
                         "本次未写入任何凭据，页面链接仍有效。",
                    "Invalid input format (control characters in a credential or invalid email format); "
                    "nothing was written and this page link still works.", lang))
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
                self._send(500, _error_sheet(
                    500, "凭据写入失败，未保存任何内容；本页仍可提交，请检查权限后重试。",
                    "Failed to write credentials; nothing was saved. You can still submit on this page — "
                    "check permissions and retry.", lang))
                return
            if openaire_changed:
                # An unchanged OpenAIRE token keeps its rotated cache, which is still newer.
                creds.invalidate_openaire_token_cache()
            self.server.token = ""  # one-time: the next request is rejected
            self._send(200, _done_page(lang=lang))
            threading.Thread(target=self.server.shutdown, daemon=True).start()
        except (TimeoutError, OSError):
            self.close_connection = True


def _esc(value):
    return html.escape(str(value), quote=True)


def _sheet(body):
    return '<div class="card card--pad">' + body + "</div>"


def _t(lang, zh, en):
    return en if lang == "en" else zh


def _lang(params):
    values = params.get("lang") or []
    return "en" if len(values) == 1 and values[0] == "en" else "zh"


def _lang_qs(lang):
    return "&lang=en" if lang == "en" else ""


def _lang_input(lang):
    return '<input type="hidden" name="lang" value="en">' if lang == "en" else ""


def _only_fields(params, expected):
    keys = set(params)
    return (set(expected) <= keys <= (set(expected) | {"lang"})
            and all(len(values) == 1 for values in params.values()))


def _lang_bar(token, lang, step=""):
    base = "/?token=" + token + ("&step=form" if step == "form" else "")
    is_zh = lang != "en"
    zh_cls = " lang-btn--on" if is_zh else ""
    en_cls = " lang-btn--on" if not is_zh else ""
    zh_cur = "true" if is_zh else "false"
    en_cur = "true" if not is_zh else "false"
    zh_href, en_href = _esc(base), _esc(base + "&lang=en")
    return (
        '<div style="text-align:right"><span class="lang-bar" role="group" aria-label="Language / 语言">'
        f'<a class="lang-btn{zh_cls}" href="{zh_href}" hreflang="zh-CN" aria-current="{zh_cur}">中文</a>'
        f'<a class="lang-btn{en_cls}" href="{en_href}" hreflang="en" aria-current="{en_cur}">English</a>'
        "</span></div>"
    )


def _error_sheet(code, zh_text, en_text, lang="zh"):
    return _page(
        _sheet("<h1>" + str(code) + "</h1><p>" + _esc(_t(lang, zh_text, en_text)) + "</p>"),
        title=f"{code} · academic-research", lang=lang,
    )


def _page(body, title=None, extra_style="", lang="zh"):
    if title is None:
        title = "academic-research Credential Setup" if lang == "en" else "academic-research 凭据设置"
    return (
        "<!doctype html><html lang=\"" + ("en" if lang == "en" else "zh-CN") + "\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
        "<meta name=\"referrer\" content=\"no-referrer\">"
        "<title>" + _esc(title) + "</title>"
        "<style>" + _STYLE + extra_style + "</style></head><body>"
        '<main class="slip">' + body + "</main></body></html>"
    )


def _state_label(info, state, lang="zh"):
    if info["kind"] == "none":
        return _t(lang, "无需凭据", "No credential needed")
    if state == "ready":
        return _t(lang, "已配置", "Configured")
    if info["required"]:
        return _t(lang, "未配置（必需）", "Not set (required)")
    return _t(lang, "未配置（可选）", "Not set (optional)")


def _row(info, state, lang="zh"):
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
        need = _t(lang, "需要 contact email", "Requires contact email")
    else:
        need = _t(lang, "需要 key", "Key required") if info["required"] else _t(lang, "可选 key", "Optional key")
    field = ""
    if kind == "key":
        env = info["env"][0]
        field = ('<label class="field"><span class="field__name">' + _esc(env) + "</span>"
                 '<input type="text" name="' + _esc(env) + '" autocomplete="off" '
                 'spellcheck="false"></label>')
    elif kind == "email":
        field = '<p class="note">' + _t(lang, "由上方 contact email 提供", "Provided by the contact email above") + "</p>"
    notes = []
    if info["anonymous_tools"]:
        notes.append(_t(lang, "无 key 时仍可用：", "Works without a key: ") + ", ".join(info["anonymous_tools"]))
    if info["email_helps"]:
        notes.append(_t(lang, "contact email 对它有帮助", "Contact email helps this source"))
    if info["backend"] == "pubmed":
        notes.append(_t(
            lang,
            "无 key 也能正常检索 PubMed：NCBI 限速约 3 次/秒（填免费 key 后约 10 次/秒），"
            "日常检索每次仅 1–2 个请求，实测有/无 key 耗时差别很小，仅多路并发齐发时无 key "
            "略慢约 1 秒以内。此项留空不会触发每日自动弹页。",
            "PubMed works fine without a key: NCBI allows ~3 requests/s (~10/s with a free key). "
            "Typical searches make only 1–2 requests, so with/without a key latency differs little "
            "(under ~1s even when firing parallel requests). Leaving this blank never triggers the daily prompt.",
        ))
    sep = "；" if lang != "en" else "; "
    note = '<p class="note">' + _esc(sep.join(notes)) + "</p>" if notes else ""
    apply = ('<a class="apply" href="' + _esc(info["apply_url"]) + '" target="_blank" '
             'rel="noopener noreferrer">' + _t(lang, "申请入口", "Apply") + "</a>") if info["apply_url"] else ""
    return (
        '<div class="row row--' + tone + '"><span class="row__tab" aria-hidden="true"></span>'
        '<div class="row__body"><div class="row__head"><h3 class="row__name">'
        + _esc(info["label"]) + '</h3><span class="badge badge--' + tone + '">'
        + _esc(_state_label(info, state, lang)) + "</span>"
        + ('<span class="need">' + _esc(need) + "</span>" if need else "")
        + apply + "</div>" + field + note + "</div></div>"
    )


def _prompt_section(token, lang="zh"):
    off_by_env = _prompt_off_by_env()
    off = _prompt_disabled()
    state = (
        (_t(lang, "当前：<strong>已关闭</strong>", "Status: <strong>Off</strong>")) if off else
        (_t(lang, "当前：<strong>开启</strong>（除 PubMed 可选 key 外还有未填写的字段时，每天第一次调用工具"
                   "自动打开本页一次；仅 PubMed 未填不会弹页）",
               "Status: <strong>On</strong> (opens once on the first tool call of the day while fields "
               "other than PubMed's optional key are blank; PubMed alone never triggers it)"))
    )
    if off_by_env:
        control = ('<p class="note">' + _t(lang, "环境变量 ", "Environment variable ") + "<code>" + PROMPT_ENV
                   + _t(lang, "=0</code> 正在强制关闭，页面按钮不会改变它。</p>",
                        "=0</code> is forcing it off; page buttons cannot change this.</p>"))
    else:
        if off:
            action, label = "prompt_on", _t(lang, "重新开启每日提醒", "Turn daily prompt back on")
        else:
            action, label = "prompt_off", _t(lang, "不再自动弹出", "Stop auto-popping")
        control = ('<form method="post" action="/">'
                   '<input type="hidden" name="token" value="' + _esc(token) + '">'
                   + _lang_input(lang) +
                   '<input type="hidden" name="action" value="' + action + '">'
                   '<div class="actions" style="margin:0 0 12px"><button type="submit">'
                   + label + "</button></div></form>")
    return ('<section class="block"><h2 class="block__title">' + _t(lang, "每日自动弹页", "Daily auto-prompt")
            + "<span>" + _t(lang, "只控制提醒，不影响凭据", "Controls reminders only; never touches credentials")
            + "</span></h2><div class=\"card card--pad\"><p style=\"margin:0 0 14px\">"
            + state + "</p>" + control
            + '<p class="note" style="margin-top:12px">'
            + _t(lang, "无浏览器环境可在连接器里设环境变量 ", "In headless setups set ")
            + "<code>" + PROMPT_ENV + _t(lang, "=0</code> 关闭自动弹页。</p>", "=0</code> on the connector to disable the prompt.")
            + "</p></div></section>")


def _intro_page(token, lang="zh"):
    # Pure HTML + inline SVG by design: the page CSP blocks scripts and external resources,
    # and the plain GET link keeps the one-time token unburned until a credential POST save.
    form_href = _esc("/?token=" + token + "&step=form" + _lang_qs(lang))
    total_sources = len(creds.SOURCES)
    anon_sources = sum(
        1 for name in creds.SOURCES
        for info in (creds.source_info(name),)
        if info["kind"] == "none" or not info["required"] or info["anonymous_tools"]
    )
    body = f"""
  {_lang_bar(token, lang)}
  <ol class="steps" aria-label="{_t(lang, '设置步骤', 'Setup steps')}">
    <li class="now"><span class="num">01</span> {_t(lang, '认识这个网关', 'Meet the gateway')}</li>
    <li><span class="sep">──</span> <span class="num">02</span> {_t(lang, '填写凭据（可选）', 'Enter credentials (optional)')}</li>
    <li><span class="sep">──</span> <span class="num">03</span> {_t(lang, '重启连接器生效', 'Restart connector to apply')}</li>
  </ol>

  <header>
    <p class="eyebrow">{_t(lang, 'academic-research · MCP 学术检索网关', 'academic-research · Academic Search MCP Gateway')}</p>
    <h1>{_t(lang, '把 13 个学术与检索数据源，收进一个会规划的入口', '13 scholarly and web sources behind one planning entry point')}</h1>
    <p class="lede">{_t(lang, '面向学术问答与文献调研的 MCP 网关：先用<strong>离线规划</strong>确定主/备数据源、调用预算与停止条件，再由 Agent 按需调用真实检索工具——查论文、追引用、核对 DOI、找合法开放全文，而不是对每个库无差别各搜一遍。',
        'An MCP gateway for academic Q&amp;A and literature research: it first builds an <strong>offline plan</strong> for primary/fallback sources, call budgets and stop conditions, then the agent calls real search tools as needed — papers, citations, DOIs and legal open-access full text — instead of querying every database indiscriminately.')}</p>
    <p class="tally">{_t(lang, '后端源', 'Backends')} <b>{total_sources}</b>{_t(lang, '（11 学术 + 2 网页）', ' (11 scholarly + 2 web)')} · {_t(lang, '工具', 'Tools')} <b>58</b>{_t(lang, '（56 后端 + 2 网关）', ' (56 backend + 2 gateway)')} · {_t(lang, '凭据', 'Credentials')} <b>{_t(lang, '零必填即可启动', 'zero required to start')}</b> · {_t(lang, '运行时', 'Runtime')} <b>{_t(lang, '纯 Python', 'pure Python')}</b></p>
  </header>

  <div class="cta-bar">
    <a class="btn" href="{form_href}">{_t(lang, '我已了解，进入凭据设置 →', 'Got it — open credential setup →')}</a>
    <p class="cta-note">{_t(lang, f'填 key、token 或联系邮箱都可以在这里完成；<strong>也可以全部留空直接进入下一步</strong>——{total_sources} 个源中有 {anon_sources} 个提供匿名工具。',
        f'Enter keys, tokens or a contact email here, or <strong>leave everything blank and continue</strong> — {anon_sources} of the {total_sources} sources offer anonymous tools.')}</p>
  </div>

  <section class="block" aria-labelledby="adv-title">
    <h2 class="block__title" id="adv-title">{_t(lang, '为什么用它统一检索', 'Why use it for unified search')}<span>{_t(lang, '4 个直接收益 · 1 条已知边界', '4 direct benefits · 1 known trade-off')}</span></h2>
    <div class="matrix">
      <div class="cell">
        <div class="cell__head"><span class="cell__no">01</span><h3 class="cell__title">{_t(lang, '少打无效调用，省上下文', 'Fewer wasted calls, smaller context')}</h3></div>
        <p class="cell__body">{_t(lang, '先离线生成计划（<code>academic_route</code> 本身不发上游请求），常态只调用 2～4 次后端工具，而不是把 8～10 个源的上百条重复题录塞进模型上下文。',
            'Planning runs offline (<code>academic_route</code> makes zero upstream calls); typical answers need only 2–4 backend calls instead of flooding model context with hundreds of duplicate records from 8–10 sources.')}</p>
      </div>
      <div class="cell">
        <div class="cell__head"><span class="cell__no">02</span><h3 class="cell__title">{_t(lang, '避开慢源拖累，超预算硬止损', 'Avoid slow sources, hard budget caps')}</h3></div>
        <p class="cell__body">{_t(lang, '只查主源与必要的备选源，不被个别慢源（极端可达 200s）拖死整批请求；开启门禁后超 <code>max_backends</code> / <code>max_calls</code> 在上游前拦截。',
            'Query primary and necessary fallback sources instead of letting one slow source (up to 200s in extreme cases) stall the batch; with the guard enabled, <code>max_backends</code> / <code>max_calls</code> caps are enforced before any upstream request.')}</p>
      </div>
      <div class="cell">
        <div class="cell__head"><span class="cell__no">03</span><h3 class="cell__title">{_t(lang, '不伪装失败，凭据可自助修复', 'Honest failures, self-service fixes')}</h3></div>
        <p class="cell__body">{_t(lang, '缺凭据时返回带申请入口和配置命令的 <code>unconfigured</code>，绝不伪装成「搜到 0 篇」；新存 key 尚未生效会明确提示 <code>restart_required</code>。',
            'Missing credentials return <code>unconfigured</code> with an apply link and setup command — never disguised as "0 results"; newly saved keys that are not live yet clearly report <code>restart_required</code>.')}</p>
      </div>
      <div class="cell">
        <div class="cell__head"><span class="cell__no">04</span><h3 class="cell__title">{_t(lang, '少撞限流墙，故障不传染', 'Fewer rate limits, isolated faults')}</h3></div>
        <p class="cell__body">{_t(lang, f'按需调用减少匿名 429 与共享 IP 限流，也保护 Tavily / Serper 的计量额度。{total_sources} 个后端各自独立子进程运行，单一源故障不影响其余源。',
            f'On-demand calls cut anonymous 429s and shared-IP throttling and protect Tavily / Serper metered quotas. Each of the {total_sources} backends runs in its own subprocess, so one failure does not spread.')}</p>
      </div>
    </div>
    <p class="boundary"><strong>{_t(lang, '已知取舍：', 'Known trade-off: ')}</strong>{_t(lang, '默认计划聚焦 2～3 个优选源（按意图有硬上限），用部分极限查全率换取速度与干净上下文；日常检索足够，系统性综述式穷举需另行显式扩大范围。',
        'Default plans focus on 2–3 preferred sources (with hard per-intent caps), trading some exhaustive recall for speed and clean context. Enough for everyday search; systematic-review exhaustiveness needs an explicit wider scope.')}</p>
  </section>

  <section class="block" aria-labelledby="arch-title">
    <h2 class="block__title" id="arch-title">{_t(lang, '它是怎么工作的', 'How it works')}<span>{_t(lang, '简化链路图 · 一页看懂数据与凭据流向', 'Simplified diagram · data and credential flow at a glance')}</span></h2>
    <figure class="fig" style="margin:0">
      <div class="diagram-scroll">
        <svg viewBox="0 0 1080 384" role="img" aria-labelledby="svg-title svg-desc" xmlns="http://www.w3.org/2000/svg">
          <title id="svg-title">{_t(lang, 'academic-research 简化架构图', 'academic-research simplified architecture')}</title>
          <desc id="svg-desc">{_t(lang, '检索主链路从 MCP 宿主经 AcademicGateway 网关（含离线规划与可选门禁）到 13 个后端子进程（内嵌统一 HTTP 层），再经 HTTPS 访问外部上游。下方凭据链路从本地配置页写入 credentials.json，重启后注入子进程。',
              'The search path goes from an MCP host through AcademicGateway (offline planner and optional guard) to 13 backend subprocesses (with the shared HTTP layer) and out over HTTPS. Below, credentials go from the local setup page into credentials.json and are injected after restart.')}</desc>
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

          <text x="24" y="20" font-family="ui-monospace, Consolas, monospace" font-size="11" letter-spacing="0.8" fill="#4A657C">{_t(lang, 'DATA PLANE · 检索主链路', 'DATA PLANE · RETRIEVAL PATH')}</text>

          <rect x="24" y="86" width="176" height="104" rx="5" fill="#F1F5F8" stroke="#C9D8E4" stroke-width="1.5"/>
          <text x="112" y="122" text-anchor="middle" font-family="system-ui, 'Microsoft YaHei', sans-serif" font-size="{_t(lang, '15', '14')}" font-weight="600" fill="#0F2740">{_t(lang, 'MCP 宿主 / Agent', 'MCP Host / Agent')}</text>
          <text x="112" y="146" text-anchor="middle" font-family="system-ui, 'Microsoft YaHei', sans-serif" font-size="12" fill="#4A657C">Kimi · Claude · Cursor</text>
          <text x="112" y="168" text-anchor="middle" font-family="system-ui, 'Microsoft YaHei', sans-serif" font-size="{_t(lang, '12', '11.5')}" fill="#4A657C">{_t(lang, '提出自然语言问题', 'Asks a question')}</text>

          <line x1="200" y1="138" x2="258" y2="138" stroke="#1B6CA8" stroke-width="2" marker-end="url(#arr-blue)"/>
          <text x="230" y="128" text-anchor="middle" font-family="ui-monospace, Consolas, monospace" font-size="11" fill="#1B6CA8">stdio</text>

          <rect x="266" y="34" width="296" height="212" rx="6" fill="#F7FAFC" stroke="#C9D8E4" stroke-width="1.5" stroke-dasharray="5 4"/>
          <text x="282" y="56" font-family="ui-monospace, Consolas, monospace" font-size="11" fill="#4A657C">{_t(lang, '网关主进程 · 工具聚合与规划门禁', 'Gateway process · tools &amp; plan guard')}</text>

          <rect x="284" y="68" width="260" height="50" rx="4" fill="#FFFFFF" stroke="#1B6CA8" stroke-width="1.2"/>
          <text x="298" y="89" font-family="ui-monospace, Consolas, monospace" font-size="{_t(lang, '13', '12.5')}" font-weight="600" fill="#0F2740">{_t(lang, 'academic_route 离线规划', 'academic_route offline plan')}</text>
          <text x="298" y="108" font-family="system-ui, 'Microsoft YaHei', sans-serif" font-size="{_t(lang, '11.5', '11')}" fill="#4A657C">{_t(lang, '意图 · 主/备源 · 预算与停止条件（零上游请求）', 'Intent · sources · budget · stops')}</text>

          <line x1="414" y1="118" x2="414" y2="134" stroke="#4A657C" stroke-width="1.5" marker-end="url(#arr-ink)"/>
          <text x="424" y="130" font-family="ui-monospace, Consolas, monospace" font-size="10.5" fill="#4A657C">plan_id</text>

          <rect x="284" y="138" width="260" height="94" rx="4" fill="#FFFFFF" stroke="#0F2740" stroke-width="1.8"/>
          <text x="298" y="164" font-family="ui-monospace, Consolas, monospace" font-size="14.5" font-weight="700" fill="#0F2740">AcademicGateway</text>
          <text x="298" y="186" font-family="system-ui, 'Microsoft YaHei', sans-serif" font-size="{_t(lang, '12', '11.5')}" fill="#4A657C">{_t(lang, '58 工具聚合 · 工具名前缀 · 会话复用', '58 tools · prefixes · session reuse')}</text>
          <text x="298" y="209" font-family="system-ui, 'Microsoft YaHei', sans-serif" font-size="11.5" fill="#4A657C">{_t(lang, 'route_decision 门禁（', 'route_decision guard (')}<tspan font-family="ui-monospace, Consolas, monospace" fill="#1B6CA8">ENFORCE=1</tspan>{_t(lang, ' 时启用）', ' when on)')}</text>

          <line x1="562" y1="138" x2="622" y2="138" stroke="#1B6CA8" stroke-width="2" marker-end="url(#arr-blue)"/>
          <text x="592" y="128" text-anchor="middle" font-family="ui-monospace, Consolas, monospace" font-size="11" fill="#1B6CA8">stdio</text>
          <text x="592" y="160" text-anchor="middle" font-family="system-ui, 'Microsoft YaHei', sans-serif" font-size="10.5" fill="#4A657C">{_t(lang, '每次 1 个源', '1 source')}</text>

          <rect x="630" y="34" width="236" height="212" rx="6" fill="#F7FAFC" stroke="#C9D8E4" stroke-width="1.5" stroke-dasharray="5 4"/>
          <text x="646" y="56" font-family="ui-monospace, Consolas, monospace" font-size="11" fill="#4A657C">{_t(lang, '13 个独立后端子进程 · 56 工具', '13 backend processes · 56 tools')}</text>

          <rect x="646" y="68" width="204" height="50" rx="4" fill="#FFFFFF" stroke="#C9D8E4" stroke-width="1.3"/>
          <text x="660" y="89" font-family="system-ui, 'Microsoft YaHei', sans-serif" font-size="{_t(lang, '13', '12.5')}" font-weight="600" fill="#0F2740">{_t(lang, '11 个学术库适配器', '11 scholarly adapters')}</text>
          <text x="660" y="108" font-family="ui-monospace, Consolas, monospace" font-size="10.5" fill="#4A657C">{_t(lang, 'OpenAlex · S2 · PubMed · arXiv…', 'OpenAlex · S2 · PubMed · …')}</text>

          <rect x="646" y="126" width="204" height="42" rx="4" fill="#FFFFFF" stroke="#C9D8E4" stroke-width="1.3"/>
          <text x="660" y="152" font-family="system-ui, 'Microsoft YaHei', sans-serif" font-size="{_t(lang, '12.5', '12')}" font-weight="600" fill="#0F2740">{_t(lang, '2 个网页搜索源：Tavily · Serper', '2 web sources: Tavily · Serper')}</text>

          <line x1="748" y1="168" x2="748" y2="180" stroke="#4A657C" stroke-width="1.5"/>
          <rect x="646" y="182" width="204" height="50" rx="4" fill="#EAF2F9" stroke="#1B6CA8" stroke-width="1.2"/>
          <text x="660" y="203" font-family="ui-monospace, Consolas, monospace" font-size="{_t(lang, '12.5', '12')}" font-weight="600" fill="#0F2740">{_t(lang, 'academic_http.py 共享层', 'academic_http.py shared')}</text>
          <text x="660" y="222" font-family="system-ui, 'Microsoft YaHei', sans-serif" font-size="{_t(lang, '11', '10.5')}" fill="#4A657C">{_t(lang, '内嵌各子进程：重试 · 限速 · 脱敏', 'In-process: retry · limit · redact')}</text>

          <line x1="866" y1="138" x2="922" y2="138" stroke="#1B6CA8" stroke-width="2" marker-end="url(#arr-blue)"/>
          <text x="894" y="128" text-anchor="middle" font-family="ui-monospace, Consolas, monospace" font-size="11" fill="#1B6CA8">HTTPS</text>

          <rect x="930" y="86" width="130" height="104" rx="5" fill="#F1F5F8" stroke="#C9D8E4" stroke-width="1.5"/>
          <text x="995" y="120" text-anchor="middle" font-family="system-ui, 'Microsoft YaHei', sans-serif" font-size="{_t(lang, '14', '13.5')}" font-weight="600" fill="#0F2740">{_t(lang, '外部上游 API', 'Upstream APIs')}</text>
          <text x="995" y="145" text-anchor="middle" font-family="system-ui, 'Microsoft YaHei', sans-serif" font-size="{_t(lang, '11.5', '11')}" fill="#4A657C">{_t(lang, '学术接口 · 全文源', 'Scholarly · full text')}</text>
          <text x="995" y="166" text-anchor="middle" font-family="system-ui, 'Microsoft YaHei', sans-serif" font-size="{_t(lang, '11.5', '11')}" fill="#4A657C">{_t(lang, '网页搜索接口', 'Web search APIs')}</text>

          <text x="24" y="290" font-family="ui-monospace, Consolas, monospace" font-size="11" letter-spacing="0.8" fill="#8A6100">{_t(lang, 'CONFIG PLANE · 凭据链路（下一步进入）', 'CONFIG PLANE · CREDENTIALS (next step)')}</text>

          <rect x="266" y="304" width="236" height="58" rx="5" fill="#FFFFFF" stroke="#8A6100" stroke-width="1.2"/>
          <text x="280" y="328" font-family="system-ui, 'Microsoft YaHei', sans-serif" font-size="{_t(lang, '13', '12')}" font-weight="600" fill="#0F2740">{_t(lang, '本地配置页 academic_setup.py', 'Local setup academic_setup.py')}</text>
          <text x="280" y="348" font-family="ui-monospace, Consolas, monospace" font-size="11" fill="#4A657C">{_t(lang, '127.0.0.1:8765 · 一次性 token', '127.0.0.1:8765 · one-time token')}</text>

          <line x1="502" y1="333" x2="554" y2="333" stroke="#8A6100" stroke-width="1.6" stroke-dasharray="4 3" marker-end="url(#arr-warn)"/>

          <rect x="562" y="304" width="226" height="58" rx="5" fill="#FFFFFF" stroke="#8A6100" stroke-width="1.2"/>
          <text x="576" y="328" font-family="ui-monospace, Consolas, monospace" font-size="12.5" font-weight="600" fill="#0F2740">credentials.json</text>
          <text x="576" y="348" font-family="system-ui, 'Microsoft YaHei', sans-serif" font-size="11.5" fill="#4A657C">{_t(lang, '~/.academic-research/（0600）', '~/.academic-research/ (0600)')}</text>

          <path d="M 788 333 H 840 V 254" fill="none" stroke="#8A6100" stroke-width="1.6" stroke-dasharray="4 3" marker-end="url(#arr-warn)"/>
          <text x="834" y="284" text-anchor="end" font-family="system-ui, 'Microsoft YaHei', sans-serif" font-size="{_t(lang, '11.5', '11')}" fill="#8A6100">{_t(lang, '重启连接器后作为环境变量注入子进程', 'Env vars injected after connector restart')}</text>
        </svg>
      </div>
      <figcaption class="legend">
        <span><i></i>{_t(lang, '检索调用流（stdio MCP / HTTPS）', 'Search calls (stdio MCP / HTTPS)')}</span>
        <span><i class="dash"></i>{_t(lang, '凭据写入与环境注入（需重启连接器）', 'Credential write &amp; env injection (needs restart)')}</span>
        <span>{_t(lang, '横向窄屏可左右滑动看图', 'Scroll horizontally on narrow screens')}</span>
      </figcaption>
    </figure>
    <div class="flow-notes">
      <p><b>{_t(lang, '① 先计划，不盲搜', '1. Plan first, no blind search')}</b>{_t(lang, '计划只是检索策略，本身不是证据；结论必须来自后端真实返回。', 'A plan is only a strategy, not evidence; conclusions must come from real backend returns.')}</p>
      <p><b>{_t(lang, '② 一次调用只打一个源', '2. One source per call')}</b>{_t(lang, '跨源交叉核对由 Agent 按主/备计划分次执行，网关不做全源并发合并。', 'Cross-source checks are made by the agent across primary/fallback calls; the gateway does not fan out to all sources.')}</p>
      <p><b>{_t(lang, '③ 凭据与程序目录分离', '3. Credentials separate from code')}</b>{_t(lang, '本说明页不读取也不提交任何 key；保存凭据后需重启 MCP 连接器。', 'This intro page neither reads nor submits keys; restart the MCP connector after saving.')}</p>
    </div>
  </section>

  <div class="cta-bar cta-bar--bottom">
    <a class="btn" href="{form_href}">{_t(lang, '进入下一步：填写凭据 →', 'Next step: enter credentials →')}</a>
    <p class="cta-note">{_t(lang, '进入后按需填写 API key / token 和联系邮箱；也可以直接保存（留空不覆盖已存值），并设置是否保留每日自动提醒。',
        'Fill in API keys, tokens or a contact email as needed, or save directly (blank fields never overwrite saved values) and choose whether to keep the daily reminder.')}</p>
  </div>

  <footer class="foot">
    <p>{_t(lang, f'安全边界：本页仅在本机回环地址 127.0.0.1 提供，链接带一次性访问参数，不写入日志，浏览器与外部链接之间不带 Referer。',
        'Security boundary: served only on loopback 127.0.0.1; links carry a one-time token that is never logged, and browsers send no Referer to external links.')}</p>
    <p>{_t(lang, '若只想临时关闭提醒而不填任何凭据，进入下一步页面顶部也可设置「不再自动弹出」。',
        'To turn reminders off without entering credentials, use "Stop auto-popping" on the next page.')}</p>
  </footer>
"""
    return _page(body, title=_t(lang, "academic-research 使用说明", "academic-research Guide"),
                 extra_style=_INTRO_STYLE, lang=lang)


def _transfer_section(token, lang="zh"):
    hidden_token = '<input type="hidden" name="token" value="' + _esc(token) + '">' + _lang_input(lang)
    pw_attrs = ('type="password" inputmode="numeric" pattern="[0-9]{6}" minlength="6" '
                'maxlength="6" autocomplete="off" required')
    btn_style = 'style="width:15.5rem;max-width:100%"'
    return (
        '<section class="block"><h2 class="block__title">' + _t(lang, "导入 / 导出凭据", "Import / Export Credentials")
        + "<span>" + _t(lang, "6 位密码加密备份 · 不在网页显示已存值 · 操作后本页保持打开",
                        "Encrypted with a 6-digit password · saved values never shown · page stays open")
        + "</span></h2>"
        '<div class="card card--pad">'
        '<form method="post" action="/">' + hidden_token
        + '<input type="hidden" name="action" value="export_credentials">'
        f'<label class="field"><span class="field__name">{_t(lang, "设置 6 位数字导出密码", "Set a 6-digit export password")}</span>'
        f'<input name="export_password" {pw_attrs} placeholder="{_t(lang, "6 位数字（0-9）", "6 digits (0-9)")}"></label>'
        f'<label class="field" style="margin-top:12px"><span class="field__name">{_t(lang, "再次输入确认", "Confirm password")}</span>'
        f'<input name="export_password_confirm" {pw_attrs} placeholder="{_t(lang, "再输一次确认", "Enter it once more")}"></label>'
        '<div class="actions" style="margin:16px 0 6px">'
        f'<button type="submit" {btn_style}>{_t(lang, "加密导出凭据（.json）", "Encrypted export (.json)")}</button>'
        "<p>" + _t(lang, "导出非空凭据字段，加密后仍是 .json 文件。",
                  "Exports non-empty credential fields as an encrypted .json file.") + "</p></div></form>"
        '<p class="note" style="margin:8px 0 24px;padding-bottom:22px;border-bottom:1px solid var(--rule)">'
        + _t(lang, "加密方式：PBKDF2-SHA256（20 万次迭代）派生密钥 + AES-256-GCM 认证加密，",
             "Encryption: PBKDF2-SHA256 (200,000 iterations) key derivation + AES-256-GCM authenticated encryption. ")
        + "<strong>" + _t(lang, "导出文件中不含明文密钥", "No plaintext secrets in the export file")
        + "</strong>" + _t(
            lang,
            "，忘记密码无法找回。6 位数字密码只有 100 万种组合，"
            "请务必把密码和导出文件分开保管，迁移完成后及时删除下载文件。密码与导出内容均不会在网页回显。",
            ". A forgotten password cannot be recovered. A 6-digit password has only 1,000,000 combinations: "
            "keep the password and the exported file separately, and delete the download after migrating. "
            "Neither the password nor exported values are echoed on the page.") + "</p>"
        '<form method="post" action="/" enctype="multipart/form-data">' + hidden_token
        + '<input type="hidden" name="action" value="import_credentials">'
        '<label class="field"><span class="field__name">'
        + _t(lang, "选择本页加密导出的 .json 文件", "Choose a .json file exported from this page") + "</span>"
        '<input type="file" name="import_file" accept=".json,application/json" required></label>'
        f'<label class="field" style="margin-top:12px"><span class="field__name">'
        f'{_t(lang, "输入导出时的 6 位数字密码", "Enter the 6-digit export password")}</span>'
        f'<input name="import_password" {pw_attrs} placeholder="{_t(lang, "6 位数字密码", "6-digit password")}"></label>'
        f'<div class="actions" style="margin:16px 0 6px"><button type="submit" {btn_style}>'
        f'{_t(lang, "解密并导入（.json）", "Decrypt &amp; import (.json)")}</button>'
        "<p>" + _t(lang, "密码正确才解密并合并：未列出的字段保持原值。",
                  "Decrypts and merges only with the correct password; unlisted fields keep their values.")
        + "</p></div></form>"
        '<p class="note" style="margin-top:10px">'
        + _t(lang, "密码错误、文件被篡改或未加密文件都会整批拒绝、不写入任何内容；解密后还会再次整体校验字段名与格式，",
             "Wrong passwords, tampered files and unencrypted files are rejected as a whole without writing anything. "
             "Decrypted content is also validated as a whole for field names and formats, so nothing is half-written. ")
        + _t(lang, "不会写一半；若 OpenAIRE token 变更会自动清理旧轮换缓存。导入成功后凭据已写入存储，",
             "If the OpenAIRE token changes, its stale rotated cache is cleared automatically. After import, credentials "
             "are saved in the store: ")
        + "<strong>" + _t(lang, "重启 MCP 连接器即生效", "restart the MCP connector to apply")
        + "</strong>" + _t(lang, "；导入与导出均不会烧毁本次页面链接。", ". Neither import nor export burns this page link.") + "</p>"
        "</div></section>"
    )


_CHECK_STATUS_EN = {
    "invalid": "Invalid (rejected by source)",
    "format_error": "Invalid format",
    "missing_required": "Missing (required)",
    "unverified": "Unverified for now",
    "stored_only": "Saved (not checked online)",
    "missing_optional": "Not set (optional)",
    "no_cred": "No credential needed",
}

_CHECK_DETAIL_EXACT_EN = {
    "匿名即可检索；contact email 仅帮助进入 polite pool。":
        "Searchable anonymously; contact email only helps enter the polite pool.",
    "该源无需 key/token 即可使用。": "Works with no key or token.",
    "未在凭据存储或本次表单中找到该必填凭据，相关源工具不可用。":
        "Required credential not found in the store or this form; tools for this source are unavailable.",
    "未填写也可正常检索 PubMed（约 3 次/秒），填写后约 10 次/秒。":
        "PubMed search works without it (~3 req/s; ~10 req/s with a key).",
    "可选凭据，未填写不会报错，仅影响速率或覆盖范围。":
        "Optional credential; leaving it blank causes no errors and only affects rate limits or coverage.",
    "凭据含控制字符或内部空白字符，未发送在线请求；请检查是否多粘贴了空格或换行。":
        "Credential contains control or inner whitespace characters; no online request was sent. "
        "Check for extra spaces or line breaks.",
    "邮箱格式不正确（需含 @ 且不含空白），未发送在线请求。":
        "Invalid email format (must contain @ and no whitespace); no online request was sent.",
    "OpenAIRE 刷新令牌在线兑换会触发令牌轮换，为避免使现有令牌失效，此处不做在线兑换；实际可用性以 OpenAIRE 检索结果为准。":
        "Exchanging an OpenAIRE refresh token online rotates it, so it is not exchanged here to avoid "
        "invalidating your current token; actual usability is confirmed by OpenAIRE search results.",
    "网络超时、连接失败或域名无法解析；不能据此判定凭据无效，请检查网络/代理后重试。":
        "Network timeout, connection failure or DNS error; this does not prove the credential invalid. "
        "Check network/proxy and retry.",
    "检查过程中出现异常，未能确认；不能据此判定凭据无效，请稍后重试。":
        "An error occurred during the check; not confirmed. This does not prove the credential invalid — retry later.",
    "OpenCitations 接口返回 200；该接口部分场景允许匿名访问，令牌是否单独鉴权以受限调用为准。":
        "OpenCitations returned 200; parts of the API allow anonymous access, so token-specific auth "
        "depends on restricted calls.",
    "Unpaywall 已接受该联系邮箱请求。": "Unpaywall accepted the request with this contact email.",
    "源站已正常接受该凭据请求。": "The source accepted the request made with this credential.",
    "检查超时或未能完成，不能据此判定凭据无效；请稍后重试。":
        "Check timed out or did not finish; this does not prove the credential invalid. Retry later.",
}

_CHECK_DETAIL_PATTERNS_EN = (
    (re.compile(r"^无 key 时仅可用：(.+?)；其余功能需要该 key。$"),
     lambda m: f"Without a key only {m.group(1)} work; other features require this key."),
    (re.compile(r"^源站返回 HTTP (\d+) 拦截页"),
     lambda m: f"Source returned an HTTP {m.group(1)} interstitial page (likely firewall/bot mitigation, "
               "not an auth verdict); cannot mark the credential invalid on this basis."),
    (re.compile(r"^源站返回 HTTP (\d+) 并提示额度"),
     lambda m: f"Source returned HTTP {m.group(1)} citing quota/billing limits: the key may be valid "
               "but out of credit — check account quota."),
    (re.compile(r"^Unpaywall 返回 HTTP (\d+)，拒绝了该邮箱"),
     lambda m: f"Unpaywall returned HTTP {m.group(1)} rejecting this email; use a real contact email, "
               "not an example/placeholder address."),
    (re.compile(r"^源站返回 HTTP (\d+) 并指出 API key 无效"),
     lambda m: f"Source returned HTTP {m.group(1)} stating the API key is invalid; verify or apply for a new one."),
    (re.compile(r"^源站返回 HTTP (\d+)，凭据被拒绝"),
     lambda m: f"Source returned HTTP {m.group(1)}; the credential was rejected or lacks permission. "
               "Verify or apply again."),
    (re.compile(r"^源站限流或暂时不可用（HTTP (\d+)）"),
     lambda m: f"Source is rate-limiting or temporarily unavailable (HTTP {m.group(1)}); this does not "
               "prove the credential invalid. Retry later."),
    (re.compile(r"^源站返回 HTTP (\d+)，未能确认"),
     lambda m: f"Source returned HTTP {m.group(1)} and validity could not be confirmed; retry later."),
)


def _check_status_text_en(row):
    if row["state"] == "ok":
        if row["backend"] == "opencitations":
            return "Reachable (HTTP 200)"
        if row["backend"] == "unpaywall":
            return "Email accepted"
        return "Verified"
    return _CHECK_STATUS_EN.get(row["state"], row["status_text"])


def _check_detail_en(detail):
    if detail in _CHECK_DETAIL_EXACT_EN:
        return _CHECK_DETAIL_EXACT_EN[detail]
    for pattern, fmt in _CHECK_DETAIL_PATTERNS_EN:
        m = pattern.match(detail)
        if m:
            return fmt(m)
    return detail


def _check_section(report, lang="zh"):
    counts = report["counts"]
    secondary = (
        _t(lang, "验证通过 ", "Verified ") + str(counts["ok"])
        + _t(lang, " · 已填写未在线验证 ", " · Saved, not checked online ") + str(counts["stored_only"])
        + _t(lang, " · 可选未填 ", " · Optional unset ") + str(counts["missing_optional"])
        + _t(lang, " · 无需凭据 ", " · No credential needed ") + str(counts["no_cred"])
    )
    note_parts = [_t(
        lang,
        "仅对有效凭据做最小请求验证：Serper 与 Tavily 各消耗约 1 次基础搜索额度；网络超时或源站限流（HTTP 429/5xx）会标为「暂时无法确认」，不会误判为 key 无效。",
        "Only non-empty credentials get a minimal probe: Serper and Tavily each use about 1 basic search credit. "
        "Network timeouts or source rate limits (HTTP 429/5xx) are reported as temporarily unconfirmed, never as an invalid key.",
    )]
    if report["used_overrides"]:
        note_parts.append(_t(
            lang,
            "本次检查包含了表单里新填写但未保存的值；检查通过也不会自动写入，确认后仍需点「保存并关闭」。",
            "This check included values newly typed in the form but not saved; passing the check does not save them — "
            'click "Save & close" to write them.',
        ))
    else:
        note_parts.append(_t(lang, "本次检查基于已保存的凭据。", "This check used saved credentials."))
    rows_html = []
    for row in report["rows"]:
        status_text = _check_status_text_en(row) if lang == "en" else row["status_text"]
        detail = _check_detail_en(row["detail"]) if lang == "en" else row["detail"]
        apply = (
            '<a class="apply" href="' + _esc(row["apply_url"]) + '" target="_blank" '
            'rel="noopener noreferrer">' + _t(lang, "申请入口 ↗", "Apply ↗") + "</a>"
        ) if row["apply_url"] else ""
        rows_html.append(
            '<tr><td class="src">' + _esc(row["label"]) + '</td><td><span class="pill pill--'
            + _esc(row["tone"]) + '">' + _esc(status_text)
            + "</span></td><td>" + _esc(detail) + apply + "</td></tr>"
        )
    stats = (
        '<div class="report__sum">'
        '<div class="report__stat report__stat--must">' + _t(lang, "源站判定无效", "Invalid (rejected)")
        + "<b>" + str(counts["invalid"]) + "</b></div>"
        '<div class="report__stat report__stat--must">' + _t(lang, "必需凭据缺失", "Missing required")
        + "<b>" + str(counts["missing_required"]) + "</b></div>"
        '<div class="report__stat report__stat--must">' + _t(lang, "格式错误", "Bad format")
        + "<b>" + str(counts["format_error"]) + "</b></div>"
        '<div class="report__stat report__stat--warn">' + _t(lang, "暂时无法确认", "Unverified for now")
        + "<b>" + str(counts["unverified"]) + "</b></div>"
        "</div>"
    )
    return (
        '<section id="check-results"><div class="report">'
        '<div class="report__head"><h2 class="report__title">' + _t(lang, "在线检查报告", "Online Credential Check Report") + "</h2>"
        '<span class="report__tag">' + _t(lang, "只读结果 · 未写入存储", "Read-only · nothing written") + "</span></div>"
        + stats +
        '<p class="report__sub">' + _esc(secondary) + "</p>"
        '<div class="report__note"><strong>' + _t(lang, "仍可继续填写 token / key：", "You can still type tokens / keys: ") + "</strong>"
        + _t(lang, "每次检查后输入框会清空、不回显密钥；请到下方「凭据设置」输入框重新填入，"
                   "再点「保存并关闭」才会写入（点「检查」只验证、不保存）。",
              "Inputs are cleared after each check and secrets are never echoed. Re-enter them in the credential "
              'form below and click "Save &amp; close" to write them (Check only verifies, never saves).') + "</div>"
        '<div class="rtable-wrap"><table class="rtable">'
        "<thead><tr><th>" + _t(lang, "源", "Source") + "</th><th>" + _t(lang, "检查结果", "Result")
        + "</th><th>" + _t(lang, "说明（问题源排在最前，密钥不回显）", "Details (problems first; secrets never shown)") + "</th></tr></thead>"
        "<tbody>" + "".join(rows_html) + "</tbody></table></div>"
        '<div class="report__foot"><a href="#cred-form"><strong>'
        + _t(lang, "↓ 跳到下方凭据填写区继续填写 / 保存", "↓ Jump to the credential form to keep editing / save") + "</strong></a>"
        '<p style="margin:4px 0 0;font-size:.76rem;color:var(--ink-2)">'
        + _esc(" ".join(note_parts) if lang == "en" else "".join(note_parts)) + "</p></div>"
        "</div></section>"
    )


def _form_page(token, notice="", check_report=None, lang="zh"):
    states = creds.availability({name: name for name in creds.SOURCES})
    groups = {"must": [], "opt": [], "free": [], "pubmed": []}
    for name in creds.SOURCES:
        info = creds.source_info(name)
        row = _row(info, states[name]["state"], lang=lang)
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
        _lang_bar(token, lang, step="form")
        + '<header><p class="eyebrow">' + _t(lang, "academic-research · MCP 网关", "academic-research · MCP Gateway") + "</p>"
        "<h1>" + _t(lang, "凭据设置", "Credential Setup") + "</h1>"
        '<p class="lede">' + _t(lang, "凭据写入用户级文件 ", "Credentials are written to user-level file ")
        + "<code>" + _esc(creds.STORE_PATH) + "</code>"
        + _t(lang, "（0600），与安装目录分离。留空的字段保持原值不变。保存后<strong>重启 MCP 连接器</strong>才生效。",
             " (0600), separate from the install directory. Blank fields keep their existing values. "
             "<strong>Restart the MCP connector</strong> after saving to apply.") + "</p>"
        '<p class="tally">' + _t(lang, "已配置 ", "Configured ") + "<b>" + f"{ready}/{len(counted)}" + "</b> · "
        + _t(lang, "必需 ", "Required ") + "<b>" + f"{must_ready}/{len(must)}" + "</b> · "
        + _t(lang, "可选 ", "Optional ") + "<b>" + f"{opt_ready}/{len(opt)}"
        + '</b></p><p class="note back-link"><a href="' + _esc("/?token=" + token + _lang_qs(lang)) + '">'
        + _t(lang, "← 返回网关介绍与架构说明", "← Back to gateway guide &amp; architecture") + "</a></p></header>"
        + ('<p class="tally">' + _esc(notice) + "</p>" if notice else "")
        + (_check_section(check_report, lang=lang) if check_report is not None else "")
        + '<form method="post" action="/" id="cred-form" class="cred-form">'
        '<input type="hidden" name="token" value="' + _esc(token) + '">' + _lang_input(lang)
        + '<section class="block"><h2 class="block__title">Contact email<span>'
        + _t(lang, "可选", "optional") + "</span></h2>"
        '<div class="card card--pad"><label class="field"><span class="field__name">'
        + _esc(creds.CONTACT_EMAIL_ENV) + '</span><input type="email" name="'
        + _esc(creds.CONTACT_EMAIL_ENV) + '" autocomplete="off" spellcheck="false" '
        'placeholder="you@example.org"></label>'
        '<p class="note">' + _t(lang,
            "填 contact email 可解锁 Unpaywall（其 API 必填 email），并让 Crossref 进入 polite pool"
            "（Crossref REST API 本身无需注册）。NCBI（PubMed 与 PMC ID 转换）把它当作联系邮箱，"
            "不提升速率；PubMed 的速率提升（3→10 次/秒）来自 NCBI API key。",
            "A contact email unlocks Unpaywall (which requires an email) and puts Crossref in the polite pool "
            "(Crossref's REST API itself needs no registration). NCBI (PubMed and PMC ID conversion) treats it as "
            "a contact address without raising rate limits; PubMed's speed-up (3 to 10 req/s) comes from an NCBI API key."
        ) + "</p></div></section>"
        + section(_t(lang, "必需凭据", "Required credentials"), _t(lang, "不填则该源不可用", "source unusable without it"), groups["must"])
        + section(_t(lang, "可选凭据", "Optional credentials"), _t(lang, "只影响速率或覆盖范围", "affects rate or coverage only"), groups["opt"])
        + section(_t(lang, "无需凭据", "No credential needed"), _t(lang, "匿名即可用", "works anonymously"), groups["free"])
        + section(_t(lang, "PubMed 可选 key", "PubMed optional key"),
                  _t(lang, "放在最后 · 不填不影响检索，也不触发每日弹页", "last · blank never blocks search or triggers the daily prompt"),
                  groups["pubmed"])
        + '<div class="actions"><button type="submit">' + _t(lang, "保存并关闭", "Save &amp; close") + "</button>"
        '<button type="submit" class="secondary" formnovalidate name="action" value="check_credentials">'
        + _t(lang, "检查凭据（在线验证）", "Check credentials (online)") + "</button>"
        "<p>" + _t(lang, "提交后本页面自动关闭，本次页面链接失效；刚保存的 API key 和 token 不受影响。",
                  "Saving closes this page and burns this page link; the API keys and tokens just saved are unaffected. ")
        + _t(lang, "点「检查」则验证已保存及本次新填的 key/token 哪些缺失或无效，不写盘、不关页。",
             'Clicking "Check" verifies saved and newly typed keys/tokens for missing or invalid ones, without writing to disk or closing the page.')
        + "</p></div></form>"
        + _transfer_section(token, lang=lang)
        + _prompt_section(token, lang=lang)
        + '<section class="notes"><h2>' + _t(lang, "这个 email 会发给谁", "Who receives this email") + "</h2>"
        "<p>" + _t(lang, "它会写入以下主机请求的 User-Agent（<code>AcademicResearchMCP/1.0 (mailto:…)</code>）：",
                  "It is sent in the User-Agent (<code>AcademicResearchMCP/1.0 (mailto:…)</code>) to these hosts: ")
        + _esc(", ".join(creds.EMAIL_UA_HOSTS)) + (_t(lang, "。其中 ", ". ") )
        + _esc(", ".join(creds.EMAIL_PARAM_HOSTS))
        + _t(lang, " 还会以 <code>email</code> 查询参数收到它。", " also receive it as the <code>email</code> query parameter.") + "</p>"
        "<h2>" + _t(lang, "无浏览器环境", "Headless environments") + "</h2><p>"
        + _t(lang, "直接编辑 ", "Edit ") + "<code>" + _esc(creds.STORE_PATH)
        + "</code>" + _t(lang, "，键名即环境变量名，例如 ", " directly; keys are environment variable names, e.g. ")
        + "<code>{\"CORE_API_KEY\": \"…\"}</code>; "
        + _t(lang, "文件缺失时按需新建即可。", "create the file if missing.") + "</p></section>"
    )
    return _page(body, lang=lang)


def _done_page(lang="zh"):
    states = creds.availability({name: name for name in creds.SOURCES})
    lines = []
    for name in creds.SOURCES:
        info = creds.source_info(name)
        sep = "：" if lang != "en" else ": "
        lines.append(
            "<li>" + _esc(info["label"]) + sep + _esc(_state_label(info, states[name]["state"], lang))
            + "</li>"
        )
    return _page(_sheet(
        '<p class="eyebrow">' + _t(lang, "academic-research · MCP 网关", "academic-research · MCP Gateway") + "</p>"
        "<h1>" + _t(lang, "已保存", "Saved") + "</h1>"
        "<p>" + _t(lang, "本页面已关闭，本次页面链接已失效；刚保存的凭据不受影响，不会在此显示。",
                  "This page is now closed and its one-time link has expired; the credentials just saved are unaffected and are not shown here.") + "</p>"
        "<p>" + _t(lang, "请<strong>重启 MCP 连接器</strong>后生效。", "Please <strong>restart the MCP connector</strong> to apply them.") + "</p>"
        '<ul class="done-list">' + "".join(lines) + "</ul>"
    ), lang=lang)


def _prompt_off_by_env():
    return os.environ.get(PROMPT_ENV, "").strip().lower() in ("0", "false", "no", "off")


def _prompt_off_path():
    return creds.STORE_DIR / PROMPT_OFF_MARKER


def _prompt_disabled():
    return _prompt_off_by_env() or _prompt_off_path().exists()


def _set_prompt_disabled(off, lang="zh"):
    if off:
        creds.STORE_DIR.mkdir(parents=True, exist_ok=True)
        _prompt_off_path().write_text("off\n", encoding="utf-8")
        return _t(lang, "已关闭每日自动弹页；本页与凭据不受影响，想恢复时点「重新开启每日提醒」。",
                  "Daily auto-prompt is off; this page and your credentials are unaffected. "
                  'Click "Turn daily prompt back on" to re-enable it.')
    _prompt_off_path().unlink(missing_ok=True)
    if _prompt_off_by_env():
        return _t(lang, "已清除页面上的关闭标记，但环境变量 " + PROMPT_ENV + " 仍强制关闭自动弹页。",
                  "Cleared the page marker, but environment variable " + PROMPT_ENV + " still forces the prompt off.")
    return _t(lang, "已重新开启每日自动弹页。", "Daily auto-prompt is back on.")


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

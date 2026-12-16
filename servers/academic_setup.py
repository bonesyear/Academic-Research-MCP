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
import sys
import threading
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import academic_credentials as creds

HOST = "127.0.0.1"
DEFAULT_PORT = 8765
MAX_BODY = 64 * 1024
LOOPBACK_CLIENTS = ("127.0.0.1", "::1")


class SetupError(RuntimeError):
    """The page cannot be served on the requested port; never fall back to another one."""


class SetupServer(HTTPServer):
    # An occupied port must fail loudly instead of being rebound or silently moved.
    allow_reuse_address = False

    def __init__(self, port, token=None):
        self.token = token or secrets.token_urlsafe(32)
        try:
            super().__init__((HOST, port), SetupHandler)
        except OSError as exc:
            raise SetupError(
                f"Port {port} is unavailable ({exc}). Nothing was started. "
                f"Pick another port with --port or ACADEMIC_SETUP_PORT."
            ) from exc


class SetupHandler(BaseHTTPRequestHandler):
    server_version = "academic-setup"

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
        self.end_headers()
        self.wfile.write(raw)

    def _authorized(self, params):
        if self.client_address[0] not in LOOPBACK_CLIENTS:
            return False
        token = (params.get("token") or [""])[0]
        return bool(self.server.token) and secrets.compare_digest(token, self.server.token)

    def do_GET(self):
        parsed = urllib.parse.urlsplit(self.path)
        params = urllib.parse.parse_qs(parsed.query)
        if parsed.path != "/" or not self._authorized(params):
            self._send(403, _page(
                "<h1>403</h1><p>请打开 setup 命令打印的完整 URL（带一次性 token）。</p>"))
            return
        self._send(200, _form_page(self.server.token))

    def do_POST(self):
        if urllib.parse.urlsplit(self.path).path != "/":
            self._send(404, _page("<h1>404</h1>"))
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > MAX_BODY:
            self._send(413, _page("<h1>413</h1><p>请求体为空或过大。</p>"))
            return
        raw = self.rfile.read(length).decode("utf-8", errors="replace")
        params = urllib.parse.parse_qs(raw, keep_blank_values=True)
        if not self._authorized(params):
            self._send(403, _page(
                "<h1>403</h1><p>token 缺失或不符；该页面已失效，请重新运行 setup 命令。</p>"))
            return
        allowed = set(creds.writable_names())
        unknown = sorted(k for k in params if k not in allowed and k != "token")
        if unknown:
            self._send(400, _page(
                "<h1>400</h1><p>不支持的字段：" + _esc(", ".join(unknown)) + "</p>"))
            return
        stored = creds.load()
        # Empty fields leave the store untouched, so an unfilled form never deletes a key.
        for name in allowed:
            value = (params.get(name) or [""])[0].strip()
            if value:
                stored[name] = value
        creds.save(stored)
        self.server.token = ""  # one-time: the next request is rejected
        self._send(200, _done_page())
        threading.Thread(target=self.server.shutdown, daemon=True).start()


def _esc(value):
    return html.escape(str(value), quote=True)


def _page(body):
    return (
        "<!doctype html><html lang=\"zh\"><head><meta charset=\"utf-8\">"
        "<meta name=\"referrer\" content=\"no-referrer\">"
        "<title>academic-research 凭据设置</title>"
        "<style>body{font-family:system-ui,sans-serif;max-width:60rem;margin:2rem auto;"
        "padding:0 1rem;line-height:1.5}table{border-collapse:collapse;width:100%}"
        "th,td{border:1px solid #ccc;padding:.4rem .6rem;text-align:left;vertical-align:top}"
        "input[type=text],input[type=email]{width:22rem;max-width:100%}"
        "code{background:#f4f4f4;padding:0 .2rem}.need{color:#a00}</style></head><body>"
        + body
        + "</body></html>"
    )


def _state_label(info, state):
    if info["kind"] == "none":
        return "无需凭据"
    if state == "ready":
        return "已配置"
    return "未配置（必需）" if info["required"] else "未配置（可选）"


def _form_page(token):
    states = creds.availability({name: name for name in creds.SOURCES})
    rows = []
    for name in creds.SOURCES:
        info = creds.source_info(name)
        state = states[name]["state"]
        if info["kind"] == "none":
            need = "无需凭据"
        elif info["kind"] == "email":
            need = "需要 contact email"
        else:
            need = "需要 key" if info["required"] else "可选 key"
        field = ""
        if info["kind"] == "key":
            env = info["env"][0]
            field = (
                f'<input type="text" name="{_esc(env)}" autocomplete="off" '
                f'spellcheck="false" placeholder="{_esc(env)}">'
            )
        elif info["kind"] == "email":
            field = "<em>由上方 contact email 提供</em>"
        apply = (
            f'<a href="{_esc(info["apply_url"])}" target="_blank" rel="noopener noreferrer">'
            "申请入口</a>" if info["apply_url"] else "—"
        )
        notes = []
        if info["anonymous_tools"]:
            notes.append("无 key 时仍可用：" + ", ".join(info["anonymous_tools"]))
        if info["email_helps"]:
            notes.append("contact email 对它有帮助")
        if notes:
            field += "<br><small>" + _esc("；".join(notes)) + "</small>"
        rows.append(
            "<tr><td>" + _esc(info["label"]) + "</td><td>" + _esc(need) + "</td><td>"
            + apply + "</td><td>" + _esc(_state_label(info, state)) + "</td><td>"
            + field + "</td></tr>"
        )
    body = (
        "<h1>academic-research 凭据设置</h1>"
        "<p>凭据写入用户级文件 <code>" + _esc(creds.STORE_PATH) + "</code>（0600），"
        "与安装目录分离。留空的字段保持原值不变。保存后<strong>重启 MCP 连接器</strong>才生效。</p>"
        "<form method=\"post\" action=\"/\">"
        "<input type=\"hidden\" name=\"token\" value=\"" + _esc(token) + "\">"
        "<fieldset><legend>Contact email（可选）</legend>"
        "<label>" + _esc(creds.CONTACT_EMAIL_ENV)
        + ' <input type="email" name="' + _esc(creds.CONTACT_EMAIL_ENV)
        + '" autocomplete="off" spellcheck="false"></label>'
        "<p>填 contact email 可解锁 Unpaywall（其 API 必填 email），并让 Crossref 进入 polite pool"
        "（Crossref REST API 本身无需注册）。NCBI（PubMed 与 PMC ID 转换）把它当作联系邮箱，"
        "不提升速率；PubMed 的速率提升（3→10 次/秒）来自 NCBI API key。</p>"
        "</fieldset>"
        "<table><thead><tr><th>源</th><th>需要</th><th>申请</th><th>当前</th><th>填入</th></tr></thead>"
        "<tbody>" + "".join(rows) + "</tbody></table>"
        "<p><button type=\"submit\">保存并关闭</button></p></form>"
        "<h2>这个 email 会发给谁</h2>"
        "<p>它会写入以下主机请求的 User-Agent（<code>AcademicResearchMCP/1.0 (mailto:…)</code>）："
        + _esc(", ".join(creds.EMAIL_UA_HOSTS)) + "。其中 "
        + _esc(", ".join(creds.EMAIL_PARAM_HOSTS))
        + " 还会以 <code>email</code> 查询参数收到它。</p>"
        "<h2>无浏览器环境</h2>"
        "<p>直接编辑 <code>" + _esc(creds.STORE_PATH) + "</code>，键名即环境变量名，例如 "
        "<code>{\"CORE_API_KEY\": \"…\"}</code>；文件缺失时按需新建即可。</p>"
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
    return _page(
        "<h1>已保存</h1><p>本页面已关闭，token 已失效。已提交的凭据不会在此显示。</p>"
        "<p>请<strong>重启 MCP 连接器</strong>后生效。</p><ul>" + "".join(lines) + "</ul>"
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description="Temporary loopback credential setup page.")
    parser.add_argument("--port", type=int,
                        default=int(os.environ.get("ACADEMIC_SETUP_PORT", DEFAULT_PORT)))
    parser.add_argument("--no-browser", action="store_true",
                        help="print the URL only; do not open a browser")
    args = parser.parse_args(argv)
    try:
        server = SetupServer(args.port)
    except SetupError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    url = f"http://{HOST}:{server.server_address[1]}/?token={server.token}"
    print(url, flush=True)
    if not args.no_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

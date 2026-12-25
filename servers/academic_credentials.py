"""User-level credential store: load, save, tool-level availability, env overlay.

Credentials live outside the install directory so a published zero-credential package
never carries the author's keys. Availability is tool-level, not backend-level: tavily
works keyless for search and extract but returns 404 for crawl, map and research, so a
per-backend boolean would schedule tools that cannot work.
"""

import base64
import hashlib
import json
import os
import tempfile
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

STORE_DIR = Path.home() / ".academic-research"
STORE_PATH = STORE_DIR / "credentials.json"

# Canonical name for the single shared contact email the setup page writes; the adapters
# resolve it through the ACADEMIC_CONTACT_EMAIL -> UNPAYWALL_EMAIL -> OPENALEX_DEFAULT_EMAIL chain.
CONTACT_EMAIL_ENV = "ACADEMIC_CONTACT_EMAIL"

# One row per backend. `any_of` lists the env var names the adapters read, transcribed from the
# sources; the first non-empty value satisfies it. `required` means the tool cannot work at all
# without one, otherwise a missing value only costs rate limit or coverage. `anonymous_tools`
# overrides `required` for the subset that works with no credential. `kind` drives the setup page
# ("key" | "email" | "none"). Apply URLs were verified live on 2026-12-12.
# Crossref has no row-level credential on purpose: its REST API needs no sign-up, and the shared
# contact email only moves it into the polite pool through the User-Agent.
SOURCES = {
    "openalex": {"label": "OpenAlex", "kind": "key", "any_of": ("OPENALEX_API_KEY",),
                 "required": False, "email_helps": False,
                 "apply_url": "https://help.openalex.org/api/authentication/"},
    "semantic-scholar": {"label": "Semantic Scholar", "kind": "key",
                         "any_of": ("SEMANTIC_SCHOLAR_API_KEY",), "required": False,
                         "email_helps": False,
                         "apply_url": "https://www.semanticscholar.org/product/api"},
    "pubmed": {"label": "PubMed", "kind": "key", "any_of": ("NCBI_API_KEY",), "required": False,
               "email_helps": False, "apply_url": "https://account.ncbi.nlm.nih.gov/"},
    "arxiv": {"label": "arXiv", "kind": "none", "any_of": (), "required": False,
              "email_helps": False, "apply_url": None},
    "crossref": {"label": "Crossref", "kind": "none", "any_of": (), "required": False,
                 "email_helps": True, "apply_url": None},
    "core": {"label": "CORE", "kind": "key", "any_of": ("CORE_API_KEY",), "required": True,
             "email_helps": False, "apply_url": "https://core.ac.uk/services/api"},
    "europepmc": {"label": "Europe PMC", "kind": "none", "any_of": (), "required": False,
                  "email_helps": False, "apply_url": None},
    "openaire": {"label": "OpenAIRE", "kind": "key", "any_of": ("OPENAIRE_REFRESH_TOKEN",),
                 "required": False, "email_helps": False,
                 "apply_url": "https://graph.openaire.eu/docs/apis/authentication/"},
    "datacite": {"label": "DataCite", "kind": "none", "any_of": (), "required": False,
                 "email_helps": False, "apply_url": None},
    "unpaywall": {"label": "Unpaywall", "kind": "email",
                  "any_of": ("ACADEMIC_CONTACT_EMAIL", "UNPAYWALL_EMAIL", "OPENALEX_DEFAULT_EMAIL"),
                  "required": True, "email_helps": True,
                  "apply_url": "https://unpaywall.org/products/api"},
    "opencitations": {"label": "OpenCitations", "kind": "key",
                      "any_of": ("OPENCITATIONS_ACCESS_TOKEN",), "required": False,
                      "email_helps": False, "apply_url": "https://opencitations.net/accesstoken"},
    "tavily": {"label": "Tavily", "kind": "key", "any_of": ("TAVILY_API_KEY",), "required": True,
               "anonymous_tools": ("tavily_search", "tavily_extract"), "email_helps": False,
               "apply_url": "https://tavily.com/"},
    "serper": {"label": "Serper", "kind": "key", "any_of": ("SERPER_API_KEY",), "required": True,
               "email_helps": False, "apply_url": "https://serper.dev/"},
}

# Hosts that receive the shared contact email. Every request made through academic_http carries it
# in the User-Agent ("AcademicResearchMCP/1.0 (mailto:...)"); Unpaywall additionally receives it as
# an `email` query parameter. Every backend is on that transport now, so this is the full list.
EMAIL_UA_HOSTS = (
    "api.core.ac.uk",
    "api.crossref.org",
    "api.datacite.org",
    "api.openaire.eu",
    "api.openalex.org",
    "api.opencitations.net",
    "api.semanticscholar.org",
    "api.tavily.com",
    "api.unpaywall.org",
    "eutils.ncbi.nlm.nih.gov",
    "export.arxiv.org",
    "google.serper.dev",
    "pmc.ncbi.nlm.nih.gov",
    "scrape.serper.dev",
    "services.openaire.eu",
    "www.ebi.ac.uk",
)
EMAIL_PARAM_HOSTS = ("api.unpaywall.org", "eutils.ncbi.nlm.nih.gov", "pmc.ncbi.nlm.nih.gov")


def load():
    """Read the credential store. A missing or unreadable store is an empty store, never an error."""
    try:
        data = json.loads(STORE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save(credentials):
    """Write the credential store atomically so an interrupted write cannot truncate it."""
    STORE_DIR.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=STORE_DIR, prefix=".credentials-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(credentials, handle, ensure_ascii=False, indent=2)
        # shortcut: Windows honours only the read-only bit here, so 0600 is not a real
        # POSIX permission on that platform; upgrade if the store ever holds shared secrets.
        os.chmod(tmp, 0o600)
        os.replace(tmp, STORE_PATH)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def invalidate_openaire_token_cache():
    """Drop rotated-token cache files so a newly saved store refresh token takes effect."""
    paths = [STORE_DIR / "openaire_token_cache.json"]
    override = os.environ.get("OPENAIRE_TOKEN_CACHE")
    if override and Path(override) not in paths:
        paths.append(Path(override))
    for path in paths:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


def resolve_env(backend):
    """Env overlay for one backend subprocess, taken from the credential store.

    The shared contact email also travels to every known backend so academic_http's
    User-Agent, Crossref's polite pool and PubMed's contact/Unpaywall lookups all see
    the store-saved email rather than only the unpaywall backend's any_of names.
    """
    spec = SOURCES.get(backend)
    if spec is None:
        return {}
    stored = load()
    names = spec.get("any_of", ())
    env = {name: str(stored[name]) for name in names if stored.get(name)}
    email = stored.get(CONTACT_EMAIL_ENV)
    if isinstance(email, str) and email.strip():
        env[CONTACT_EMAIL_ENV] = email.strip()
    return env


def source_info(backend):
    """Presentation and apply metadata for one backend; unknown backends get a neutral row."""
    spec = SOURCES.get(backend) or {}
    return {
        "backend": backend,
        "label": spec.get("label", backend),
        "kind": spec.get("kind", "none"),
        "required": bool(spec.get("required", False)),
        "apply_url": spec.get("apply_url"),
        "email_helps": bool(spec.get("email_helps", False)),
        "env": tuple(spec.get("any_of", ())),
        "anonymous_tools": tuple(spec.get("anonymous_tools", ())),
    }


def writable_names():
    """Env names the setup page may write: the canonical contact email plus each primary name."""
    names = [CONTACT_EMAIL_ENV]
    for spec in SOURCES.values():
        primary = (spec.get("any_of") or (None,))[0]
        if primary and primary not in names:
            names.append(primary)
    return tuple(names)


def export_data():
    """Non-empty writable credentials for JSON export, in the same flat shape as the store."""
    stored = load()
    result = {}
    for name in writable_names():
        value = stored.get(name)
        if isinstance(value, str) and value.strip():
            result[name] = value.strip()
    return result


def clean_value(name, raw):
    """Validate and strip one writable credential value; blank stays blank.

    Rejects control characters (HTTP header injection / breakage) and malformed
    contact emails without ever echoing the value in the raised message.
    """
    if not isinstance(raw, str):
        raise ValueError("values must be strings")
    value = raw.strip()
    if not value:
        return ""
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError("control characters are not allowed")
    if name == CONTACT_EMAIL_ENV and ("@" not in value or any(ch.isspace() for ch in value)):
        raise ValueError("invalid contact email")
    return value


def apply_import(data):
    """Validate a flat JSON mapping and merge it into the store; return (applied, changed).

    All-or-nothing validation before save: unknown names, non-string values, control characters
    (header injection guard), or a malformed contact email raise ValueError with a message that
    never echoes input values or unknown key names. Blank strings are skipped, never overwrite.
    """
    if not isinstance(data, dict):
        raise ValueError("expected a JSON object")
    allowed = set(writable_names())
    if any(not isinstance(key, str) or key not in allowed for key in data):
        raise ValueError("unsupported field name")
    updates = {}
    for name, raw in data.items():
        value = clean_value(name, raw)
        if value:
            updates[name] = value
    if not updates:
        raise ValueError("no non-empty credentials to import")
    before = load()
    merged = dict(before)
    merged.update(updates)
    openaire_changed = merged.get("OPENAIRE_REFRESH_TOKEN") != before.get("OPENAIRE_REFRESH_TOKEN")
    save(merged)
    if openaire_changed:
        invalidate_openaire_token_cache()
    changed = sum(1 for key, value in updates.items() if before.get(key) != value)
    return len(updates), changed


EXPORT_FORMAT = "academic-research-credentials-encrypted"
KDF_ITERATIONS = 200_000
MIN_KDF_ITERATIONS = 100_000
MAX_KDF_ITERATIONS = 1_000_000
_AAD = b"academic-research-credentials:v1"


def valid_export_password(password):
    """True only for exactly six ASCII digits (0-9); rejects full-width/other Unicode digits."""
    return isinstance(password, str) and len(password) == 6 and all("0" <= ch <= "9" for ch in password)


def _derive_key(password, salt, iterations):
    return hashlib.pbkdf2_hmac("sha256", password.encode("ascii"), salt, iterations, dklen=32)


def encrypt_export(password):
    """Encrypt export_data() into a .json envelope with AES-256-GCM (key via PBKDF2-SHA256)."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if not valid_export_password(password):
        raise ValueError("password must be exactly 6 ASCII digits")
    salt, nonce = os.urandom(16), os.urandom(12)
    plain = json.dumps(export_data(), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    cipher_text = AESGCM(_derive_key(password, salt, KDF_ITERATIONS)).encrypt(nonce, plain, _AAD)
    return {
        "format": EXPORT_FORMAT,
        "version": 1,
        "kdf": "PBKDF2-HMAC-SHA256",
        "iterations": KDF_ITERATIONS,
        "salt": base64.b64encode(salt).decode("ascii"),
        "cipher": "AES-256-GCM",
        "nonce": base64.b64encode(nonce).decode("ascii"),
        "ciphertext": base64.b64encode(cipher_text).decode("ascii"),
    }


def _decode_b64(value, expected_len=None):
    if not isinstance(value, str) or len(value) > 200_000:
        raise ValueError("invalid envelope encoding")
    raw = base64.b64decode(value, validate=True)
    if expected_len is not None and len(raw) != expected_len:
        raise ValueError("invalid envelope field length")
    return raw


def decrypt_export(envelope, password):
    """Decrypt a validated envelope and return the inner dict (never writes the store)."""
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if not valid_export_password(password):
        raise ValueError("password must be exactly 6 ASCII digits")
    if not isinstance(envelope, dict):
        raise ValueError("expected an encrypted export envelope")
    if (envelope.get("format") != EXPORT_FORMAT
            or type(envelope.get("version")) is not int or envelope.get("version") != 1
            or envelope.get("kdf") != "PBKDF2-HMAC-SHA256"
            or envelope.get("cipher") != "AES-256-GCM"):
        raise ValueError("unsupported encrypted export format")
    iterations = envelope.get("iterations")
    if type(iterations) is not int or not MIN_KDF_ITERATIONS <= iterations <= MAX_KDF_ITERATIONS:
        raise ValueError("unsupported KDF iteration count")
    try:
        salt = _decode_b64(envelope.get("salt"), expected_len=16)
        nonce = _decode_b64(envelope.get("nonce"), expected_len=12)
        cipher_text = _decode_b64(envelope.get("ciphertext"))
        if len(cipher_text) < 17 or len(cipher_text) > 150_000:
            raise ValueError("invalid ciphertext length")
        plain = AESGCM(_derive_key(password, salt, iterations)).decrypt(nonce, cipher_text, _AAD)
        inner = json.loads(plain.decode("utf-8"))
    except InvalidTag:
        raise ValueError("wrong password or corrupted export file") from None
    except (UnicodeDecodeError, ValueError, TypeError):
        raise ValueError("invalid encrypted export payload") from None
    if not isinstance(inner, dict):
        raise ValueError("decrypted payload is not an object")
    return inner


def availability(routes):
    """Tool-level usability for the current credential state.

    `routes` maps public tool name -> backend name. Each entry reports one of three
    states: `ready` (works as configured), `degraded` (works, but a missing optional
    credential costs rate limit or coverage), `unconfigured` (cannot work at all).
    """
    stored = load()
    result = {}
    for tool, backend in routes.items():
        spec = SOURCES.get(backend) or {}
        names = spec.get("any_of", ())
        unset = tuple(n for n in names if not (stored.get(n) or os.environ.get(n)))
        # `any_of` means one name satisfies the chain, not every name.
        satisfied = not names or len(unset) < len(names)
        if satisfied or tool in spec.get("anonymous_tools", ()):
            state, missing = "ready", ()
        elif spec.get("required"):
            state, missing = "unconfigured", unset
        else:
            state, missing = "degraded", unset
        result[tool] = {"backend": backend, "state": state, "missing": missing}
    return result


_CHECK_ORDER = {
    "invalid": 0,
    "missing_required": 1,
    "format_error": 2,
    "unverified": 3,
    "stored_only": 4,
    "missing_optional": 5,
    "ok": 6,
    "no_cred": 7,
}


def _check_row(info, state, tone, status_text, detail):
    return {
        "backend": info["backend"],
        "label": info["label"],
        "state": state,
        "tone": tone,
        "status_text": status_text,
        "detail": detail,
        "apply_url": info["apply_url"],
    }


def _live_probe(backend, value, timeout):
    """Send one minimal request to the backend carrying `value`; return body bytes on HTTP 2xx.

    Never called for OpenAIRE: exchanging its refresh token rotates it upstream.
    """
    from academic_http import HttpError, RetryPolicy, fetch

    policy = RetryPolicy(attempts=1, backoff_base=0.0, deadline=timeout + 2.0)
    encode = urllib.parse.urlencode
    if backend == "core":
        url = "https://api.core.ac.uk/v3/search/outputs/?" + encode({"q": "test", "limit": 1})
        return fetch(url, headers={"Authorization": f"Bearer {value}"},
                     timeout=timeout, retry=policy)
    if backend == "serper":
        return fetch("https://google.serper.dev/search", headers={"X-API-KEY": value},
                     method="POST", body={"q": "test", "num": 1}, timeout=timeout, retry=policy)
    if backend == "tavily":
        return fetch("https://api.tavily.com/search",
                     headers={"Authorization": f"Bearer {value}"}, method="POST",
                     body={"query": "test", "max_results": 1, "search_depth": "basic",
                           "api_key": value},
                     timeout=timeout, retry=policy)
    if backend == "openalex":
        url = "https://api.openalex.org/works?" + encode({"per-page": 1, "api_key": value})
        return fetch(url, timeout=timeout, retry=policy)
    if backend == "semantic-scholar":
        paper = urllib.parse.quote("DOI:10.1038/nature12373", safe="")
        return fetch(f"https://api.semanticscholar.org/graph/v1/paper/{paper}?fields=title",
                     headers={"x-api-key": value}, timeout=timeout, retry=policy)
    if backend == "pubmed":
        url = ("https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?"
               + encode({"db": "pubmed", "term": "cancer", "retmode": "json",
                         "retmax": 1, "api_key": value}))
        body = fetch(url, timeout=timeout, retry=policy)
        low = (body.decode("utf-8", "replace") if isinstance(body, bytes) else str(body)).lower()
        if "<error>" in low and "api key" in low:
            raise HttpError("ncbi api key rejected in body", status=400, retryable=False)
        return body
    if backend == "opencitations":
        ident = "doi:" + urllib.parse.quote("10.1038/nature12373", safe="")
        return fetch(f"https://api.opencitations.net/index/v2/citations/{ident}",
                     headers={"authorization": value}, timeout=timeout, retry=policy)
    if backend == "unpaywall":
        url = "https://api.unpaywall.org/v2/10.1038/nature12373?" + encode({"email": value})
        return fetch(url, timeout=timeout, retry=policy)
    raise ValueError(f"no live probe for backend {backend}")


def _evaluate_probe(info, value, timeout, prober):
    from academic_http import HttpError

    backend = info["backend"]
    try:
        prober(backend, value, timeout)
    except HttpError as exc:
        status = exc.status
        message = str(exc).lower()
        if status in (401, 403):
            if any(mark in message for mark in ("<html", "attention required", "just a moment", "cloudflare")):
                return _check_row(info, "unverified", "warn", "暂时无法确认",
                                  f"源站返回 HTTP {status} 拦截页（疑似防火墙/反爬拦截而非鉴权结果），不能据此判定凭据无效。")
            if any(mark in message for mark in (
                    "not enough credits", "insufficient credits", "insufficient_quota",
                    "exceeded your current quota", "billing")):
                return _check_row(info, "unverified", "warn", "暂时无法确认",
                                  f"源站返回 HTTP {status} 并提示额度/配额或账单受限：key 本身可能有效但配额不足，请核对账户额度。")
            detail = (f"源站返回 HTTP {status}，凭据被拒绝或权限不足，请核对或重新申请。"
                      if backend != "unpaywall" else
                      f"Unpaywall 返回 HTTP {status}，拒绝了该邮箱；请填写真实有效的联系邮箱（不要用示例/占位邮箱）。")
            return _check_row(info, "invalid", "must", "无效（源站拒绝）", detail)
        ncbi_bad_key = (backend == "pubmed" and status == 400
                        and ("api key" in message or "apikey" in message))
        tavily_bad_key = (backend == "tavily" and status == 400
                          and ("api_key" in message or "api key" in message))
        if ncbi_bad_key or tavily_bad_key:
            return _check_row(info, "invalid", "must", "无效（源站拒绝）",
                              f"源站返回 HTTP {status} 并指出 API key 无效，请核对或重新申请。")
        if status is None:
            detail = "网络超时、连接失败或域名无法解析；不能据此判定凭据无效，请检查网络/代理后重试。"
        elif status == 429 or status >= 500:
            detail = f"源站限流或暂时不可用（HTTP {status}）；不能据此判定凭据无效，请稍后重试。"
        else:
            detail = f"源站返回 HTTP {status}，未能确认该凭据是否有效，请稍后重试。"
        return _check_row(info, "unverified", "warn", "暂时无法确认", detail)
    except Exception:
        return _check_row(info, "unverified", "warn", "暂时无法确认",
                          "检查过程中出现异常，未能确认；不能据此判定凭据无效，请稍后重试。")
    if backend == "opencitations":
        return _check_row(info, "ok", "ok", "请求成功（接口可达）",
                          "OpenCitations 接口返回 200；该接口部分场景允许匿名访问，令牌是否单独鉴权以受限调用为准。")
    if backend == "unpaywall":
        return _check_row(info, "ok", "ok", "邮箱可用（Unpaywall 已接受）",
                          "Unpaywall 已接受该联系邮箱请求。")
    return _check_row(info, "ok", "ok", "验证通过", "源站已正常接受该凭据请求。")


def _check_source(info, merged, timeout, prober):
    backend = info["backend"]
    kind = info["kind"]
    if kind == "none":
        note = "匿名即可检索；contact email 仅帮助进入 polite pool。" if info["email_helps"] else "该源无需 key/token 即可使用。"
        return _check_row(info, "no_cred", "plain", "无需凭据", note)
    value = ""
    for name in info["env"]:
        raw = merged.get(name)
        if isinstance(raw, str) and raw.strip():
            value = raw.strip()
            break
        env_raw = os.environ.get(name)
        if isinstance(env_raw, str) and env_raw.strip():
            value = env_raw.strip()
            break
    if not value:
        if info["required"]:
            detail = (f"无 key 时仅可用：{', '.join(info['anonymous_tools'])}；其余功能需要该 key。"
                      if info["anonymous_tools"] else "未在凭据存储或本次表单中找到该必填凭据，相关源工具不可用。")
            return _check_row(info, "missing_required", "must", "缺失（必需）", detail)
        detail = ("未填写也可正常检索 PubMed（约 3 次/秒），填写后约 10 次/秒。"
                  if backend == "pubmed" else "可选凭据，未填写不会报错，仅影响速率或覆盖范围。")
        return _check_row(info, "missing_optional", "plain", "未配置（可选）", detail)
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value) or (
            kind == "key" and any(ch.isspace() for ch in value)):
        return _check_row(info, "format_error", "must", "格式不正确",
                          "凭据含控制字符或内部空白字符，未发送在线请求；请检查是否多粘贴了空格或换行。")
    if kind == "email" and ("@" not in value or any(ch.isspace() for ch in value)):
        return _check_row(info, "format_error", "must", "格式不正确",
                          "邮箱格式不正确（需含 @ 且不含空白），未发送在线请求。")
    if backend == "openaire":
        return _check_row(info, "stored_only", "plain", "已填写（未在线验证）",
                          "OpenAIRE 刷新令牌在线兑换会触发令牌轮换，为避免使现有令牌失效，此处不做在线兑换；"
                          "实际可用性以 OpenAIRE 检索结果为准。")
    return _evaluate_probe(info, value, timeout, prober)


def check_credentials(overrides=None, timeout=12.0, prober=None):
    """Check stored + optional unsaved form values without writing store or token cache.

    Network timeouts/429/5xx map to `unverified`, never `invalid`. OpenAIRE refresh tokens
    are never exchanged online here because exchange rotates the token. Credentials supplied
    through process environment variables (MCP host env) are honoured like availability() does.
    """
    merged = load()
    used_overrides = False
    if isinstance(overrides, dict):
        for name, raw in overrides.items():
            if name in writable_names() and isinstance(raw, str) and raw.strip():
                merged[name] = raw.strip()
                used_overrides = True
    probe_fn = prober or _live_probe
    infos = [source_info(name) for name in SOURCES]
    needs_probe = []
    rows_by_backend = {}
    for info in infos:
        backend = info["backend"]
        if (info["kind"] == "key" and backend != "openaire") or info["kind"] == "email":
            needs_probe.append(info)
    pool = ThreadPoolExecutor(max_workers=8) if needs_probe else None
    try:
        futures = {}
        if pool is not None:
            for info in needs_probe:
                futures[info["backend"]] = pool.submit(_check_source, info, merged, timeout, probe_fn)
        for info in infos:
            backend = info["backend"]
            if backend in futures:
                try:
                    rows_by_backend[backend] = futures[backend].result(timeout=timeout + 4.0)
                except Exception:
                    rows_by_backend[backend] = _check_row(
                        info, "unverified", "warn", "暂时无法确认",
                        "检查超时或未能完成，不能据此判定凭据无效；请稍后重试。")
            else:
                rows_by_backend[backend] = _check_source(info, merged, timeout, probe_fn)
    finally:
        if pool is not None:
            pool.shutdown(wait=False)
    order_index = {name: i for i, name in enumerate(SOURCES)}
    rows = sorted(rows_by_backend.values(),
                  key=lambda r: (_CHECK_ORDER[r["state"]], order_index[r["backend"]]))
    counts = {state: 0 for state in _CHECK_ORDER}
    for row in rows:
        counts[row["state"]] += 1
    return {"counts": counts, "rows": rows, "used_overrides": used_overrides}

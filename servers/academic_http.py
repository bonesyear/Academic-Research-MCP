"""Deep HTTP transport: a small interface hiding retry, deadline, typed errors and redaction."""

import email.utils
import http.client
import json
import math
import os
import random
import re
import site
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VENDOR = str(ROOT / "vendor")
site.addsitedir(VENDOR)
sys.path.insert(0, VENDOR)

CONTACT_EMAIL = (
    os.environ.get("ACADEMIC_CONTACT_EMAIL")
    or os.environ.get("UNPAYWALL_EMAIL")
    or os.environ.get("OPENALEX_DEFAULT_EMAIL")
    or ""
)
USER_AGENT_NO_CONTACT = "AcademicResearchMCP/1.0"
USER_AGENT = (
    f"{USER_AGENT_NO_CONTACT} (mailto:{CONTACT_EMAIL})" if CONTACT_EMAIL else USER_AGENT_NO_CONTACT
)
def _positive_float(raw, default):
    """Parse a positive finite float; blank, non-numeric or non-positive values use default."""
    try:
        text = str(raw or "").strip()
        value = float(text) if text else default
    except (TypeError, ValueError):
        return float(default)
    return value if math.isfinite(value) and value > 0 else float(default)


PER_ATTEMPT_TIMEOUT = _positive_float(os.environ.get("ACADEMIC_TIMEOUT"), 60.0)
# shortcut: 32 MB keeps the documented 23.3 MB Crossref page working; raise it if a real
# upstream needs more.
MAX_BODY_BYTES = 32 * 1024 * 1024

RETRYABLE_STATUS = frozenset({429}) | frozenset(range(500, 600))
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
REDACTED = "<REDACTED>"
_SECRET_PARAMS = (
    "api_key", "apikey", "access_token", "auth_token", "refresh_token", "refreshtoken",
    "client_secret", "id_token", "authorization", "password", "secret", "token", "email", "key",
)
_SECRET_COMPACT_NAMES = frozenset(name.replace("_", "") for name in _SECRET_PARAMS)
_KEY_SEP = r"(?:[_-]|%5[fF])?"
_SECRET_KEY_PATTERN = (
    rf"api{_KEY_SEP}key|access{_KEY_SEP}token|refresh{_KEY_SEP}token|auth{_KEY_SEP}token|"
    rf"client{_KEY_SEP}secret|id{_KEY_SEP}token|"
    r"authorization|password|secret|token|email|key"
)
_SECRET_RE = re.compile(r"([?&](?:" + _SECRET_KEY_PATTERN + r")=)[^&]*", re.IGNORECASE)
# Credentials carried in a header rather than the query string; their values must be scrubbed
# from any upstream echo even when the body never names them.
_SECRET_HEADERS = ("authorization", "x-api-key")


def _is_secret_name(name):
    return (isinstance(name, str)
            and name.lower().replace("_", "").replace("-", "") in _SECRET_COMPACT_NAMES)


def _replace_body_secret(match):
    prefix = match.group("prefix")
    if match.group("dq") is not None:
        return f'{prefix}"{REDACTED}"'
    if match.group("sq") is not None:
        return f"{prefix}'{REDACTED}'"
    return prefix + REDACTED


# Upstream may echo a credential we never sent (e.g. a rotated refresh token), so scrub by name too.
# Matches snake_case/camelCase/percent-encoded keys and consumes quoted values through the closing
# quote (including spaces/commas/escapes) so the tail of a secret cannot survive.
_BODY_SECRET_RE = re.compile(
    r"(?P<prefix>(?<![\w])(?:[\"'])?(?:" + _SECRET_KEY_PATTERN + r")(?:[\"'])?\s*[=:]\s*)"
    r"(?:\"(?P<dq>(?:[^\"\\]|\\.)*)\"|'(?P<sq>(?:[^'\\]|\\.)*)'|(?P<uq>[^\s&,;\"']+))",
    re.IGNORECASE,
)


class HttpError(RuntimeError):
    """Typed transport failure. Subclasses RuntimeError so existing except clauses keep working."""

    def __init__(self, message, *, status=None, url="", retryable=False):
        super().__init__(message)
        self.status = status
        self.url = url
        self.retryable = bool(retryable)


_DEADLINE_AT = None  # legacy module fallback; per-thread state lives in _LOCAL
_LOCAL = threading.local()


class _BoundedDrain:
    """Cap stdlib's `fp.read()` (called with no size limit) before a redirect is followed."""

    def __init__(self, fp):
        self._fp = fp

    def __getattr__(self, name):
        return getattr(self._fp, name)

    def read(self, n=-1):
        if n is None or n < 0 or n > MAX_BODY_BYTES + 1:
            n = MAX_BODY_BYTES + 1
        return self._fp.read(n)

    def close(self):
        return self._fp.close()


class _SafeRedirects(urllib.request.HTTPRedirectHandler):
    """Follow redirects without handing credentials or the contact email to another host."""

    def http_error_302(self, req, fp, code, msg, headers):
        try:
            return super().http_error_302(req, _BoundedDrain(fp), code, msg, headers)
        except HttpError:
            # Deadline guard in redirect_request raises before stdlib reaches fp.close().
            if fp is not None:
                fp.close()
            raise

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Thread-local first so concurrent tool calls in one backend never overwrite
        # each other's redirect deadline; fall back to the module global for tests.
        deadline_at = getattr(_LOCAL, "deadline_at", None)
        if deadline_at is None:
            deadline_at = _DEADLINE_AT
        if deadline_at is not None and time.monotonic() > deadline_at:
            raise HttpError("Redirect chain exceeded the call deadline",
                            status=code, url=redact_url(newurl), retryable=False)
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is None:
            return None
        old, target = urllib.parse.urlsplit(req.full_url), urllib.parse.urlsplit(newurl)
        # Any scheme/host/port change, not just a new hostname: a same-host downgrade to http
        # would otherwise still carry the credentials, in plaintext.
        if (old.scheme, old.netloc) != (target.scheme, target.netloc):
            for name in list(new.headers):
                if name.lower() in _SECRET_HEADERS:
                    del new.headers[name]
            # ADR-0012 discloses the email to the hosts we call, not to a host they redirect to.
            if CONTACT_EMAIL and "User-agent" in new.headers:
                new.headers["User-agent"] = USER_AGENT_NO_CONTACT
            # A Location that keeps the query would carry api_key=/email= to the new origin.
            new.full_url = _without_secret_params(newurl)
        return new


urllib.request.install_opener(urllib.request.build_opener(_SafeRedirects()))


def _default_deadline():
    override = _positive_float(os.environ.get("ACADEMIC_HTTP_DEADLINE"), 0.0)
    if override > 0:
        return override
    # Stay inside the gateway's call timeout so a backend never outlives its own dispatch.
    return 0.75 * _positive_float(os.environ.get("ACADEMIC_GATEWAY_CALL_TIMEOUT"), 120.0)


@dataclass(frozen=True)
class RetryPolicy:
    attempts: int = 3
    backoff_base: float = 2.0
    deadline: float = field(default_factory=_default_deadline)


DEFAULT_RETRY = RetryPolicy()


@dataclass(frozen=True)
class HostRate:
    """Upstream-declared pacing for one host: start-to-start spacing plus the 429 backoff shape."""

    interval: float
    backoff_cap: float = 0.0
    jitter: float = 0.0


def _declared_rates():
    # Verified against NCBI policy (3 req/s anonymous, 10 req/s with key) and the vendored
    # Semantic Scholar values (5s anonymous / 2s keyed); anything not listed is unthrottled.
    # The PMC ID Converter is the same NCBI account and was paced by the same queue upstream.
    ncbi = HostRate(0.100 if os.environ.get("NCBI_API_KEY") else 0.334,
                    backoff_cap=30.0, jitter=0.25)
    return {
        "eutils.ncbi.nlm.nih.gov": ncbi,
        "pmc.ncbi.nlm.nih.gov": ncbi,
        "api.semanticscholar.org": HostRate(
            2.0 if os.environ.get("SEMANTIC_SCHOLAR_API_KEY") else 5.0),
    }


HOST_RATES = _declared_rates()
_NEXT_ALLOWED = {}
_GATE_LOCK = threading.Lock()
# Every credential value this thread has sent upstream, so an error raised outside the
# transport (adapter projection, validation) can still honour invariant A without one
# thread's begin_call() wiping another concurrent tool call's redaction set.
def _sent_secrets():
    values = getattr(_LOCAL, "sent_secrets", None)
    if values is None:
        values = _LOCAL.sent_secrets = set()
    return values


def _claim_slot(host, interval, max_wait=None):
    """Reserve the next allowed start for host and return the wait. Reserving under a lock keeps
    concurrent callers on distinct slots instead of waking together and breaking the spacing.
    If max_wait is given and exceeded, no slot is reserved (no phantom queue growth)."""
    now = time.monotonic()
    with _GATE_LOCK:
        start = max(now, _NEXT_ALLOWED.get(host, 0.0))
        wait = start - now
        if max_wait is None or wait < max_wait:
            _NEXT_ALLOWED[host] = start + interval
        return wait


def _backoff(policy, attempt, rate):
    delay = policy.backoff_base ** attempt
    if rate is None or not rate.backoff_cap:
        return delay
    delay = min(delay, rate.backoff_cap)
    return delay * (1.0 + rate.jitter * (2.0 * random.random() - 1.0)) if rate.jitter else delay


def _encode_body(body, headers):
    if body is None:
        return None, headers
    if isinstance(body, (dict, list)):
        return json.dumps(body).encode("utf-8"), {**headers, "Content-Type": "application/json"}
    if isinstance(body, str):
        return body.encode("utf-8"), headers
    return body, headers


def _body_secret_values(payload):
    if isinstance(payload, (dict, list)):
        found, stack = set(), [payload]
        while stack:
            node = stack.pop()
            if isinstance(node, list):
                stack.extend(item for item in node if isinstance(item, (dict, list)))
                continue
            for name, value in node.items():
                if isinstance(value, (dict, list)):
                    stack.append(value)
                elif _is_secret_name(name) and isinstance(value, str) and value:
                    found.add(value)
        return found
    if isinstance(payload, bytes):
        text = payload.decode("utf-8", "replace")
    elif isinstance(payload, str):
        text = payload
    else:
        return set()
    try:
        return _body_secret_values(json.loads(text))
    except json.JSONDecodeError:
        return {value for name, value in urllib.parse.parse_qsl(text, keep_blank_values=True)
                if _is_secret_name(name) and value}


def redact_url(url):
    return _SECRET_RE.sub(r"\1" + REDACTED, url)


def _without_secret_params(url):
    parts = urllib.parse.urlsplit(url)
    pairs = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    if not any(_is_secret_name(name) for name, _ in pairs):
        return url
    kept = urllib.parse.urlencode([(n, v) for n, v in pairs if not _is_secret_name(n)])
    return urllib.parse.urlunsplit(parts._replace(query=kept))


def _secret_values(url, headers, payload=None):
    values = _body_secret_values(payload)
    query = urllib.parse.urlsplit(url).query
    for name, value in urllib.parse.parse_qsl(query, keep_blank_values=True):
        if _is_secret_name(name) and value:
            values.add(value)
    for name, value in (headers or {}).items():
        if name.lower() in _SECRET_HEADERS and value:
            text = str(value)
            values.add(text)
            parts = text.split()
            if len(parts) == 2:
                values.add(parts[1])
    return values


def _scrub(text, values):
    variants = set()
    for value in values:
        if value:
            variants.add(value)
            variants.add(urllib.parse.quote(value, safe=""))
            variants.add(urllib.parse.quote_plus(value))
    for value in sorted(variants, key=len, reverse=True):
        text = text.replace(value, REDACTED)
    return _BODY_SECRET_RE.sub(_replace_body_secret, text)


def scrub_error(text):
    """Invariant A for an error the transport did not raise: scrub against what we sent."""
    return _scrub(str(text), _sent_secrets())


def begin_call():
    """Scope invariant A to one tool invocation: forget secrets sent by earlier calls.

    Without this the set grows for the life of the thread and one call's value would be
    redacted out of every later, unrelated error message.
    """
    _sent_secrets().clear()


def _retry_after(headers):
    raw = (headers or {}).get("Retry-After")
    if raw is None:
        return None
    try:
        return max(0.0, float(int(raw)))
    except (TypeError, ValueError, OverflowError):
        pass
    # Retry-After may also be an HTTP-date; ignoring it silently falls back to our own backoff.
    try:
        parsed = email.utils.parsedate_tz(str(raw))
        if parsed is None:
            return None
        return max(0.0, email.utils.mktime_tz(parsed) - time.time())
    except (TypeError, ValueError, OverflowError):
        return None


def _fetch(url, *, headers=None, timeout=None, retry=None, method="GET", body=None,
           idempotent=None, min_interval=None, reject=None):
    policy = retry or DEFAULT_RETRY
    cap = PER_ATTEMPT_TIMEOUT if timeout is None else float(timeout)
    all_headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if headers:
        all_headers.update(headers)
    method = (method or "GET").upper()
    payload, all_headers = _encode_body(body, all_headers)
    safe_url = redact_url(url)
    secrets = _secret_values(url, all_headers, payload)
    _sent_secrets().update(secrets)
    host = urllib.parse.urlsplit(url).hostname or ""
    rate = HOST_RATES.get(host)
    # The table is a floor: an adapter may declare a stricter rate but can never weaken one.
    interval = max(rate.interval if rate else 0.0, float(min_interval or 0.0))
    # Retrying a non-idempotent call can duplicate an upstream write, so the caller must opt in.
    retryable_call = bool(idempotent) if idempotent is not None else method in SAFE_METHODS
    attempts = max(1, policy.attempts) if retryable_call else 1
    start = time.monotonic()
    _LOCAL.deadline_at = start + policy.deadline
    last_message, last_status = "no attempt completed", None

    try:
        for attempt in range(attempts):
            remaining = policy.deadline - (time.monotonic() - start)
            if remaining <= 0:
                break
            if interval > 0:
                wait = _claim_slot(host, interval, max_wait=remaining)
                if wait >= remaining:
                    raise HttpError(
                        f"Throttle wait of {wait:.1f}s exceeds the remaining deadline",
                        status=None, url=safe_url, retryable=True)
                if wait > 0:
                    time.sleep(wait)
                    remaining = policy.deadline - (time.monotonic() - start)
                    if remaining <= 0:
                        break
            req = urllib.request.Request(url, data=payload, headers=all_headers, method=method)
            try:
                with urllib.request.urlopen(req, timeout=min(cap, remaining)) as response:
                    status = getattr(response, "status", None) or response.getcode()
                    data = response.read(MAX_BODY_BYTES + 1)
                    if len(data) > MAX_BODY_BYTES:
                        raise HttpError(f"Response body exceeded {MAX_BODY_BYTES} bytes",
                                        status=status, url=safe_url, retryable=False)
            except urllib.error.HTTPError as exc:
                try:
                    raw_detail = exc.read(400)
                except (http.client.HTTPException, OSError) as read_exc:
                    last_message, last_status = f"Network error: {_scrub(str(read_exc), secrets)}", None
                    if attempt == attempts - 1:
                        raise HttpError(last_message, status=None, url=safe_url,
                                        retryable=retryable_call) from read_exc
                    delay = _backoff(policy, attempt, rate)
                else:
                    detail = _scrub(raw_detail.decode("utf-8", errors="replace"), secrets)
                    last_message, last_status = f"HTTP {exc.code}: {detail}", exc.code
                    retryable = exc.code in RETRYABLE_STATUS and retryable_call
                    if not retryable or attempt == attempts - 1:
                        raise HttpError(last_message, status=exc.code, url=safe_url,
                                        retryable=retryable) from exc
                    delay = _retry_after(exc.headers)
                    if delay is None:
                        delay = _backoff(policy, attempt, rate)
            except (urllib.error.URLError, TimeoutError, http.client.HTTPException, OSError) as exc:
                reason = _scrub(str(getattr(exc, "reason", exc)), secrets)
                last_message, last_status = f"Network error: {reason}", None
                if attempt == attempts - 1:
                    raise HttpError(last_message, status=None, url=safe_url,
                                    retryable=retryable_call) from exc
                delay = _backoff(policy, attempt, rate)
            else:
                # Some upstreams report a failure inside a 200 body (NCBI's XML <ERROR>, an HTML
                # rate-limit page). The caller owns that predicate; the transport keeps the retry.
                message = reject(data) if reject is not None else None
                if message:
                    # The predicate reads the raw body, so its message can echo a credential we sent.
                    message = _scrub(message, secrets)
                if not message:
                    return data, status
                last_message, last_status = message, status
                if attempt == attempts - 1:
                    raise HttpError(message, status=status, url=safe_url, retryable=retryable_call)
                delay = _backoff(policy, attempt, rate)
            remaining = policy.deadline - (time.monotonic() - start)
            if delay >= remaining:
                break
            time.sleep(delay)

        raise HttpError(f"Retry budget exhausted: {last_message}", status=last_status,
                        url=safe_url, retryable=retryable_call)
    finally:
        _LOCAL.deadline_at = None


def fetch(url, *, headers=None, timeout=None, retry=None, method="GET", body=None,
          idempotent=None, min_interval=None, reject=None):
    """Return the raw body bytes. Non-safe methods are never retried unless idempotent=True.

    `reject(body)` returns a message to treat a 200 body as a retryable failure, or None.
    """
    data, _ = _fetch(url, headers=headers, timeout=timeout, retry=retry, method=method, body=body,
                     idempotent=idempotent, min_interval=min_interval, reject=reject)
    return data


def fetch_json(url, *, headers=None, timeout=None, retry=None, method="GET", body=None,
               idempotent=None, min_interval=None, reject=None):
    """Return the parsed JSON (dict or list). Raises HttpError on any failure."""
    data, status = _fetch(url, headers=headers, timeout=timeout, retry=retry, method=method,
                          body=body, idempotent=idempotent, min_interval=min_interval,
                          reject=reject)
    try:
        return json.loads(data)
    except json.JSONDecodeError as exc:
        raise HttpError("Upstream returned a non-JSON response", status=status,
                        url=redact_url(url), retryable=False) from exc
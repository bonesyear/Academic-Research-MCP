"""Shared fakes for HTTP tests: deterministic env + stubbed urlopen. No real upstream, no real credentials."""
import io
import json
import os
import urllib.error
from unittest import mock

TEST_EMAIL = "test-contact@example.com"

# Force deterministic identity/timeout env BEFORE any backend module is imported.
os.environ["ACADEMIC_CONTACT_EMAIL"] = TEST_EMAIL
os.environ["UNPAYWALL_EMAIL"] = TEST_EMAIL
os.environ["OPENALEX_DEFAULT_EMAIL"] = TEST_EMAIL
os.environ["ACADEMIC_TIMEOUT"] = "60"
os.environ["ACADEMIC_GATEWAY_CALL_TIMEOUT"] = "120"
os.environ.pop("ACADEMIC_HTTP_DEADLINE", None)
os.environ.pop("OPENALEX_TIMEOUT", None)
os.environ["OPENALEX_API_KEY"] = ""
os.environ["CORE_API_KEY"] = "test-core-key"
os.environ["OPENCITATIONS_ACCESS_TOKEN"] = ""
os.environ["OPENAIRE_REFRESH_TOKEN"] = ""
os.environ["OPENAIRE_TOKEN_CACHE"] = ""  # never read/write the real token cache


class FakeResponse:
    def __init__(self, body, status=200, headers=None):
        if isinstance(body, bytes):
            self._body = body
        elif isinstance(body, str):
            self._body = body.encode("utf-8")
        else:
            self._body = json.dumps(body).encode("utf-8")
        self.status = status
        self.headers = headers or {}

    def read(self, n=-1):
        return self._body if n is None or n < 0 else self._body[:n]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def http_error(code, body="", url="https://upstream.test/x", headers=None):
    raw = body.encode("utf-8") if isinstance(body, str) else body
    return urllib.error.HTTPError(url, code, "err", headers or {}, io.BytesIO(raw))


def network_error(reason="timed out"):
    return urllib.error.URLError(reason)


def raise_outcome(item):
    """Re-arm a fake HTTPError body so every retry attempt reads the full detail."""
    fp = getattr(item, "fp", None)
    if fp is not None and hasattr(fp, "seek"):
        fp.seek(0)
    raise item


def stub_urlopen(script):
    """script: FakeResponse | Exception | callable(req). The last item repeats for extra attempts."""
    calls = []

    def fake(req, timeout=None):
        calls.append({"url": req.full_url, "headers": dict(req.headers), "timeout": timeout})
        item = script[min(len(calls) - 1, len(script) - 1)]
        if callable(item):
            item = item(req)
        if isinstance(item, Exception):
            raise_outcome(item)
        return item

    return fake, calls


def call_tool(script, fn, *args, **kwargs):
    """Invoke a backend tool with urlopen stubbed and sleep neutralized. Returns (raw, calls)."""
    fake, calls = stub_urlopen(script)
    with mock.patch("urllib.request.urlopen", fake), mock.patch("time.sleep"):
        raw = fn(*args, **kwargs)
    return raw, calls


def call_json(script, fn, *args, **kwargs):
    raw, calls = call_tool(script, fn, *args, **kwargs)
    return json.loads(raw), calls
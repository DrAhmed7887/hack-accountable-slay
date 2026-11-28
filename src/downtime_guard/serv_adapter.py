"""Fail-closed stdlib HTTPS client for the SERV inference API (advisory only).

Never raises anything except NotConfigured / ServCallFailed. The key comes from the
environment only. Callers must strip patient identifiers before sending text.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, Mapping, Optional

ENDPOINT = "https://inference-api.openserv.ai/v1/chat/completions"
TIMEOUT_SECONDS = 20
API_KEY_ENV = "SERV_API_KEY"
MODEL_ENV = "SERV_MODEL"
DEFAULT_MODEL = "serv-default"   # placeholder: set SERV_MODEL to a real model id
MAX_RESPONSE_BYTES = 65536

# Required keys and accepted types for the advisory JSON object.
RESPONSE_SCHEMA = {
    "drug": "str", "dose_value": "number|null", "dose_unit": "str|null", "route": "str|null",
    "time_hhmm": "str|null", "quote": "str", "confidence": "number",
}

_SYSTEM_PROMPT = (
    "You normalise one paper medication-administration note. Reply with a single JSON object with exactly "
    "these keys: drug (string), dose_value (number or null), dose_unit (string or null), route (string or null), "
    "time_hhmm (string HH:MM or null), quote (exact substring of the note supporting the drug), "
    "confidence (number 0..1). Use null for anything not explicitly written. Never guess."
)


class NotConfigured(Exception):
    """API key (or a usable endpoint) is missing."""


class ServCallFailed(Exception):
    """Transport, HTTP, timeout or schema failure. Callers must fall back to deterministic refusal."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


def _is_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def validate_advisory(obj: Any) -> Dict[str, Any]:
    if not isinstance(obj, dict) or set(obj) != set(RESPONSE_SCHEMA):
        raise ServCallFailed("advisory does not match schema keys")
    if not isinstance(obj["drug"], str) or not isinstance(obj["quote"], str):
        raise ServCallFailed("drug/quote must be strings")
    if obj["dose_value"] is not None and not _is_number(obj["dose_value"]):
        raise ServCallFailed("dose_value must be number or null")
    for k in ("dose_unit", "route", "time_hhmm"):
        if obj[k] is not None and not isinstance(obj[k], str):
            raise ServCallFailed("%s must be string or null" % k)
    if not _is_number(obj["confidence"]) or not 0.0 <= obj["confidence"] <= 1.0:
        raise ServCallFailed("confidence must be a number in [0,1]")
    return obj


class ServClient:
    def __init__(self, endpoint: str = ENDPOINT, timeout: float = TIMEOUT_SECONDS,
                 env: Optional[Mapping[str, str]] = None, allow_insecure_loopback: bool = False):
        self.endpoint = endpoint
        self.timeout = timeout
        self._env = env if env is not None else os.environ
        parsed = urllib.parse.urlparse(endpoint)
        loopback = parsed.hostname in ("127.0.0.1", "localhost", "::1")
        if parsed.scheme != "https" and not (allow_insecure_loopback and loopback and parsed.scheme == "http"):
            raise NotConfigured("endpoint must be https")
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)

    def _key(self) -> str:
        key = (self._env.get(API_KEY_ENV) or "").strip()
        if not key:
            raise NotConfigured("%s is not set" % API_KEY_ENV)
        return key

    def extract(self, raw_text: str) -> Dict[str, Any]:
        key = self._key()
        body = json.dumps({
            "model": self._env.get(MODEL_ENV) or DEFAULT_MODEL,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "messages": [{"role": "system", "content": _SYSTEM_PROMPT},
                         {"role": "user", "content": raw_text}],
        }).encode("utf-8")
        req = urllib.request.Request(self.endpoint, data=body, method="POST", headers={
            "Content-Type": "application/json", "Authorization": "Bearer " + key,
            "User-Agent": "downtime-guard/0.1"})
        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                if resp.status != 200:
                    raise ServCallFailed("HTTP %s" % resp.status)
                raw = resp.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise ServCallFailed("response too large")
            content = json.loads(raw.decode("utf-8"))["choices"][0]["message"]["content"]
            return validate_advisory(json.loads(content) if isinstance(content, str) else content)
        except ServCallFailed:
            raise
        except (urllib.error.URLError, OSError, ValueError, KeyError, IndexError, TypeError) as exc:
            raise ServCallFailed("%s: %s" % (type(exc).__name__, exc)) from None
        except Exception as exc:  # fail closed on anything unexpected (e.g. http.client errors)
            raise ServCallFailed("%s" % type(exc).__name__) from None

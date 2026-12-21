"""Public protocol boundaries shared by the two listeners. No provider imports."""

import json
from contextvars import ContextVar
from urllib.parse import parse_qsl

MINT_PATH = "/xiaozhi/demo/session"
WS_PATH = "/xiaozhi/v1/?demo=1"
IDENTITY = {"device-id", "client-id", "authorization", "proxy-authorization"}
private_logs = ContextVar("demo_private_logs", default=False)


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def parse_object(text):
    obj = json.loads(text, object_pairs_hook=_unique)
    if not isinstance(obj, dict):
        raise ValueError
    return obj


def headers_of(headers):
    # websockets.Headers.items() raises on duplicates. Inspect every wire value.
    return headers.raw_items() if hasattr(headers, "raw_items") else headers.items()


def demo_selector(path):
    query = (path or "").partition("?")[2]
    return bool(query) and any(k.lower() == "demo" for k, _ in parse_qsl(query, keep_blank_values=True))


def _reserved(value):
    value = value.strip().lower()
    if value.startswith("bearer "):
        value = value[7:].lstrip()
    # Signed robot credentials contain dots and can randomly begin with d1_.
    return value.startswith(("demo-", "demo:")) or (value.startswith("d1_") and "." not in value)


def _marked(pairs):
    return any(key.lower().replace("_", "-") in IDENTITY and _reserved(value)
               for key, value in pairs)


def reserved_query(path):
    return bool(path and "?" in path and _marked(parse_qsl(path.partition("?")[2])))


def reserved_identity(request):
    if _marked(headers_of(request.headers)):
        return True
    if hasattr(request, "query"):
        return _marked(request.query.items())
    return reserved_query(getattr(request, "path", ""))

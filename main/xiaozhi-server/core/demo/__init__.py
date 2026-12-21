"""Public protocol boundaries shared by the two listeners. No provider imports."""

import json
import re
from contextvars import ContextVar
from urllib.parse import parse_qsl

MINT_PATH = "/xiaozhi/demo/session"
WS_PATH = "/xiaozhi/v1/?demo=1"
IDENTITY = {"device-id", "client-id", "authorization", "proxy-authorization"}
TICKET = re.compile(r"d1_[A-Za-z0-9_-]{43}")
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


def _marked(pairs):
    for key, value in pairs:
        key = key.lower().replace("_", "-")
        if key in ("device-id", "client-id"):
            if value.strip().lower().startswith(("demo-", "demo:")):
                return True
        elif key in ("authorization", "proxy-authorization"):
            token = re.sub(r"^bearer\s+", "", value.strip(), flags=re.I)
            if TICKET.fullmatch(token):
                return True
    return False


def reserved_query(path):
    return bool(path and "?" in path and _marked(parse_qsl(path.partition("?")[2])))


def reserved_identity(request):
    if _marked(headers_of(request.headers)):
        return True
    if hasattr(request, "query"):
        return _marked(request.query.items())
    return reserved_query(getattr(request, "path", ""))

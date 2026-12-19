"""Build log-safe copies without changing data used for authentication or transport."""
import re


_SAFE_HEADERS = {"device-id", "client-id", "protocol-version", "user-agent"}
_SENSITIVE_KEY = re.compile(
    r"token|authorization|password|secret|cookie|signature|api[_-]?key|(?:^|[_-])key$",
    re.IGNORECASE,
)
_BEARER = re.compile(r"""\b(Bearer)\s+[^\s,;'"\])}]+""", re.IGNORECASE)


def safe_headers(headers) -> dict:
    """Return only diagnostic headers, with names normalized to lowercase."""
    return {
        name.lower(): redact(value)
        for name, value in headers.items()
        if name.lower() in _SAFE_HEADERS
    }


def redact(obj):
    """Mask sensitive fields and inline bearer credentials in JSON-like data."""
    if isinstance(obj, dict):
        return {
            key: "***" if _SENSITIVE_KEY.search(str(key)) else redact(value)
            for key, value in obj.items()
        }
    if isinstance(obj, list):
        return [redact(item) for item in obj]
    if isinstance(obj, str):
        return _BEARER.sub(r"\1 ***", obj)
    return obj

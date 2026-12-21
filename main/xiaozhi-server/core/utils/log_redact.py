"""Build log-safe copies without changing data used for authentication or transport."""
import re


_SAFE_HEADERS = {"device-id", "client-id", "protocol-version", "user-agent"}
_SENSITIVE_KEY = re.compile(
    r"token|authorization|password|secret|cookie|signature|device[_-]auth|challenge|api[_-]?key|(?:^|[_-])(?:key|sig)$",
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


# ai-robot: logs and conversation text may contain serialized headers or tool arguments.
SENSITIVE = re.compile(r"key|token|secret|passw(?:or)?d|auth|credential|private|cookie|signature|jelszó", re.I)
OPAQUE = re.compile(r"\beyJ[\w-]+\.[\w-]+\.[\w-]+|[A-Za-z0-9+/_-]{20,}={0,2}")
_INLINE = re.compile(
    r"""(?ix)(["']?(?:token|authorization|auth|secret|passw(?:or)?d|credential|cookie|signature|key|jelszó)[\w.-]{0,40}["']?\s*[:=]\s*)"""
    r"""(?:"[^"]*"|'[^']*'|(?:basic\s+|bearer\s+)?[^\s,;&}\]]+)"""
)
_URL_AUTH = re.compile(r"(://)[^/\s@]+@", re.I)


def safe_text(value):
    """Also handle opaque credentials and standalone assignments in free text."""
    text = _URL_AUTH.sub(r"\1***@", redact(str(value)))
    text = _INLINE.sub(r"\1***", text)
    return OPAQUE.sub("***", text)


def safe_payload(value):
    if isinstance(value, dict):
        return {safe_text(k): "***" if SENSITIVE.search(str(k)) else safe_payload(v)
                for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [safe_payload(v) for v in value]
    if value is None or isinstance(value, (bool, float, int)):
        return value
    return safe_text(value) if isinstance(value, str) else "***"

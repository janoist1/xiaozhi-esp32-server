"""Private, persistent per-device links. Scenes and session IDs stay in memory."""
import io
import json
import secrets
from pathlib import Path
from urllib.parse import urlsplit

from core.households import normalize
from core.utils.history_store import atomic_json
from . import hub


class Links:
    def __init__(self, path="data/admin/board.json"):
        self.path = Path(path)
        self._tokens = None

    @property
    def tokens(self):
        if self._tokens is None:
            try:
                self._tokens = json.loads(self.path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                self._tokens = {}
        return self._tokens

    def token(self, device, rotate=False):
        device = normalize(device)
        if rotate or device not in self.tokens:
            updated = {**self.tokens, device: secrets.token_urlsafe(24)}
            atomic_json(self.path, updated)
            self._tokens = updated
            if rotate:
                hub.board(device).revoke()
        return self.tokens[device]

    def resolve(self, token):
        found = None
        candidate = token.encode()
        for device, expected in self.tokens.items():
            if secrets.compare_digest(candidate, expected.encode()):
                found = device
        return found


links = Links()


def board_url(config, request, token):
    base = (config.get("board") or {}).get("public_base_url") or f"{request.scheme}://{request.host}"
    parts = urlsplit(base)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.query or parts.fragment:
        raise ValueError("Invalid board.public_base_url")
    return f"{base.rstrip('/')}/board/{token}"


def qr_svg(url):
    try:
        import segno
    except ImportError:
        return None
    output = io.BytesIO()
    segno.make_qr(url).save(output, kind="svg", scale=5, light="white", xmldecl=False)
    return output.getvalue().decode()

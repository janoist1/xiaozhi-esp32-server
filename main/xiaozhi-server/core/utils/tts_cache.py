"""ai-robot: disk cache for short fixed phrases ("Szia!", "Rendben.", error lines) keyed by a text hash.

Key = sha1(engine | voice | effective rate and pitch | pause | sample rate | text after normalization). Only short texts
(max_chars) are cached, and only after a complete synthesis, so a hit always plays the whole phrase.
Least recently used files beyond max_files are deleted. Files are raw 16-bit mono PCM at the key's rate.
"""
import hashlib
import os
import tempfile
import threading

_lock = threading.Lock()


class PhraseCache:
    def __init__(self, cfg=None):
        cfg = cfg or {}
        self.enabled = cfg.get("enabled", True) is not False
        self.dir = cfg.get("dir") or "data/tts_cache"
        self.max_chars = int(cfg.get("max_chars", 60))
        self.max_files = int(cfg.get("max_files", 400))

    @staticmethod
    def key(engine, voice, style, rate_hz, text):
        style = style or {}
        # "2": older files were stored without the engine's own rate and pitch.
        raw = "|".join(str(x) for x in ("2", engine, voice, int(style.get("rate") or 0), int(style.get("pitch") or 0),
                                         int(style.get("pause_ms") or 0), rate_hz, text.strip()))
        if style.get("foreign"):
            raw += "|" + "|".join((style["foreign"][0], *style["foreign"][1]))
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()

    def wants(self, text):
        return self.enabled and 0 < len(text.strip()) <= self.max_chars

    def _path(self, key):
        return os.path.join(self.dir, key[:2], key + ".pcm")

    def get(self, key):
        if not self.enabled:
            return None
        path = self._path(key)
        try:
            with open(path, "rb") as f:
                data = f.read()
            os.utime(path)  # LRU by mtime
            return data or None
        except OSError:
            return None

    def put(self, key, pcm):
        if not self.enabled or not pcm:
            return
        path = self._path(key)
        directory = os.path.dirname(path)
        tmp = None
        try:
            os.makedirs(directory, exist_ok=True)
            fd, tmp = tempfile.mkstemp(suffix=".tmp", dir=directory)
            with os.fdopen(fd, "wb") as f:
                f.write(pcm)
            os.replace(tmp, path)
            tmp = None
        except OSError:
            return
        finally:
            if tmp is not None:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
        self.prune()

    def prune(self):
        with _lock:
            files = []
            for root, _, names in os.walk(self.dir):
                files += [os.path.join(root, n) for n in names if n.endswith(".pcm")]
            if len(files) <= self.max_files:
                return
            by_mtime = []
            for path in files:
                try:
                    by_mtime.append((os.path.getmtime(path), path))
                except OSError:
                    pass
            by_mtime.sort()
            for _, path in by_mtime[:max(0, len(by_mtime) - self.max_files)]:
                try:
                    os.remove(path)
                except OSError:
                    pass

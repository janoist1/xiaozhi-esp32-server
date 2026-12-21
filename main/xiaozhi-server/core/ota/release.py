"""Parse the OTA v1 wire format and verify bundles with the configured trust keys."""

import base64
import hashlib
import io
import json
import os
import re
import stat
import tarfile
from dataclasses import dataclass
from pathlib import Path

from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, utils

from core.ota.esp_image import application_version

BOARD = "ai-chatbot-t25s"
MAX_IMAGE = 0x400000
MAX_BUNDLE = MAX_IMAGE + 32 * 1024
KEY_ID = re.compile(r"[a-z0-9-]{1,32}")
SHA256 = re.compile(r"[a-f0-9]{64}")
VERSION = re.compile(r"(0|[1-9][0-9]{0,4})\.(0|[1-9][0-9]{0,4})\.(0|[1-9][0-9]{0,4})")
SIGNATURE = re.compile(rb"[A-Za-z0-9_-]{86}")
MEMBERS = {"app.bin": MAX_IMAGE, "manifest.txt": 256, "signature.b64u": 87, "release.json": 2048}


def version_tuple(text):
    match = VERSION.fullmatch(text) if isinstance(text, str) else None
    if match:
        parts = tuple(map(int, match.groups()))
        if max(parts) <= 65535:
            return parts
    return None


@dataclass(frozen=True)
class Release:
    key_id: str
    board: str
    version: str
    size: int
    sha256: str
    signature: str
    manifest: str


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON field")
        result[key] = value
    return result


def read_verified_image(path: Path, size: int, sha256: str) -> bytes:
    if not 0 < size <= MAX_IMAGE:
        raise ValueError("Invalid stored image size")
    # Open relative to a real images directory, without following a symlink.
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        # Nonblocking open also keeps a substituted FIFO from stalling a worker.
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, "rb") as file:
            info = os.fstat(file.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size != size:
                raise ValueError("Invalid stored image")
            contents = file.read(size + 1)
    finally:
        os.close(directory)
    if len(contents) != size or hashlib.sha256(contents).hexdigest() != sha256:
        raise ValueError("Stored image does not match manifest")
    return contents


def verify_bundle(blob: bytes, public_keys_dir: Path):
    if len(blob) > MAX_BUNDLE:
        raise ValueError("Bundle too large")
    members = {}
    # Only uncompressed tar archives with ordinary, top-level bundle files are accepted.
    try:
        with tarfile.open(fileobj=io.BytesIO(blob), mode="r:") as archive:
            for member in archive:
                if (member.type not in (tarfile.REGTYPE, tarfile.AREGTYPE)
                        or member.name not in MEMBERS or member.name in members
                        or not 0 < member.size <= MEMBERS[member.name]):
                    raise ValueError("Invalid bundle member")
                contents = archive.extractfile(member).read()
                if len(contents) != member.size:
                    raise ValueError("Truncated bundle")
                members[member.name] = contents
    except (tarfile.TarError, OSError, EOFError, RecursionError) as exc:
        raise ValueError("Invalid tar archive") from exc
    if not {"app.bin", "manifest.txt", "signature.b64u"} <= members.keys():
        raise ValueError("Missing bundle files")

    manifest = members["manifest.txt"]
    domain, key_id, board, version, size_text, sha256 = manifest.decode("ascii").split("\n")
    if (domain != "mikrobi-ota-v1" or not KEY_ID.fullmatch(key_id) or board != BOARD
            or version_tuple(version) is None or not re.fullmatch(r"[1-9][0-9]{0,6}", size_text)
            or not SHA256.fullmatch(sha256)):
        raise ValueError("Invalid manifest")
    size = int(size_text)
    image = members["app.bin"]
    if size != len(image) or hashlib.sha256(image).hexdigest() != sha256:
        raise ValueError("Image does not match manifest")
    signature = members["signature.b64u"].removesuffix(b"\n")
    if not SIGNATURE.fullmatch(signature):
        raise ValueError("Invalid signature encoding")
    raw = base64.urlsafe_b64decode(signature + b"==")
    if base64.urlsafe_b64encode(raw).rstrip(b"=") != signature:
        raise ValueError("Noncanonical signature encoding")
    try:
        with (public_keys_dir / f"{key_id}.pem").open("rb") as public_file:
            public = serialization.load_pem_public_key(public_file.read(8192))
        if not isinstance(public, ec.EllipticCurvePublicKey) or not isinstance(public.curve, ec.SECP256R1):
            raise ValueError("Expected a P-256 public key")
        der = utils.encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
        public.verify(der, manifest, ec.ECDSA(hashes.SHA256()))
    except (OSError, InvalidSignature, UnsupportedAlgorithm) as exc:
        raise ValueError("Signing key unavailable or signature invalid") from exc
    if application_version(image) != version:
        raise ValueError("Application descriptor version does not match the manifest")
    metadata = dict(key_id=key_id, board=board, version=version, size=size, sha256=sha256,
                    signature=signature.decode("ascii"))
    if "release.json" in members:
        convenience = json.loads(members["release.json"], object_pairs_hook=unique_object)
        if not isinstance(convenience, dict) or type(convenience.get("size")) is not int or convenience != metadata:
            raise ValueError("release.json does not match manifest")
    return Release(**metadata, manifest=manifest.decode("ascii")), image

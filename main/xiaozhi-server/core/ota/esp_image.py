"""Structural validation for unsigned ESP-IDF ESP32-S3 application binaries."""

import hashlib
import struct
from functools import reduce
from operator import xor

IMAGE_HEADER_SIZE = 24
SEGMENT_HEADER = struct.Struct("<II")
APP_DESC_SIZE = 256
ESP32_S3_CHIP_ID = 9


# ota_board_id.cc emits this prefix from the board-target Kconfig.
BOARD_ID_PREFIX = b"MIKROBI-BOARD-ID/1="
DROM_START, DROM_END = 0x3C000000, 0x3E000000


def application_version(image: bytes, board: str) -> str:
    if (len(image) < IMAGE_HEADER_SIZE or image[0] != 0xE9 or not 1 <= image[1] <= 16
            or int.from_bytes(image[12:14], "little") != ESP32_S3_CHIP_ID or image[23] != 1):
        raise ValueError("Expected an ESP32-S3 image with an appended digest.")

    pos = IMAGE_HEADER_SIZE
    checksum = 0xEF
    board_found = False
    expected_marker = BOARD_ID_PREFIX + board.encode("ascii") + b"\0"
    view = memoryview(image)
    for index in range(image[1]):
        if pos + SEGMENT_HEADER.size > len(image):
            raise ValueError("Truncated ESP image segment header.")
        address, size = SEGMENT_HEADER.unpack_from(image, pos)
        pos += SEGMENT_HEADER.size
        end = pos + size
        if size % 4 or end > len(image) or address + size > 1 << 32:
            raise ValueError("Invalid ESP image segment layout.")
        if index == 0:
            if size < APP_DESC_SIZE or image[pos:pos + 4] != b"\x32\x54\xcd\xab":
                raise ValueError("Missing ESP application descriptor.")
            project = image[pos + 48:pos + 80].partition(b"\0")
            if project[:2] != (b"xiaozhi", b"\0"):
                raise ValueError("Expected the xiaozhi application project.")
            version, separator, _ = image[pos + 16:pos + 48].partition(b"\0")
            if not separator:
                raise ValueError("Unterminated ESP application version.")
        if DROM_START <= address < address + size <= DROM_END:
            marker = image.find(BOARD_ID_PREFIX, pos, end)
            if marker >= 0:
                if board_found or image.find(BOARD_ID_PREFIX, marker + len(BOARD_ID_PREFIX), end) >= 0:
                    raise ValueError("Duplicate ESP board ID marker.")
                if not image.startswith(expected_marker, marker, end):
                    raise ValueError("ESP board ID marker does not match the manifest board.")
                board_found = True
        checksum = reduce(xor, view[pos:end], checksum)
        pos = end

    checksum_at = pos | 15
    digest_at = checksum_at + 1
    if len(image) != digest_at + 32 or any(view[pos:checksum_at]) or image[checksum_at] != checksum:
        raise ValueError("Invalid ESP image checksum or trailer.")
    if hashlib.sha256(view[:digest_at]).digest() != image[digest_at:]:
        raise ValueError("Invalid ESP image digest.")
    if not board_found:
        raise ValueError("Missing ESP board ID marker in mapped DROM.")
    return version.decode("ascii")

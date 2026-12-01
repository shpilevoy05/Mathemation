"""Read the pixel size of a WebP file from its header, without Pillow.

The conspect pages are WebP slices of the methodist's PDFs. The lesson page
needs their width and height for ``<img width height>``, so the browser keeps
the space before the image loads and the page does not jump.
"""

from __future__ import annotations

from pathlib import Path


class WebPHeaderError(ValueError):
    """The bytes are not a WebP file this parser understands."""


def webp_size(data: bytes) -> tuple[int, int]:
    """Return ``(width, height)`` from the first bytes of a WebP file.

    Supports the three bitstream layouts: lossy ``VP8 ``, lossless ``VP8L``
    and extended ``VP8X``. Thirty bytes are enough for all of them.
    """
    if len(data) < 30 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        raise WebPHeaderError("not a RIFF/WEBP file")
    chunk = data[12:16]
    if chunk == b"VP8 ":
        # Key frame: 3-byte frame tag, start code 9d 01 2a, then 14-bit sizes.
        if data[23:26] != b"\x9d\x01\x2a":
            raise WebPHeaderError("VP8 start code is missing")
        width = int.from_bytes(data[26:28], "little") & 0x3FFF
        height = int.from_bytes(data[28:30], "little") & 0x3FFF
    elif chunk == b"VP8L":
        if data[20] != 0x2F:
            raise WebPHeaderError("VP8L signature is missing")
        bits = int.from_bytes(data[21:25], "little")
        width = (bits & 0x3FFF) + 1
        height = ((bits >> 14) & 0x3FFF) + 1
    elif chunk == b"VP8X":
        width = int.from_bytes(data[24:27], "little") + 1
        height = int.from_bytes(data[27:30], "little") + 1
    else:
        raise WebPHeaderError(f"unknown WebP chunk {chunk!r}")
    if not width or not height:
        raise WebPHeaderError("zero image size")
    return width, height


def webp_file_size(path: Path) -> tuple[int, int]:
    with Path(path).open("rb") as source:
        return webp_size(source.read(30))

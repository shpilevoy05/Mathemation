from pathlib import Path

from django.test import SimpleTestCase

from .webp import WebPHeaderError, webp_file_size, webp_size


def riff(chunk: bytes, payload: bytes) -> bytes:
    body = b"WEBP" + chunk + len(payload).to_bytes(4, "little") + payload
    return b"RIFF" + len(body).to_bytes(4, "little") + body


class WebPSizeTests(SimpleTestCase):
    def test_lossy_vp8(self):
        # 3-byte frame tag, start code, then 14-bit width/height with scale bits.
        payload = b"\x00\x00\x00\x9d\x01\x2a" + (0xC000 | 1535).to_bytes(2, "little") + (864).to_bytes(2, "little")
        self.assertEqual(webp_size(riff(b"VP8 ", payload)), (1535, 864))

    def test_lossless_vp8l(self):
        bits = (952 - 1) | ((1347 - 1) << 14)
        payload = b"\x2f" + bits.to_bytes(4, "little") + b"\x00" * 5
        self.assertEqual(webp_size(riff(b"VP8L", payload)), (952, 1347))

    def test_extended_vp8x(self):
        payload = b"\x00" * 4 + (1599).to_bytes(3, "little") + (899).to_bytes(3, "little")
        self.assertEqual(webp_size(riff(b"VP8X", payload)), (1600, 900))

    def test_rejects_other_files(self):
        for data in (b"\x89PNG\r\n\x1a\n" + b"\x00" * 30, riff(b"ABCD", b"\x00" * 10), b"RIFF"):
            with self.subTest(data=data[:8]), self.assertRaises(WebPHeaderError):
                webp_size(data)

    def test_real_conspect_slices(self):
        pages = Path(__file__).parent / "part1_lessons" / "conspect_pages"
        self.assertEqual(webp_file_size(pages / "26" / "p009.webp"), (1535, 864))
        self.assertEqual(webp_file_size(pages / "18" / "p001.webp"), (952, 1347))

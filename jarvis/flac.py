"""A tiny streaming FLAC encoder (16-bit mono, uncompressed "verbatim" frames).

Room units built for Home Assistant only accept the one format their announcement pipeline is set
to, and that's FLAC: a WAV, even a correct one, is refused ("Could not determine audio file type").
This writes valid FLAC without any library. Frames aren't compressed, so it's the size of a WAV,
which doesn't matter on a home network. It streams: the header goes out at once, then a frame for
every BLOCK samples as the voice makes them, and the rest when the answer ends.
"""

from __future__ import annotations

import numpy as np

BLOCK = 4096   # samples per frame


def _crc8(data: bytes) -> int:
    crc = 0
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = ((crc << 1) ^ 0x07) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
    return crc


_CRC16 = []
for _i in range(256):
    _c = _i << 8
    for _ in range(8):
        _c = ((_c << 1) ^ 0x8005) & 0xFFFF if _c & 0x8000 else (_c << 1) & 0xFFFF
    _CRC16.append(_c)


def _crc16(data: bytes) -> int:
    crc = 0
    for byte in data:
        crc = ((crc << 8) & 0xFFFF) ^ _CRC16[(crc >> 8) ^ byte]
    return crc


def _utf8_number(n: int) -> bytes:
    """FLAC's frame number, coded like UTF-8 (extended to 36 bits)."""
    if n < 0x80:
        return bytes([n])
    for length, first in ((2, 0xC0), (3, 0xE0), (4, 0xF0), (5, 0xF8), (6, 0xFC), (7, 0xFE)):
        if n < 1 << (5 * length + 1 if length < 7 else 36):
            out = []
            for _ in range(length - 1):
                out.append(0x80 | (n & 0x3F))
                n >>= 6
            out.append(first | n)
            return bytes(reversed(out))
    raise ValueError("frame number too large")


class FlacStream:
    def __init__(self, rate: int):
        self.rate = int(rate)
        self.frame = 0
        self.pending = np.zeros(0, dtype=np.int16)

    def header(self) -> bytes:
        info = bytearray()
        info += BLOCK.to_bytes(2, "big") * 2              # min and max block size
        info += b"\x00\x00\x00" * 2                         # frame sizes: unknown
        # 20 bits sample rate, 3 bits channels-1 (0), 5 bits bits-per-sample-1 (15), 36 bits samples (0: unknown)
        packed = (self.rate << 44) | (0 << 41) | (15 << 36) | 0
        info += packed.to_bytes(8, "big")
        info += bytes(16)                                   # MD5: not computed
        return b"fLaC" + bytes([0x80]) + len(info).to_bytes(3, "big") + bytes(info)

    def _frame(self, samples: np.ndarray) -> bytes:
        head = bytearray([0xFF, 0xF8])                      # sync, fixed block size
        head.append(0x70)                                   # block size: 16 bits at the end; rate: from STREAMINFO
        head.append(0x08)                                   # mono, 16 bits per sample
        head += _utf8_number(self.frame)
        head += (len(samples) - 1).to_bytes(2, "big")
        head.append(_crc8(bytes(head)))
        body = bytes([0x02]) + samples.astype(">i2").tobytes()   # verbatim subframe
        frame = bytes(head) + body
        self.frame += 1
        return frame + _crc16(frame).to_bytes(2, "big")

    def add(self, pcm: np.ndarray) -> bytes:
        """Frames for every full block now available (the rest waits for more, or finish())."""
        self.pending = np.concatenate([self.pending, np.asarray(pcm, dtype=np.int16)])
        out = bytearray()
        while len(self.pending) >= BLOCK:
            out += self._frame(self.pending[:BLOCK])
            self.pending = self.pending[BLOCK:]
        return bytes(out)

    def finish(self) -> bytes:
        if not len(self.pending):
            return b""
        out = self._frame(self.pending)
        self.pending = np.zeros(0, dtype=np.int16)
        return out

"""Unpack a 7z archive that holds one file packed with LZMA: what X-Plane's scenery tiles are.

Only that much of the format is read, with Python's own `lzma`, so the app needs no 7z library. Anything else
(several files, another method, encryption) raises `Unreadable`, and the caller goes without.

The layout (7zFormat.txt of the 7-Zip sources): a 32-byte signature header that says where the header is; the
header, which may itself be packed; in it the place and size of the packed stream, the coder and its
properties, and the size once unpacked.
"""

from __future__ import annotations

import lzma
import struct
import zlib
from pathlib import Path

MAGIC = b"7z\xbc\xaf\x27\x1c"
LZMA1 = b"\x03\x01\x01"
END, HEADER, MAIN_STREAMS, PACK_INFO, UNPACK_INFO, SIZE, CRC, FOLDER, UNPACK_SIZE, ENCODED = 0, 1, 4, 6, 7, 9, 10, 11, 12, 23
MOST = 400 * 1024 * 1024  # no tile unpacks to more: a file that says so is not one


class Unreadable(ValueError):
    """Not a 7z archive this reader can unpack."""


class _Reader:
    def __init__(self, data: bytes) -> None:
        self.data, self.at = data, 0

    def byte(self) -> int:
        if self.at >= len(self.data):
            raise Unreadable("the header ends early")
        self.at += 1
        return self.data[self.at - 1]

    def take(self, count: int) -> bytes:
        if count < 0 or self.at + count > len(self.data):
            raise Unreadable("the header ends early")
        self.at += count
        return self.data[self.at - count : self.at]

    def number(self) -> int:
        """7z's own way of writing a number: the leading one-bits of the first byte say how many bytes follow."""
        first, mask, value = self.byte(), 0x80, 0
        for index in range(8):
            if not first & mask:
                return value | ((first & (mask - 1)) << (8 * index))
            value |= self.byte() << (8 * index)
            mask >>= 1
        return value


def _stream(reader: _Reader) -> tuple[int, int, bytes, int, int | None]:
    """(where the packed stream starts, its size, the coder's properties, the size unpacked, its CRC) of a
    streams-info block with one stream."""
    start = size = unpacked = None
    properties, crc = b"", None
    if reader.byte() != PACK_INFO:
        raise Unreadable("no pack info")
    start = reader.number()
    if reader.number() != 1:
        raise Unreadable("more than one packed stream")
    while True:
        tag = reader.byte()
        if tag == END:
            break
        if tag == SIZE:
            size = reader.number()
        elif tag == CRC:
            if reader.byte():
                reader.take(4)
        else:
            raise Unreadable(f"unexpected {tag} in the pack info")
    if reader.byte() != UNPACK_INFO or reader.byte() != FOLDER:
        raise Unreadable("no folder")
    if reader.number() != 1 or reader.byte() != 0:
        raise Unreadable("more than one folder")
    if reader.number() != 1:
        raise Unreadable("more than one coder")
    flags = reader.byte()
    method = reader.take(flags & 0x0F)
    if flags & 0x10 or method != LZMA1:
        raise Unreadable("not packed with LZMA")
    if flags & 0x20:
        properties = reader.take(reader.number())
    if reader.byte() != UNPACK_SIZE:
        raise Unreadable("no size")
    unpacked = reader.number()
    tag = reader.byte()
    if tag == CRC:
        if reader.byte():
            crc = struct.unpack("<I", reader.take(4))[0]
        tag = reader.byte()
    if tag != END or size is None or len(properties) != 5:
        raise Unreadable("the folder is not as expected")
    return start, size, properties, unpacked, crc


def _unpacked(data: bytes, stream: tuple[int, int, bytes, int, int | None]) -> bytes:
    start, size, properties, unpacked, crc = stream
    if unpacked > MOST or 32 + start + size > len(data):
        raise Unreadable("the sizes are not those of the file")
    first = properties[0]
    if first >= 9 * 5 * 5:
        raise Unreadable("the coder's properties are not LZMA's")
    settings = {
        "id": lzma.FILTER_LZMA1,
        "lc": first % 9,
        "lp": (first // 9) % 5,
        "pb": first // 45,
        "dict_size": max(struct.unpack("<I", properties[1:])[0], 4096),
    }
    try:
        out = lzma.LZMADecompressor(lzma.FORMAT_RAW, filters=[settings]).decompress(
            data[32 + start : 32 + start + size], unpacked
        )
    except lzma.LZMAError as error:
        raise Unreadable(str(error)) from error
    if len(out) != unpacked or (crc is not None and zlib.crc32(out) != crc):
        raise Unreadable("the unpacked data is not what the header says")
    return out


def unpack(path: Path | str) -> bytes:
    """The one file inside the archive at `path`."""
    data = Path(path).read_bytes()
    if len(data) < 32 or data[:6] != MAGIC:
        raise Unreadable("not a 7z file")
    offset, size = struct.unpack("<QQ", data[12:28])
    if 32 + offset + size > len(data):
        raise Unreadable("the header is not inside the file")
    reader = _Reader(data[32 + offset : 32 + offset + size])
    tag = reader.byte()
    if tag == ENCODED:  # the header is packed too: unpack it, and read that
        reader = _Reader(_unpacked(data, _stream(reader)))
        tag = reader.byte()
    if tag != HEADER or reader.byte() != MAIN_STREAMS:
        raise Unreadable("no streams")
    return _unpacked(data, _stream(reader))

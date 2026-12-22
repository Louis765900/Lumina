"""
Writes small HFS+ volumes (Apple TN1150), for the tests of the parser.

4 KiB blocks and nodes. Layout, in blocks: 0 boot and header, 1 bitmap,
2-3 journal, 4-7 extents overflow tree, then the catalog, then the contents.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

BLOCK = 4096
LEAF, INDEX, HEADER = -1, 0, 1
ROOT = 2
HFS_2020 = 3_660_681_600  # 2020-01-01 12:00 UTC, counted from 1904


def fork(size: int, extents: list[tuple[int, int]]) -> bytes:
    """A fork record; only the first eight extents fit in it."""
    pairs = (extents + [(0, 0)] * 8)[:8]
    blocks = sum(count for _start, count in extents)
    return struct.pack(">QII", size, 0, blocks) + b"".join(struct.pack(">II", *p) for p in pairs)


def key(parent: int, name: str) -> bytes:
    raw = name.encode("utf-16-be")
    return struct.pack(">HIH", 6 + len(raw), parent, len(raw) // 2) + raw


def folder(parent: int, name: str, ident: int) -> bytes:
    return key(parent, name) + struct.pack(">HHII", 1, 0, 1, ident).ljust(88, b"\0")


def file(
    parent: int,
    name: str,
    ident: int,
    size: int,
    extents: list[tuple[int, int]],
    *,
    mode: int = 0o100644,
    link: int = 0,
    flags: int = 0,
) -> bytes:
    body = struct.pack(">HHIIIIIII", 2, 0, 0, ident, HFS_2020, HFS_2020, 0, 0, 0)
    body += struct.pack(">IIBBHI", 501, 20, 0, flags, mode, link)
    body += (b"hlnkhfs+" if link else b"\0" * 8).ljust(40, b"\0")
    return key(parent, name) + body + fork(size, extents) + fork(0, [])


def node(records: list[bytes], kind: int = LEAF, following: int = 0, height: int = 1) -> bytes:
    out = bytearray(BLOCK)
    struct.pack_into(">IIbBH", out, 0, following, 0, kind, height, len(records))
    at = 14
    for index, record in enumerate(records):
        struct.pack_into(">H", out, BLOCK - 2 * (index + 1), at)
        out[at : at + len(record)] = record
        at += len(record)
    struct.pack_into(">H", out, BLOCK - 2 * (len(records) + 1), at)
    return bytes(out)


def tree(leaves: list[bytes], extra: list[bytes] | None = None) -> bytes:
    """Header node, the leaves (chained by the caller), then nodes out of use."""
    nodes = leaves + (extra or [])
    head = struct.pack(
        ">HIIIIHHII", 1, 1, 0, 1 if leaves else 0, len(leaves), BLOCK, 516, 1 + len(nodes), 0
    )
    return node([head.ljust(106, b"\0"), b"\0" * 128, b"\0" * 256], HEADER, 0, 0) + b"".join(nodes)


@dataclass
class Volume:
    """Contents by first block; ``freed`` blocks are written but marked free."""

    leaves: list[bytes]
    old_nodes: list[bytes] = field(default_factory=list)
    overflow: list[bytes] = field(default_factory=list)
    journal: bytes = b""
    contents: dict[int, bytes] = field(default_factory=dict)
    freed: list[tuple[int, int]] = field(default_factory=list)
    split_catalog: bool = False
    blocks: int = 400

    def build(self) -> bytes:
        image = bytearray(self.blocks * BLOCK)

        def put(block: int, data: bytes) -> None:
            image[block * BLOCK : block * BLOCK + len(data)] = data

        catalog = tree(self.leaves, self.old_nodes)
        count = len(catalog) // BLOCK
        extents = [(8, count)]
        if self.split_catalog:
            extents = [(8, 1), (60, count - 1)]
        at = 0
        for start, length in extents:
            put(start, catalog[at : at + length * BLOCK])
            at += length * BLOCK
        overflow = tree([node(self.overflow)] if self.overflow else [])
        put(4, overflow)
        put(2, struct.pack(">I32sQQ", 1, b"", 3 * BLOCK, BLOCK))
        put(3, self.journal)
        bitmap = bytearray(b"\xff" * (self.blocks // 8))
        for start, length in self.freed:
            for block in range(start, start + length):
                bitmap[block // 8] &= ~(0x80 >> (block % 8)) & 0xFF
        put(1, bytes(bitmap))
        for block, data in self.contents.items():
            put(block, data)
        header = bytearray(512)
        struct.pack_into(">2sHI4sI", header, 0, b"H+", 4, 0x2000, b"HFSJ", 2)
        struct.pack_into(">II", header, 40, BLOCK, self.blocks)
        header[112:192] = fork(len(bitmap), [(1, 1)])
        header[192:272] = fork(len(overflow), [(4, 4)])
        header[272:352] = fork(len(catalog), extents)
        image[1024:1536] = header
        return bytes(image)

"""
Writes small APFS containers for the tests, after Apple's specification.

``ApfsImage.commit()`` writes a whole checkpoint the way macOS does: every
changed node goes to new blocks and the old ones stay where they were, so
deleting a file from the model and committing again leaves the same traces a
real Mac leaves.
"""

from __future__ import annotations

import struct
import unicodedata
from dataclasses import dataclass, field
from itertools import accumulate

BS = 4096
DESC_BASE, DESC_BLOCKS = 1, 8
ROOT, PRIVATE = 2, 3
MTIME = 1_100_000_000 * 10**9  # 2004-11-09

PHYSICAL = 0x40000000
UNENCRYPTED = 1


def fletcher(body: bytes) -> int:
    words = struct.unpack(f"<{len(body) // 4}I", body)
    mod = 0xFFFFFFFF
    a, b = sum(words) % mod, sum(accumulate(words)) % mod
    low = mod - (a + b) % mod
    return (mod - (a + low) % mod) << 32 | low


def _crc32c(data: bytes) -> int:
    crc = 0xFFFFFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = crc >> 1 ^ (0x82F63B78 if crc & 1 else 0)
    return crc


@dataclass
class File:
    parent: int
    name: str
    size: int = 0
    # (logical offset, length, first block); block 0 is a hole
    extents: list[tuple[int, int, int]] = field(default_factory=list)
    stream: int = 0
    flags: int = 0
    unpacked: int = 0
    xattrs: dict[str, bytes | tuple[int, int]] = field(default_factory=dict)
    folder: bool = False
    named: bool = True  # the inode holds its own name


@dataclass
class Volume:
    name: str
    role: int = 0
    encrypted: bool = False
    hashed: bool = True
    nodes: dict[int, File] = field(default_factory=dict)
    snapshots: list[tuple[int, int, str]] = field(default_factory=list)
    omap: dict[tuple[int, int], int] = field(default_factory=dict)
    apsb: int = 0
    first_oid: int = 0


class ApfsImage:
    def __init__(self, blocks: int = 4096) -> None:
        self.data = bytearray(blocks * BS)
        self.blocks = blocks
        self.next_block = DESC_BASE + DESC_BLOCKS + 8
        self.next_ino = 16
        self.xid = 1
        self.volumes: list[Volume] = []
        self.leaf_blocks: list[int] = []  # file tree leaves of the last commit

    # ── Model ────────────────────────────────────────────────────────────────

    def volume(self, name: str, **kw) -> Volume:
        volume = Volume(name, first_oid=1000 + 100_000 * len(self.volumes), **kw)
        volume.nodes[ROOT] = File(1, "root", folder=True)
        volume.nodes[PRIVATE] = File(1, "private-dir", folder=True)
        self.volumes.append(volume)
        return volume

    def folder(self, volume: Volume, name: str, parent: int = ROOT) -> int:
        return self._add(volume, File(parent, name, folder=True))

    def file(
        self, volume: Volume, name: str, data: bytes = b"", parent: int = ROOT, pieces: int = 1, **kw
    ) -> int:
        """A file whose contents are written in *pieces* separate places."""
        extents = []
        if data:
            step = -(-len(data) // BS // pieces) * BS or BS
            for at in range(0, len(data), step):
                extents.append((at, step, self.store(data[at : at + step])))
                self.next_block += 1
        return self._add(volume, File(parent, name, len(data), extents, **kw))

    def store(self, data: bytes) -> int:
        block = self.alloc(max(1, -(-len(data) // BS)))
        self.data[block * BS : block * BS + len(data)] = data
        return block

    def alloc(self, count: int = 1) -> int:
        block, self.next_block = self.next_block, self.next_block + count
        assert self.next_block <= self.blocks, "image too small"
        return block

    def _add(self, volume: Volume, node: File) -> int:
        ino, self.next_ino = self.next_ino, self.next_ino + 1
        node.stream = node.stream or ino
        volume.nodes[ino] = node
        return ino

    # ── Objects on disk ──────────────────────────────────────────────────────

    def _put(self, block: int, body: bytes, oid: int, kind: int, subtype: int = 0) -> None:
        raw = struct.pack("<QQII", oid, self.xid, kind, subtype) + body
        raw = raw.ljust(BS - 8, b"\0")
        assert len(raw) == BS - 8
        self.data[block * BS : (block + 1) * BS] = struct.pack("<Q", fletcher(raw)) + raw

    def _node(self, records, level: int, root: bool, fixed: bool, info: bytes) -> bytes:
        entry = 4 if fixed else 8
        toc_size = -(-(len(records) * entry) // 64) * 64
        keys, values, toc = b"", b"", b""
        for key, value in records:
            values = value + values
            toc += (
                struct.pack("<HH", len(keys), len(values))
                if fixed
                else struct.pack("<HHHH", len(keys), len(key), len(values), len(value))
            )
            keys += key
        flags = root | (not level) << 1 | fixed << 2
        tail = values + (info if root else b"")
        free = BS - 56 - toc_size - len(keys) - len(tail)
        assert free >= 0
        head = struct.pack("<HHI", flags, level, len(records))
        head += struct.pack("<HHHHHHHH", 0, toc_size, len(keys), free, 0xFFFF, 0, 0xFFFF, 0)
        return head + toc.ljust(toc_size, b"\0") + keys + bytes(free) + tail

    def _tree(self, records, subtype: int, fixed: bool, place) -> int:
        """Write a B-tree; ``place()`` gives ``(oid, block)`` of each node."""
        entry = 4 if fixed else 8
        tree_flags = 0x10 if place == self._physical else 0
        info = struct.pack(
            "<IIIIIIQQ", tree_flags, BS, *((16, 16) if fixed else (0, 0)), 0, 0, len(records), 1
        )
        kind = PHYSICAL if place == self._physical else 0
        level = 0
        while True:
            groups, used = [[]], 0
            for record in records:
                size = entry + len(record[0]) + len(record[1])
                if used + size > BS - 56 - 40 - 64:
                    groups.append([])
                    used = 0
                groups[-1].append(record)
                used += size
            root = len(groups) == 1
            above = []
            for group in groups:
                oid, block = place(root)
                if subtype == 0xE and level == 0:
                    self.leaf_blocks.append(block)
                body = self._node(group, level, root, fixed, info)
                self._put(block, body, oid, kind | (2 if root else 3), subtype)
                above.append((group[0][0] if group else b"", struct.pack("<Q", oid)))
            if root:
                return oid
            records, level = above, level + 1

    def _physical(self, _root: bool) -> tuple[int, int]:
        block = self.alloc()
        return block, block

    def _omap(self, entries: dict[tuple[int, int], int]) -> int:
        records = [
            (struct.pack("<QQ", *key), struct.pack("<IIQ", 0, BS, paddr))
            for key, paddr in sorted(entries.items())
        ]
        tree = self._tree(records, 0xB, True, self._physical)
        block = self.alloc()
        body = struct.pack("<IIIIQQQQQ", 1, 0, PHYSICAL | 2, PHYSICAL | 2, tree, 0, 0, 0, 0)
        self._put(block, body, block, PHYSICAL | 0xB)
        return block

    # ── File tree records ────────────────────────────────────────────────────

    def _records(self, volume: Volume):
        out = []

        def add(ident: int, kind: int, rest: bytes, value: bytes) -> None:
            out.append(((ident, kind, rest), struct.pack("<Q", kind << 60 | ident) + rest, value))

        streams = set()
        for ino, node in volume.nodes.items():
            fields = []
            if node.named:
                fields.append((4, node.name.encode() + b"\0"))
            if node.size:
                fields.append((8, struct.pack("<QQQQQ", node.size, node.size, 0, 0, 0)))
            data = b"".join(value.ljust(-(-len(value) // 8) * 8, b"\0") for _, value in fields)
            value = struct.pack("<QQQQQQQi", node.parent, node.stream, *[MTIME] * 4, 0, 1)
            value += struct.pack("<IIIII", 0, 0, node.flags, 501, 20)
            value += struct.pack("<HHQ", 0o40755 if node.folder else 0o100644, 0, node.unpacked)
            value += struct.pack("<HH", len(fields), len(data))
            value += b"".join(struct.pack("<BBH", kind, 0, len(v)) for kind, v in fields) + data
            add(ino, 3, b"", value)
            name = node.name.encode() + b"\0"
            if volume.hashed:
                folded = unicodedata.normalize("NFD", node.name).lower()
                word = (_crc32c(folded.encode("utf-32-le")) & 0x3FFFFF) << 10 | len(name)
                rest = struct.pack("<I", word) + name
            else:
                rest = struct.pack("<H", len(name)) + name
            add(node.parent, 9, rest, struct.pack("<QQH", ino, MTIME, 4 if node.folder else 8))
            for attr, content in sorted(node.xattrs.items()):
                raw = attr.encode() + b"\0"
                if isinstance(content, tuple):
                    stream, size = content
                    value = struct.pack("<HHQQQQQQ", 1, 48, stream, size, size, 0, 0, 0)
                else:
                    value = struct.pack("<HH", 2, len(content)) + content
                add(ino, 4, struct.pack("<H", len(raw)) + raw, value)
            if node.stream not in streams:
                streams.add(node.stream)
                for logical, length, block in node.extents:
                    value = struct.pack("<QQQ", length, block, 0)
                    add(node.stream, 8, struct.pack("<Q", logical), value)

        def order(item):
            (ident, kind, rest), _key, _value = item
            return ident, kind, int.from_bytes(rest[:8], "little") if kind == 8 else 0, rest

        def drec_order(item):
            ident, kind, number, rest = order(item)
            if kind == 9 and volume.hashed:
                number = struct.unpack_from("<I", rest)[0]
            elif kind == 9:
                rest = rest[2:]
            return ident, kind, number, rest

        return [(key, value) for _, key, value in sorted(out, key=drec_order)]

    # ── Checkpoints ──────────────────────────────────────────────────────────

    def commit(self, snapshot: str = "") -> int:
        """Write a checkpoint. *snapshot* also keeps the first volume as it is."""
        self.xid += 1
        self.leaf_blocks = []
        entries: dict[tuple[int, int], int] = {}
        for i, volume in enumerate(self.volumes):
            kept = {xid for xid, _block, _name in volume.snapshots}
            volume.omap = {k: v for k, v in volume.omap.items() if k[1] in kept}
            serial = [volume.first_oid]

            def place(root: bool, volume=volume, serial=serial) -> tuple[int, int]:
                serial[0] += 1
                oid = volume.first_oid if root else serial[0]  # the root keeps its id
                block = volume.omap[(oid, self.xid)] = self.alloc()
                return oid, block

            root = self._tree(self._records(volume), 0xE, False, place)
            omap = self._omap(volume.omap)
            volume.apsb = self.alloc()
            if snapshot and i == 0:
                volume.snapshots.append((self.xid, volume.apsb, snapshot))
            self._put(volume.apsb, self._superblock(volume, i, omap, root), 500 + i, 0xD)
            entries[(500 + i, self.xid)] = volume.apsb
        self._container(self._omap(entries))
        return self.xid

    def _superblock(self, volume: Volume, index: int, omap: int, root: int) -> bytes:
        records = []
        for xid, block, name in volume.snapshots:
            raw = name.encode() + b"\0"
            value = struct.pack("<QQQQQIIH", 0, block, MTIME, MTIME, 0, 0, 0, len(raw)) + raw
            records.append((struct.pack("<Q", 1 << 60 | xid), value))
        tree = self._tree(records, 0x10, False, self._physical) if records else 0
        body = bytearray(0x3F0 - 0x20)

        def put(at: int, form: str, *values) -> None:
            struct.pack_into(form, body, at - 0x20, *values)

        put(0x20, "<4sIQQQ", b"APSB", index, 0, 0, 1 if volume.hashed else 0)
        put(0x74, "<III", 2, PHYSICAL | 2, PHYSICAL | 2)
        put(0x80, "<QQQQ", omap, root, 0, tree)
        put(0xB0, "<QQQ", self.next_ino, len(volume.nodes), 0)
        put(0xD8, "<Q", len(records))
        put(0xF0, "<16sQQ", bytes([index + 1] * 16), MTIME, 0 if volume.encrypted else UNENCRYPTED)
        put(0x2C0, "<256s", volume.name.encode())
        put(0x3C4, "<H", volume.role)
        return bytes(body)

    def _container(self, omap: int) -> None:
        body = bytearray(0x4D8 - 0x20)

        def put(at: int, form: str, *values) -> None:
            struct.pack_into(form, body, at - 0x20, *values)

        slot = (self.xid * 2 + 1) % DESC_BLOCKS
        put(0x20, "<4sIQQQQ", b"NXSB", BS, self.blocks, 0, 0, 2)
        put(0x48, "<16sQQ", bytes(range(16)), 10_000, self.xid + 1)
        put(0x68, "<IIQQ", DESC_BLOCKS, 8, DESC_BASE, DESC_BASE + DESC_BLOCKS)
        put(0x80, "<IIIIII", (slot + 1) % DESC_BLOCKS, 0, slot - 1, 2, 0, 0)
        put(0x98, "<QQQII", 0, omap, 0, 0, 100)
        for i in range(len(self.volumes)):
            put(0xB8 + 8 * i, "<Q", 500 + i)
        self._put(DESC_BASE + slot - 1, struct.pack("<II", 1, 0), 0, PHYSICAL | 0xC)
        for block in (DESC_BASE + slot, 0):
            self._put(block, bytes(body), 1, 0x80000001)
        self.superblock = DESC_BASE + slot
        self.container_omap = omap

    # ── Damage ───────────────────────────────────────────────────────────────

    def wreck(self, block: int, count: int = 1) -> None:
        self.data[block * BS : (block + count) * BS] = b"\xa5" * (count * BS)

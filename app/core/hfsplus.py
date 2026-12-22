"""
Lumina - HFS+ (Mac OS Extended), the filesystem of Macs before 2017.

``HfsPlusVolume.walk()`` lists the files with their name, folders, date, exact
size and position on the disk:

1. **Live files.** The leaves of the catalog, in order. A file in more than
   eight pieces has the rest of its extents in the extents overflow tree.
2. **Deleted files.** Removing a file takes its record out of the catalog, but
   the journal keeps copies of the catalog nodes it changed, and nodes no
   longer in use keep their old records. Whether the blocks of such a file are
   still free, and still start like its type, is then checked.

Not read: files stored compressed (parts of macOS and applications) and
resource forks.

Reference: Apple Technical Note TN1150.
"""

from __future__ import annotations

import logging
import re
import struct
import unicodedata
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

_log = logging.getLogger("lumina.recovery")

_U16 = struct.Struct(">H")
_U32 = struct.Struct(">I")
_U64 = struct.Struct(">Q")
_NODE = struct.Struct(">IIbBHH")  # next, previous, kind, height, records, reserved
_EXTENTS = struct.Struct(">16I")

_HEADER = 1024  # position of the volume header
_SIGNATURES = (b"H+", b"HX")
_FORK = 80  # size of a fork: length, clump, blocks, eight extents
_LEAF = -1
_FOLDER, _FILE = 1, 2
_FOLDER_SIZE, _FILE_SIZE = 88, 248
_ROOT = 2
_CATALOG_ID = 4
_CHUNK = 1 << 20
_JOURNAL_MAX = 512 << 20
_EPOCH = datetime(1904, 1, 1, tzinfo=UTC)

_PRIVATE_DIR = "\0\0\0\0HFS+ Private Data"
_OWN_FILES = (".journal", ".journal_info_block")
# Start of a folder or file record, anywhere in old metadata.
_OLD_RECORD = re.compile(rb"\x00(?:\x02[\x00-\xff]{2}\x00{4}|\x01\x00[\x00-\xff]\x00)")

Extents = list[tuple[int, int]]  # (first block, number of blocks)


@dataclass(slots=True)
class _File:
    parent: int
    name: str
    size: int
    blocks: int
    extents: Extents
    modified: int
    regular: bool
    link: int  # number of the shared file this hard link stands for


class HfsPlusVolume:
    """One HFS+ volume, read through *read(offset, size)*."""

    def __init__(
        self,
        read: Callable[[int, int], bytes],
        magic: Callable[[str, bytes], bool | None],
    ) -> None:
        self._read = read
        self._magic = magic  # does this start fit this type?
        self._header = b""
        self.block_size = 0
        self.total_blocks = 0
        self.compressed = 0  # files left out because macOS stores them compressed
        self._folders: dict[int, tuple[int, str]] = {}
        self._files: dict[int, _File] = {}
        self._overflow: dict[int, list[tuple[int, Extents]]] = {}
        self._bitmap: list[tuple[int, int]] = []
        self._bitmap_part: tuple[int, bytes] = (-1, b"")

    def open(self) -> bool:
        header = self._read(_HEADER, 512)
        if len(header) < 512 or header[:2] not in _SIGNATURES:
            return False
        self.block_size = _U32.unpack_from(header, 40)[0]
        self.total_blocks = _U32.unpack_from(header, 44)[0]
        self._header = header
        size = self.block_size
        return size >= 512 and size & (size - 1) == 0 and self.total_blocks > 0

    def walk(
        self,
        stop: Callable[[], bool],
        progress: Callable[[int], None],
        emit: Callable[[dict], None],
        *,
        old_records: bool = True,
    ) -> None:
        self._bitmap = self._byte_runs(_fork(self._header, 112)[2])
        # The overflow tree first: the catalog itself may continue in it.
        extents_tree = _Tree(self._read, self._byte_runs(_fork(self._header, 192)[2]))
        for node in extents_tree.leaves(stop):
            self._add_overflow(node)
        _size, blocks, extents = _fork(self._header, 272)
        extents, _whole = self._all_extents(_CATALOG_ID, blocks, extents)
        catalog = _Tree(self._read, self._byte_runs(extents))
        for node in catalog.leaves(stop):
            for start in catalog.records(node):
                self._add_record(node, start, self._folders, self._files)
        progress(30)
        self._emit_live(stop, emit)
        progress(60)
        if old_records and not stop():
            self._emit_deleted(catalog, stop, emit)

    # ── Live files ────────────────────────────────────────────────────────────

    def _emit_live(self, stop: Callable[[], bool], emit: Callable[[dict], None]) -> None:
        private = next(
            (ident for ident, (_up, name) in self._folders.items() if name == _PRIVATE_DIR), 0
        )
        links: dict[int, _File] = {}
        for file in self._files.values():
            if file.link:
                links.setdefault(file.link, file)
        for ident, file in self._files.items():
            if stop():
                return
            parent, name = file.parent, file.name
            if file.link or (parent == _ROOT and name in _OWN_FILES):
                continue
            if private and parent == private:
                shared = links.get(int(name[5:])) if re.fullmatch(r"iNode\d+", name) else None
                if shared is None:
                    continue
                parent, name = shared.parent, shared.name
            info, whole = self._build(ident, file, parent, name)
            if info:
                info["integrity"] = 95 if whole else 40
                emit(info)

    def _build(self, ident: int, file: _File, parent: int, name: str) -> tuple[dict | None, bool]:
        if not file.regular or not file.size:
            return None, False
        extents, whole = self._all_extents(ident, file.blocks, file.extents)
        runs: list[tuple[int, int]] = []
        left = file.size
        for start, length in self._byte_runs(extents):
            runs.append((start, min(length, left)))
            left -= runs[-1][1]
            if not left:
                break
        if not runs:
            return None, False
        dot = name.rfind(".")
        info = {
            "name": _clean(name),
            "type": name[dot + 1 :].upper() if 0 < dot < len(name) - 1 else "UNKNOWN",
            "offset": runs[0][0],
            "size_kb": max(1, -(-file.size // 1024)),
            "size_bytes": file.size,
            "device": "",
            "integrity": 0,
            "mft_path": f"{self._folder(parent)}/{_clean(name)}",
            "source": "hfs+",
            "fs": "HFS+",
            "data_runs": runs,
        }
        if file.modified:
            moment = (_EPOCH + timedelta(seconds=file.modified)).astimezone()
            info["modified"] = moment.replace(tzinfo=None).isoformat()
        return info, whole and not left

    def _folder(self, ident: int) -> str:
        parts: list[str] = []
        while ident != _ROOT and ident in self._folders and len(parts) < 100:
            ident, name = self._folders[ident]
            parts.append(_clean(name))
        return "".join(f"/{part}" for part in reversed(parts))

    # ── Deleted files ─────────────────────────────────────────────────────────

    def _emit_deleted(
        self, catalog: _Tree, stop: Callable[[], bool], emit: Callable[[dict], None]
    ) -> None:
        folders: dict[int, tuple[int, str]] = {}
        files: dict[int, _File] = {}
        for data in self._old_metadata(catalog, stop):
            for match in _OLD_RECORD.finditer(data):
                start = _key_before(data, match.start())
                if start is not None:
                    self._add_record(data, start, folders, files)
        for ident, folder in folders.items():
            self._folders.setdefault(ident, folder)
        for ident, file in sorted(files.items()):
            if stop():
                return
            if ident in self._files or file.link:
                continue
            info, whole = self._build(ident, file, file.parent, file.name)
            integrity = self._judge(info, whole) if info else 0
            if info and integrity:
                info["integrity"] = integrity
                info["deleted"] = True
                emit(info)

    def _old_metadata(self, catalog: _Tree, stop: Callable[[], bool]) -> Iterator[bytes]:
        yield from catalog.leftovers(stop)
        attributes, block = (
            _U32.unpack_from(self._header, 4)[0],
            _U32.unpack_from(self._header, 12)[0],
        )
        if not attributes & 0x2000 or not block:
            return
        info = self._read(block * self.block_size, 52)
        if len(info) < 52 or not _U32.unpack_from(info)[0] & 1:  # journal on another disk
            return
        start, size = struct.unpack_from(">QQ", info, 36)
        end = min(start + min(size, _JOURNAL_MAX), self.total_blocks * self.block_size)
        while start < end and not stop():
            # A record never exceeds 1 KB: overlap the parts by that much.
            yield self._read(start, min(_CHUNK + 1024, end - start))
            start += _CHUNK

    def _judge(self, info: dict, whole: bool) -> int:
        """Chances of a deleted file, 0 when its contents are gone."""
        runs = info["data_runs"]
        if any(start + length > self.total_blocks * self.block_size for start, length in runs):
            return 0
        fits = self._magic(info["type"], self._read(runs[0][0], 64))
        if fits is False:
            return 0
        used = [self._in_use(at) for start, length in runs for at in self._samples(start, length)]
        if used[0]:
            return 25 if fits else 0
        if any(used) or not whole:
            return 40
        return 85 if fits else 70

    def _samples(self, start: int, length: int) -> Iterator[int]:
        first, last = start // self.block_size, (start + length - 1) // self.block_size
        yield from range(first, last + 1, max(1, (last - first) // 4096))
        yield last

    def _in_use(self, block: int) -> bool:
        part, at = divmod(block // 8, 1 << 16)
        if self._bitmap_part[0] != part:
            self._bitmap_part = (part, _read_runs(self._read, self._bitmap, part << 16, 1 << 16))
        data = self._bitmap_part[1]
        return at >= len(data) or bool(data[at] & (0x80 >> (block % 8)))

    # ── Records ───────────────────────────────────────────────────────────────

    def _add_record(
        self,
        node: bytes,
        start: int,
        folders: dict[int, tuple[int, str]],
        files: dict[int, _File],
    ) -> None:
        """Read the catalog record whose key is at *start*."""
        key_size = _U16.unpack_from(node, start)[0]
        if key_size < 6 or start + key_size + 4 > len(node):
            return
        parent, letters = struct.unpack_from(">IH", node, start + 2)
        name_end = start + 8 + 2 * letters
        data = start + 2 + key_size
        if name_end > data:
            return
        kind = _U16.unpack_from(node, data)[0]
        if kind == _FOLDER and data + _FOLDER_SIZE <= len(node):
            ident = _U32.unpack_from(node, data + 8)[0]
            folders[ident] = (parent, node[start + 8 : name_end].decode("utf-16-be", "replace"))
        elif kind == _FILE and data + _FILE_SIZE <= len(node):
            ident = _U32.unpack_from(node, data + 8)[0]
            size, blocks, extents = _fork(node, data + 88)
            mode = _U16.unpack_from(node, data + 42)[0] & 0xF000
            is_link = node[data + 48 : data + 56] == b"hlnkhfs+"
            file = _File(
                parent=parent,
                name=node[start + 8 : name_end].decode("utf-16-be", "replace"),
                size=size,
                blocks=blocks,
                extents=extents,
                modified=_U32.unpack_from(node, data + 16)[0],
                regular=mode in (0, 0x8000),
                link=_U32.unpack_from(node, data + 44)[0] if is_link else 0,
            )
            if not size and node[data + 41] & 0x20:
                self.compressed += files is self._files
            known = files.get(ident)
            # Old copies: macOS empties a file before removing it.
            if known is None or (file.size > 0, file.modified) >= (known.size > 0, known.modified):
                files[ident] = file

    def _add_overflow(self, node: bytes) -> None:
        for start in _Tree.records(node):
            if start + 76 <= len(node) and node[start + 2] == 0:  # data fork
                ident, first = struct.unpack_from(">II", node, start + 4)
                extents = _extents(node, start + 12)
                self._overflow.setdefault(ident, []).append((first, extents))

    def _all_extents(self, ident: int, blocks: int, extents: Extents) -> tuple[Extents, bool]:
        """Every extent of a file, and whether they cover all its blocks."""
        extents = list(extents)
        have = sum(count for _start, count in extents)
        for first, more in sorted(self._overflow.get(ident, [])):
            if have < blocks and first == have:
                extents += more
                have += sum(count for _start, count in more)
        return extents, have >= blocks

    def _byte_runs(self, extents: Extents) -> list[tuple[int, int]]:
        runs: list[tuple[int, int]] = []
        for start, count in extents:
            offset, length = start * self.block_size, count * self.block_size
            if runs and sum(runs[-1]) == offset:
                runs[-1] = (runs[-1][0], runs[-1][1] + length)
            else:
                runs.append((offset, length))
        return runs


class _Tree:
    """A B-tree file, given the byte runs that hold it."""

    def __init__(self, read: Callable[[int, int], bytes], runs: list[tuple[int, int]]) -> None:
        self._disk = read
        self._runs = runs
        self._part: tuple[int, bytes] = (-1, b"")
        self._seen: set[int] = set()
        self._first = self._count = 0
        self.node_size = 4096
        head = _read_runs(read, runs, 0, 512)
        if len(head) == 512 and head[8] == 1:  # header node
            self._first = _U32.unpack_from(head, 24)[0]
            self.node_size = _U16.unpack_from(head, 32)[0]
            self._count = _U32.unpack_from(head, 36)[0]
        if self.node_size < 512 or self.node_size & (self.node_size - 1):
            self._first = self._count = 0
        else:
            self._count = min(self._count, sum(n for _s, n in runs) // self.node_size)

    def _node(self, number: int) -> bytes:
        part, at = divmod(number * self.node_size, _CHUNK)
        if self._part[0] != part:
            self._part = (part, _read_runs(self._disk, self._runs, part * _CHUNK, _CHUNK))
        return self._part[1][at : at + self.node_size]

    def leaves(self, stop: Callable[[], bool]) -> Iterator[bytes]:
        number = self._first
        while 0 < number < self._count and number not in self._seen and not stop():
            node = self._node(number)
            if len(node) < self.node_size or _NODE.unpack_from(node)[2] != _LEAF:
                _log.warning("[HFS+] damaged tree at node %d: reading every node.", number)
                yield from self._other_leaves(stop)
                return
            self._seen.add(number)
            yield node
            number = _U32.unpack_from(node)[0]

    def _other_leaves(self, stop: Callable[[], bool]) -> Iterator[bytes]:
        for number in range(1, self._count):
            if stop():
                return
            node = self._node(number)
            if (
                number not in self._seen
                and len(node) == self.node_size
                and _NODE.unpack_from(node)[2:4] == (_LEAF, 1)
            ):
                self._seen.add(number)
                yield node

    def leftovers(self, stop: Callable[[], bool]) -> Iterator[bytes]:
        """What old records may be in: unused nodes, free space of the others."""
        for number in range(1, self._count):
            if stop():
                return
            node = self._node(number)
            if len(node) < self.node_size:
                return
            if number not in self._seen:
                if _NODE.unpack_from(node)[2] == _LEAF:
                    yield node
                continue
            records = _NODE.unpack_from(node)[4]
            table = self.node_size - 2 * (records + 1)
            if table > 14:
                yield node[_U16.unpack_from(node, table)[0] : table]

    @staticmethod
    def records(node: bytes) -> Iterator[int]:
        """Where each record of *node* starts."""
        for index in range(_NODE.unpack_from(node)[4]):
            at = len(node) - 2 * (index + 1)
            if at < 14:
                return
            start = _U16.unpack_from(node, at)[0]
            if 14 <= start < len(node) - 8:
                yield start


def _key_before(data: bytes, end: int) -> int | None:
    """Start of the catalog key that ends at *end* (its name length is unknown)."""
    for letters in range(1, 256):
        start = end - 2 * letters - 8
        if start < 0:
            return None
        if data[start + 6 : start + 8] == _U16.pack(letters) and data[
            start : start + 2
        ] == _U16.pack(6 + 2 * letters):
            return start
    return None


def _fork(data: bytes, at: int) -> tuple[int, int, Extents]:
    """(size in bytes, size in blocks, first eight extents)"""
    size, _clump, blocks = struct.unpack_from(">QII", data, at)
    return size, blocks, _extents(data, at + 16)


def _extents(data: bytes, at: int) -> Extents:
    values = _EXTENTS.unpack_from(data, at)
    return [(s, n) for s, n in zip(values[::2], values[1::2], strict=True) if n]


def _read_runs(
    read: Callable[[int, int], bytes], runs: list[tuple[int, int]], offset: int, size: int
) -> bytes:
    """Bytes *offset* to *offset + size* of a file stored in *runs*."""
    parts: list[bytes] = []
    for start, length in runs:
        if size <= 0:
            break
        if offset >= length:
            offset -= length
            continue
        want = min(size, length - offset)
        part = read(start + offset, want)
        parts.append(part)
        if len(part) < want:
            break
        size -= want
        offset = 0
    return b"".join(parts)


def _clean(name: str) -> str:
    """A name as macOS shows it: composed accents, and "/" stored as ":"."""
    name = unicodedata.normalize("NFC", name)
    name = "".join("_" if ch in "/:" or ch < " " else ch for ch in name)
    return "_" if name in ("", ".", "..") else name

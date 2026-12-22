"""
Lumina - APFS, the filesystem of Macs since 2017.

``ApfsContainer.walk()`` lists the files of every volume with their name,
folders, date, exact size and position on the disk:

1. **Live files.** The newest intact checkpoint gives the volumes; the object
   map of each one leads to its file tree (inodes, attributes, extents).
2. **Snapshots** (Time Machine keeps some on the Mac itself): files that are no
   longer in the volume but that a snapshot still holds.
3. **Deleted files.** APFS never writes over a tree node: it writes a new one
   elsewhere. The old nodes stay on the disk until their block is used again,
   and still describe the files deleted since. They are found through the old
   object maps and by searching the areas where the metadata lives. Whether
   the contents are still there is then checked for each file.

Encrypted volumes (FileVault, Macs with a T2 or Apple chip) cannot be read
without the password: they are reported in ``notes``, never guessed at.

Reference: Apple File System Reference, 2020-06-22.
"""

from __future__ import annotations

import logging
import struct
import unicodedata
from bisect import bisect_left
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from itertools import accumulate

from app.core.apple_compression import TYPES as PACKED_TYPES
from app.core.dedup import _DedupIndex

_log = logging.getLogger("lumina.recovery")

_U16 = struct.Struct("<H")
_U32 = struct.Struct("<I")
_U64 = struct.Struct("<Q")
_KVLOC = struct.Struct("<HHHH")
_KVOFF = struct.Struct("<HH")
_EXTENT_VAL = struct.Struct("<QQ")
_OMAP_VAL = struct.Struct("<IIQ")

# Object types and subtypes (low 16 bits)
_T_ROOT, _T_NODE, _T_OMAP, _T_FSTREE = 0x02, 0x03, 0x0B, 0x0E
_BT_ROOT, _BT_LEAF, _BT_FIXED = 0x1, 0x2, 0x4
_BTREE_INFO = 40
_NODE_DATA = 56  # end of the node header

# Records of the file tree
_R_SNAP, _R_INODE, _R_XATTR, _R_EXTENT, _R_DREC = 1, 3, 4, 8, 9
_ID_MASK = (1 << 60) - 1
_ROOT_DIR, _PRIVATE_DIR = 2, 3

_NX_FUSION = 0x100
_FS_UNENCRYPTED = 0x1
_FS_HASHED_NAMES = 0x1 | 0x8  # case- or normalization-insensitive volume
_FS_SEALED = 0x20
_OMAP_DELETED, _OMAP_ENCRYPTED = 0x1, 0x4
_SF_DATALESS = 0x40000000
_XF_NAME, _XF_DSTREAM = 4, 8

_ROLE_SYSTEM, _ROLE_DATA, _ROLE_BACKUP = 0x1, 0x40, 0x180
# Recovery, VM, Preboot, Baseband, Update, xART, Hardware: parts of macOS.
_ROLES_MACOS = frozenset({0x4, 0x8, 0x10, 0x80, 0xC0, 0x100, 0x140})

_MIB = 1 << 20
_READ_GAP = 16  # blocks read for nothing rather than seeking over them
_READ_MAX = 256  # blocks per read
_SCAN_WINDOW = 4 * _MIB
_SCAN_MAX = 4 << 30  # bytes searched for old metadata
_SCAN_START = 1 << 30  # of which at least this much from the container's start
_OLD_NODES_MAX = 200_000
_MAX_OMAP_LEVELS = 12

HOLE = -1  # start of a data run that is not on the disk: it reads as zeros

Read = Callable[[int, int], bytes]
CheckHead = Callable[[str, bytes], "bool | None"]


def checksum_ok(block: bytes) -> bool:
    """Fletcher-64 checksum that starts every APFS metadata block."""
    words = struct.unpack(f"<{(len(block) - 8) // 4}I", block[8:])
    mod = 0xFFFFFFFF
    first = sum(words) % mod
    second = sum(accumulate(words)) % mod
    low = mod - (first + second) % mod
    high = mod - (first + low) % mod
    return bool(_U64.unpack_from(block)[0] == high << 32 | low) and any(words)


def _cstring(raw: bytes) -> str:
    text = raw.split(b"\0", 1)[0].decode("utf-8", errors="replace")
    return unicodedata.normalize("NFC", text)


def _file_type(name: str) -> str:
    dot = name.rfind(".")
    return name[dot + 1 :].upper() if 0 < dot < len(name) - 1 else "UNKNOWN"


def _iso(nanoseconds: int) -> str | None:
    if nanoseconds <= 0:
        return None
    try:
        return datetime.fromtimestamp(nanoseconds // 10**9).isoformat()
    except (OverflowError, OSError, ValueError):
        return None


# ── B-tree nodes ──────────────────────────────────────────────────────────────


class Node:
    """A B-tree node. Keys and values are bounds-checked slices of its block."""

    __slots__ = ("block", "count", "flags", "level", "oid", "paddr", "xid")

    def __init__(self, block: bytes, paddr: int) -> None:
        self.block = block
        self.paddr = paddr
        self.oid, self.xid = struct.unpack_from("<QQ", block, 8)
        self.flags, self.level, self.count = struct.unpack_from("<HHI", block, 32)

    @property
    def leaf(self) -> bool:
        return bool(self.flags & _BT_LEAF)

    def records(self, key_size: int = 16, val_size: int = 16) -> Iterator[tuple[bytes, int, int]]:
        """``(key, value offset in the block, value length)`` of each record."""
        block = self.block
        toc_off, toc_len = _U16.unpack_from(block, 40)[0], _U16.unpack_from(block, 42)[0]
        toc = _NODE_DATA + toc_off
        keys = toc + toc_len
        end = len(block) - (_BTREE_INFO if self.flags & _BT_ROOT else 0)
        fixed = bool(self.flags & _BT_FIXED)
        entry = _KVOFF if fixed else _KVLOC
        if keys > end or toc + self.count * entry.size > keys:
            return
        for i in range(self.count):
            if fixed:
                k, v = _KVOFF.unpack_from(block, toc + 4 * i)
                klen, vlen = key_size, val_size if self.leaf else 8
            else:
                k, klen, v, vlen = _KVLOC.unpack_from(block, toc + 8 * i)
            if v == 0xFFFF:  # key without a value (ghost)
                continue
            if keys + k + klen > end or v > end - keys or vlen > v:
                continue
            yield block[keys + k : keys + k + klen], end - v, vlen


# ── Volumes ───────────────────────────────────────────────────────────────────


@dataclass(slots=True)
class _File:
    parent: int
    name: str
    stream: int
    size: int
    modified: int
    flags: int
    unpacked: int
    regular: bool


@dataclass(slots=True)
class _Attr:
    """Where an attribute's bytes are: in a tree node, or in a data stream."""

    size: int
    position: int = 0  # byte offset on the disk, when it is in the node
    stream: int = 0
    kind: int = 0  # decmpfs type
    unpacked: int = 0


@dataclass
class _Records:
    """
    What the leaves of a file tree say. ``versioned`` stores take leaves of
    several ages and keep the newest useful state of each record.
    """

    versioned: bool = False
    files: dict[int, _File] = field(default_factory=dict)
    dirs: dict[int, tuple[int, str]] = field(default_factory=dict)
    names: dict[int, tuple[int, str]] = field(default_factory=dict)
    extents: dict[int, list[tuple[int, int, int, int]]] = field(default_factory=dict)
    packed: dict[int, _Attr] = field(default_factory=dict)
    forks: dict[int, _Attr] = field(default_factory=dict)
    _ages: dict[tuple[int, int, int], int] = field(default_factory=dict)

    def _older(self, kind: int, ident: int, extra: int, xid: int) -> bool:
        """True when a newer version of this record is already stored."""
        if not self.versioned:
            return False
        key = (kind, ident, extra)
        if self._ages.get(key, -1) >= xid:
            return True
        self._ages[key] = xid
        return False

    def add_leaf(self, node: Node, base: int, hashed: bool) -> None:
        block, xid = node.block, node.xid
        for key, at, size in node.records():
            if len(key) < 8:
                continue
            word = _U64.unpack_from(key)[0]
            kind, ident = word >> 60, word & _ID_MASK
            if kind == _R_EXTENT:
                if len(key) < 16 or size < 16:
                    continue
                logical = _U64.unpack_from(key, 8)[0]
                if self._older(kind, ident, logical, xid):
                    continue
                length, phys = _EXTENT_VAL.unpack_from(block, at)
                spans = self.extents.setdefault(ident, [])
                if self.versioned:
                    spans[:] = [s for s in spans if s[0] != logical]
                spans.append((logical, length & (1 << 56) - 1, phys, xid))
            elif kind == _R_INODE:
                self._inode(ident, block[at : at + size], xid)
            elif kind == _R_DREC:
                self._drec(ident, key, block, at, size, xid, hashed)
            elif kind == _R_XATTR:
                self._xattr(ident, key, block, at, size, base, xid)

    def _inode(self, ident: int, val: bytes, xid: int) -> None:
        if len(val) < 0x5C:
            return
        parent, stream = struct.unpack_from("<QQ", val)
        mode = _U16.unpack_from(val, 0x50)[0]
        name, size = "", 0
        if len(val) > 0x60:
            count = _U16.unpack_from(val, 0x5C)[0]
            data = 0x60 + 4 * count
            for i in range(count):
                if 0x64 + 4 * i > len(val):
                    break
                kind, _flags, length = struct.unpack_from("<BBH", val, 0x60 + 4 * i)
                if kind == _XF_NAME:
                    name = _cstring(val[data : data + length])
                elif kind == _XF_DSTREAM and data + 8 <= len(val):
                    size = _U64.unpack_from(val, data)[0]
                data += (length + 7) & ~7
        if mode & 0xF000 == 0x4000:
            if not self._older(_R_INODE, ident, 0, xid):
                self.dirs[ident] = (parent, name)
            return
        flags = _U32.unpack_from(val, 0x44)[0]
        # A file on its way out is emptied, or moved to a private folder under
        # another name: an earlier state says more about it.
        useful = parent != _PRIVATE_DIR and (size or flags & 0x20)
        if self._older(_R_INODE, ident, 0, xid if useful else 0):
            return
        self.files[ident] = _File(
            parent,
            name,
            stream,
            size,
            _U64.unpack_from(val, 0x18)[0],
            flags,
            _U64.unpack_from(val, 0x54)[0],
            mode & 0xF000 == 0x8000,
        )

    def _drec(
        self, parent: int, key: bytes, block: bytes, at: int, size: int, xid: int, hashed: bool
    ) -> None:
        """Only useful for inodes that do not hold their own name."""
        head = 12 if hashed else 10
        if size < 8 or len(key) <= head:
            return
        child = _U64.unpack_from(block, at)[0]
        known = self.files.get(child)
        if known and known.name:
            return
        if not self._older(_R_DREC, child, 0, xid):
            self.names[child] = (parent, _cstring(key[head:]))

    def _xattr(
        self, ident: int, key: bytes, block: bytes, at: int, size: int, base: int, xid: int
    ) -> None:
        name = key[10:].rstrip(b"\0")
        packed = name == b"com.apple.decmpfs"
        if size < 4 or not (packed or name == b"com.apple.ResourceFork"):
            return
        flags, length = _KVOFF.unpack_from(block, at)
        if self._older(_R_XATTR, ident, packed, xid):
            return
        if flags & 1:  # in a data stream: its id, then its size
            if size < 20:
                return
            stream, length = _EXTENT_VAL.unpack_from(block, at + 4)
            attr = _Attr(size=length, stream=stream)
        else:
            attr = _Attr(size=min(length, size - 4), position=base + at + 4)
            if packed:
                if attr.size < 16 or block[at + 4 : at + 8] != b"fpmc":
                    return
                attr.kind, attr.unpacked = struct.unpack_from("<IQ", block, at + 8)
        (self.packed if packed else self.forks)[ident] = attr


@dataclass
class Volume:
    """One volume superblock (APSB) and its object map."""

    index: int
    name: str
    role: int
    encrypted: bool
    hashed: bool
    sealed: bool
    omap_paddr: int
    root_oid: int
    snaps_paddr: int
    snapshots: int
    objects: dict[int, list[tuple[int, int, int]]] = field(default_factory=dict)

    @classmethod
    def parse(cls, block: bytes, index: int) -> Volume:
        incompatible = _U64.unpack_from(block, 0x38)[0]
        return cls(
            index=index,
            name=_cstring(block[0x2C0:0x3C0]) or f"Volume {index + 1}",
            role=_U16.unpack_from(block, 0x3C4)[0],
            encrypted=not _U64.unpack_from(block, 0x108)[0] & _FS_UNENCRYPTED,
            hashed=bool(incompatible & _FS_HASHED_NAMES),
            sealed=bool(incompatible & _FS_SEALED),
            omap_paddr=_U64.unpack_from(block, 0x80)[0],
            root_oid=_U64.unpack_from(block, 0x88)[0],
            snaps_paddr=_U64.unpack_from(block, 0x98)[0],
            snapshots=_U64.unpack_from(block, 0xD8)[0],
        )

    def locate(self, oid: int, xid: int) -> int:
        """Block of object *oid* as it was at transaction *xid* (0: none)."""
        best_xid, best = -1, 0
        for entry_xid, paddr, flags in self.objects.get(oid, ()):
            if best_xid < entry_xid <= xid:
                best_xid, best = entry_xid, 0 if flags & _OMAP_DELETED else paddr
        return best


class ApfsContainer:
    """The APFS container that starts at offset 0 of ``read(offset, length)``."""

    def __init__(self, read: Read, check_head: CheckHead | None = None) -> None:
        self._read = read
        self._check_head: CheckHead = check_head or (lambda _type, _head: None)
        self.block_size = 0
        self.block_count = 0
        self.xid = 0
        self.volumes: list[Volume] = []
        self.notes: list[str] = []
        self.damaged = 0  # metadata blocks that could not be used
        self._fusion = False
        self._checkpoints: list[bytes] = []  # superblocks, newest first

    # ── Opening ───────────────────────────────────────────────────────────────

    def open(self) -> bool:
        """Read the superblocks. False when this is not an APFS container."""
        head = self._read(0, 4096)
        if not self._is_superblock(head):
            # The first block may be damaged: the checkpoint area right after
            # it holds copies. Not on a whole disk, whose first partition also
            # shows up there.
            if head[510:512] == b"\x55\xaa":
                return False
            head = self._spare_superblock()
            if not head:
                return False
        self.block_size, self.block_count = struct.unpack_from("<IQ", head, 0x24)
        self._fusion = bool(_U64.unpack_from(head, 0x40)[0] & _NX_FUSION)
        size = self.block_size
        found: dict[int, bytes] = {}
        count, base = _U32.unpack_from(head, 0x68)[0], _U64.unpack_from(head, 0x70)[0]
        if not count >> 31:  # else the area is in pieces: only the first copy is used
            for _paddr, block in self._blocks(range(base, base + min(count, 65536))):
                if block[32:36] == b"NXSB" and self._is_superblock(block) and checksum_ok(block):
                    found[_U64.unpack_from(block, 16)[0]] = block
        if len(head) < size:
            head = self._read(0, size)
        if len(head) == size and checksum_ok(head):
            found.setdefault(_U64.unpack_from(head, 16)[0], head)
        self._checkpoints = [found[xid] for xid in sorted(found, reverse=True)] or [head]
        return True

    @staticmethod
    def _is_superblock(block: bytes) -> bool:
        if len(block) < 0x4D8 or block[32:36] != b"NXSB":
            return False
        size, count = struct.unpack_from("<IQ", block, 0x24)
        return bool(4096 <= size <= 65536 and size & (size - 1) == 0 and count > 0)

    def _spare_superblock(self) -> bytes:
        area = self._read(0, 64 * 4096)
        for at in range(4096, len(area), 4096):
            block = area[at : at + 4096]
            if not self._is_superblock(block):
                continue
            size, base = _U32.unpack_from(block, 0x24)[0], _U64.unpack_from(block, 0x70)[0]
            count, index, used = (_U32.unpack_from(block, o)[0] for o in (0x68, 0x88, 0x8C))
            place = base + (index + used - 1) % count if 0 < count < 1 << 31 else -1
            if place * size == at and checksum_ok(area[at : at + size]):
                return block
        return b""

    # ── Blocks ────────────────────────────────────────────────────────────────

    def _blocks(self, paddrs: Iterable[int], blocks: int = 1) -> Iterator[tuple[int, bytes]]:
        """Read blocks in disk order, neighbours together. Bad ones are left out."""
        size = self.block_size
        wanted = sorted({p for p in paddrs if 0 < p < self.block_count})
        i = 0
        while i < len(wanted):
            j = i + 1
            while (
                j < len(wanted)
                and wanted[j] - wanted[j - 1] <= _READ_GAP
                and wanted[j] - wanted[i] < _READ_MAX
            ):
                j += 1
            group = wanted[i:j]
            i = j
            first = group[0]
            try:
                data = self._read(first * size, (group[-1] - first + blocks) * size)
            except OSError:
                data = b""
            for paddr in group:
                at = (paddr - first) * size
                block = data[at : at + blocks * size]
                if len(block) < blocks * size and len(group) > 1:
                    try:
                        block = self._read(paddr * size, blocks * size)
                    except OSError:
                        block = b""
                if len(block) == blocks * size:
                    yield paddr, block
                else:
                    self.damaged += 1

    def _object(self, paddr: int) -> bytes:
        for _paddr, block in self._blocks([paddr]):
            if checksum_ok(block):
                return block
        return b""

    def _leaves(
        self,
        root: int,
        subtype: int,
        resolve: Callable[[int], int],
        visited: set[int],
        stop: Callable[[], bool],
    ) -> Iterator[Node]:
        """
        Leaves of a B-tree, one level at a time and each level in disk order.
        Blocks of *visited* are skipped: trees of different dates share most
        of their nodes.
        """
        level, width = {root}, 1
        for _depth in range(_MAX_OMAP_LEVELS):
            level -= visited
            visited |= level
            below: set[int] = set()
            good = 0
            for paddr, block in self._blocks(level, width):
                if stop():
                    return
                if _U16.unpack_from(block, 28)[0] != subtype or not checksum_ok(block):
                    big = self._wide_root(paddr, block, subtype) if paddr == root else b""
                    if not big:
                        self.damaged += 1
                        continue
                    block, width = big, len(big) // self.block_size
                good += 1
                node = Node(block, paddr)
                if node.leaf:
                    yield node
                    continue
                for _key, at, size in node.records():
                    if size < 8:
                        continue
                    child = resolve(_U64.unpack_from(block, at)[0])
                    if child:
                        below.add(child)
                    else:
                        self.damaged += 1
            if not below:
                return
            level = below

    def _wide_root(self, paddr: int, block: bytes, subtype: int) -> bytes:
        """A root node larger than a block (its checksum covers all of it)."""
        if _U16.unpack_from(block, 28)[0] != subtype:
            return b""
        for blocks in (2, 4, 8, 16):
            try:
                data = self._read(paddr * self.block_size, blocks * self.block_size)
            except OSError:
                return b""
            if len(data) == blocks * self.block_size and checksum_ok(data):
                return data
        return b""

    # ── Volumes ───────────────────────────────────────────────────────────────

    def load_volumes(self, stop: Callable[[], bool] = lambda: False) -> list[Volume]:
        """Volumes of the newest checkpoint whose object map can be read."""
        for superblock in self._checkpoints:
            damaged = self.damaged
            volumes = self._volumes_of(superblock, stop)
            if volumes:
                self.volumes = volumes
                self.xid = _U64.unpack_from(superblock, 16)[0]
                self.damaged = damaged
                return volumes
            if stop():
                break
        return []

    def _volumes_of(self, superblock: bytes, stop: Callable[[], bool]) -> list[Volume]:
        xid = _U64.unpack_from(superblock, 16)[0]
        objects: dict[int, list[tuple[int, int, int]]] = {}
        self._load_omap(_U64.unpack_from(superblock, 0xA0)[0], objects, set(), stop)
        volumes: list[Volume] = []
        count = min(100, _U32.unpack_from(superblock, 0xB4)[0])
        for i in range(count):
            oid = _U64.unpack_from(superblock, 0xB8 + 8 * i)[0]
            if not oid:
                continue
            best = max((e for e in objects.get(oid, ()) if e[0] <= xid), default=None)
            block = self._object(best[1]) if best else b""
            if block[32:36] != b"APSB":
                continue
            volume = Volume.parse(block, len(volumes))
            volumes.append(volume)
        return volumes

    def _load_omap(
        self,
        paddr: int,
        objects: dict[int, list[tuple[int, int, int]]],
        visited: set[int],
        stop: Callable[[], bool],
    ) -> bool:
        block = self._object(paddr)
        if not block or _U16.unpack_from(block, 24)[0] != _T_OMAP:
            return False
        visited.add(paddr)
        tree = _U64.unpack_from(block, 0x30)[0]
        some = False
        for node in self._leaves(tree, _T_OMAP, lambda p: p, visited, stop):
            some = True
            for oid, xid, target, flags in _omap_entries(node):
                objects.setdefault(oid, []).append((xid, target, flags))
        return some

    def _skipped(self, volume: Volume) -> bool:
        """macOS's own volumes, when the container also holds the user's."""
        if volume.role in _ROLES_MACOS:
            return any(v.role not in _ROLES_MACOS for v in self.volumes)
        if volume.role == _ROLE_SYSTEM or volume.sealed:
            return any(v.role == _ROLE_DATA for v in self.volumes)
        return False

    # ── Files ─────────────────────────────────────────────────────────────────

    def walk(
        self,
        stop: Callable[[], bool],
        progress: Callable[[int], None],
        emit: Callable[[dict], None],
        old_nodes: bool = True,
    ) -> int:
        """
        Emit every file found and return how many. Without *old_nodes*, only
        what the volumes and their snapshots hold: few reads, for a disk in a
        bad way.
        """
        self.load_volumes(stop)
        if self._fusion:
            self.notes.append(
                "Fusion Drive : ce disque n'est que la moitié du volume, certains fichiers "
                "seront incomplets."
            )
        readable: list[Volume] = []
        for volume in self.volumes:
            state = "encrypted" if volume.encrypted else "readable"
            _log.info("[APFS] volume %r: %s, role %#x.", volume.name, state, volume.role)
            if self._skipped(volume):
                continue
            if volume.encrypted:
                self.notes.append(
                    f"Le volume « {volume.name} » est chiffré : ses fichiers ne peuvent pas "
                    "être lus sans le Mac d'origine ou le mot de passe."
                )
            elif volume.sealed:
                self.notes.append(
                    f"Le volume « {volume.name} » ne contient que macOS : il n'est pas lu."
                )
            else:
                readable.append(volume)
        if not self.volumes:
            _log.warning("[APFS] no usable checkpoint: looking for file trees block by block.")
            readable = [Volume(0, "", 0, False, True, False, 0, 0, 0, 0)]

        walkers = [
            _VolumeWalker(self, volume, f"/{volume.name}" if len(readable) > 1 else "", emit)
            for volume in readable
        ]
        total = max(1, len(walkers))
        for i, walker in enumerate(walkers):

            def _live(pct: int, i: int = i) -> None:
                progress((i * 100 + pct) * 55 // (100 * total))

            walker.live(stop, _live)
        for walker in walkers:
            walker.snapshots(stop)
        progress(60)
        if walkers and old_nodes and not stop():
            self._old_nodes(walkers, stop, lambda pct: progress(60 + pct * 35 // 100))
            for walker in walkers:
                walker.deleted(stop)
        dataless = sum(w.dataless for w in walkers)
        if dataless:
            self.notes.append(
                f"{dataless} fichier(s) ne sont que dans iCloud : leur contenu n'est pas sur "
                "ce disque."
            )
        if self.damaged:
            _log.warning("[APFS] %d metadata block(s) unreadable or damaged.", self.damaged)
        progress(100)
        return sum(w.count for w in walkers)

    def _old_nodes(
        self,
        walkers: list[_VolumeWalker],
        stop: Callable[[], bool],
        progress: Callable[[int], None],
    ) -> None:
        """Give each volume the leaves of its past file trees."""
        # Object ids are unique in a container: they tell which volume a node
        # belongs to. An unknown one goes with its closest neighbour. Volumes
        # that are not read count too, or their files would show up elsewhere.
        by_index = {w.volume.index: w for w in walkers}
        for volume in self.volumes:
            if volume.index not in by_index:
                self._load_omap(volume.omap_paddr, volume.objects, set(), stop)
        owners = sorted((oid, v.index) for v in self.volumes for oid in v.objects)

        def owner(oid: int) -> _VolumeWalker | None:
            if len(self.volumes) <= 1 or not owners:
                return walkers[0]
            at = bisect_left(owners, (oid, 0))
            near = owners[max(0, at - 1) : at + 1]
            return by_index.get(min(near, key=lambda o: abs(o[0] - oid))[1])

        seen: set[int] = set().union(*(w.visited for w in walkers))
        targets: dict[int, tuple[int, int]] = {}

        def take(paddr: int, block: bytes) -> None:
            node = Node(block, paddr)
            if not node.leaf:
                return
            if block[28] == _T_OMAP:
                for oid, xid, target, flags in _omap_entries(node):
                    if len(targets) < _OLD_NODES_MAX and not flags & _OMAP_ENCRYPTED:
                        targets.setdefault(target, (oid, xid))
            else:
                walker = owner(node.oid)
                if walker:
                    walker.old.add_leaf(node, paddr * self.block_size, walker.volume.hashed)

        windows = self._scan_windows(seen)
        size = self.block_size
        for n, start in enumerate(windows):
            if stop():
                return
            progress(n * 90 // len(windows))
            length = min(_SCAN_WINDOW, self.block_count * size - start)
            try:
                data = self._read(start, length)
            except OSError:
                continue  # looking for leftovers: not worth insisting on a bad area
            types, subtypes = data[24::size], data[28::size]
            for i, subtype in enumerate(subtypes):
                if subtype not in (_T_OMAP, _T_FSTREE) or types[i] not in (_T_ROOT, _T_NODE):
                    continue
                paddr = start // size + i
                block = data[i * size : (i + 1) * size]
                if paddr in seen or len(block) < size or not checksum_ok(block):
                    continue
                seen.add(paddr)
                take(paddr, block)
        # Nodes that old object maps point to, outside the areas searched.
        far = [paddr for paddr in targets if paddr not in seen]
        damaged = self.damaged
        for paddr, block in self._blocks(far):
            if stop():
                return
            oid, xid = targets[paddr]
            if (
                _U16.unpack_from(block, 28)[0] == _T_FSTREE
                and struct.unpack_from("<QQ", block, 8) == (oid, xid)
                and checksum_ok(block)
            ):
                take(paddr, block)
        self.damaged = damaged  # reused blocks are expected here
        progress(100)

    def _scan_windows(self, known: set[int]) -> list[int]:
        """Areas to search for old metadata: around the current one, mostly."""
        total = self.block_count * self.block_size
        limit = _SCAN_MAX // _SCAN_WINDOW
        everything = range(0, total, _SCAN_WINDOW)
        if len(everything) <= limit:
            return list(everything)
        density: dict[int, int] = {}
        for paddr in known:
            start = paddr * self.block_size // _SCAN_WINDOW * _SCAN_WINDOW
            density[start] = density.get(start, 0) + 1
        chosen = set(range(0, _SCAN_START, _SCAN_WINDOW))
        for start in sorted(density, key=lambda s: -density[s]):
            if len(chosen) >= limit:
                break
            chosen.add(start)
        return sorted(chosen)


def _omap_entries(node: Node) -> Iterator[tuple[int, int, int, int]]:
    """``(oid, xid, block, flags)`` of an object map leaf."""
    for key, at, size in node.records():
        if len(key) >= 16 and size >= 16:
            oid, xid = _EXTENT_VAL.unpack_from(key)
            flags, _size, paddr = _OMAP_VAL.unpack_from(node.block, at)
            yield oid, xid, paddr, flags


class _VolumeWalker:
    """Collects the records of one volume and turns them into files."""

    def __init__(
        self, container: ApfsContainer, volume: Volume, prefix: str, emit: Callable[[dict], None]
    ) -> None:
        self.container = container
        self.volume = volume
        self.count = 0
        self.dataless = 0
        self.visited: set[int] = set()
        self.now = _Records()
        self.past = _Records(versioned=True)
        self.old = _Records(versioned=True)
        self._prefix = prefix
        self._emit = emit
        self._whole = True
        self._in_use = _DedupIndex()
        self._folders: dict[int, str] = {}
        self._snapshot_of: dict[int, str] = {}

    # ── The three passes ──────────────────────────────────────────────────────

    def live(self, stop: Callable[[], bool], progress: Callable[[int], None]) -> None:
        volume, box = self.volume, self.container
        if not volume.omap_paddr:
            return
        damaged = box.damaged
        box._load_omap(volume.omap_paddr, volume.objects, self.visited, stop)
        nodes = max(1, len(volume.objects))
        for done, node in enumerate(self._tree(volume.root_oid, box.xid, stop)):
            self.now.add_leaf(node, node.paddr * box.block_size, volume.hashed)
            if done % 64 == 0:
                progress(min(80, done * 80 // nodes))
        self._whole = box.damaged == damaged
        size = box.block_size
        for paddr in self.visited:
            self._in_use.add(paddr * size, size)
        for spans in self.now.extents.values():
            for _logical, length, phys, _xid in spans:
                if phys:
                    self._in_use.add(phys * size, length)
        items = self.now.files.items()
        for n, (ident, file) in enumerate(items):
            if stop():
                return
            if n % 512 == 0:
                progress(80 + n * 20 // len(items))
            self._file(self.now, ident, file, deleted=file.parent == _PRIVATE_DIR)

    def snapshots(self, stop: Callable[[], bool]) -> None:
        """Files that only a snapshot still holds. Newest snapshot first."""
        volume, box = self.volume, self.container
        if not volume.snapshots or stop():
            return
        found: list[tuple[int, int, str]] = []
        for node in box._leaves(volume.snaps_paddr, 0x10, lambda p: p, self.visited, stop):
            for key, at, size in node.records():
                word = _U64.unpack_from(key)[0] if len(key) >= 8 else 0
                if word >> 60 == _R_SNAP and size >= 50:
                    paddr = _U64.unpack_from(node.block, at + 8)[0]
                    found.append((word & _ID_MASK, paddr, _cstring(node.block[at + 50 : at + size])))
        size = box.block_size
        for xid, paddr, name in sorted(found, reverse=True):
            if stop():
                return
            block = box._object(paddr)
            if block[32:36] != b"APSB":
                box.damaged += 1
                continue
            root = _U64.unpack_from(block, 0x88)[0]
            before = len(self.past.files)
            for node in self._tree(root, xid, stop):
                self.past.add_leaf(node, node.paddr * size, volume.hashed)
            if len(self.past.files) > before:
                for ident in list(self.past.files)[before:]:
                    self._snapshot_of[ident] = name
        for spans in self.past.extents.values():
            for _logical, length, phys, _xid in spans:
                if phys:
                    self._in_use.add(phys * size, length)
        backup = volume.role == _ROLE_BACKUP  # there, snapshots are the backups
        for ident, file in self.past.files.items():
            if stop():
                return
            if ident not in self.now.files:
                self._file(
                    self.past, ident, file, deleted=not backup, snapshot=self._snapshot_of[ident]
                )

    def deleted(self, stop: Callable[[], bool]) -> None:
        """Files described by old nodes only. Their contents are checked."""
        self._in_use.freeze()
        waiting = []
        for ident, file in self.old.files.items():
            if ident in self.now.files or ident in self.past.files:
                continue
            info = self._build(self.old, ident, file)
            if info:
                waiting.append(info)
        wiped = 0
        for info in sorted(waiting, key=lambda i: int(i["offset"])):
            if stop():
                break
            integrity = self._judge(info)
            if not integrity:
                wiped += 1
                continue
            info["integrity"] = integrity
            # With a damaged current tree, the file may well not be deleted.
            if self._whole and self.volume.omap_paddr:
                info["deleted"] = True
            self._emit(info)
            self.count += 1
        if wiped:
            _log.info(
                "[APFS] %r: %d deleted file(s) whose contents are gone.", self.volume.name, wiped
            )

    def _tree(self, root_oid: int, xid: int, stop: Callable[[], bool]) -> Iterator[Node]:
        root = self.volume.locate(root_oid, xid)
        if not root:
            self.container.damaged += 1
            return iter(())
        return self.container._leaves(
            root, _T_FSTREE, lambda oid: self.volume.locate(oid, xid), self.visited, stop
        )

    # ── One file ──────────────────────────────────────────────────────────────

    def _file(
        self, store: _Records, ident: int, file: _File, *, deleted: bool, snapshot: str = ""
    ) -> None:
        info = self._build(store, ident, file)
        if not info:
            return
        if deleted:
            info["deleted"] = True
        if snapshot:
            info["snapshot"] = snapshot
        self._emit(info)
        self.count += 1

    def _build(self, store: _Records, ident: int, file: _File) -> dict | None:
        if not file.regular:
            return None
        size = file.size
        extra: dict[str, int] = {}
        packed = self._packed(store, ident) if file.flags & 0x20 or not size else None
        if packed:
            runs, whole, size, extra = packed
        elif size:
            runs, whole = self._runs(store, file.stream, size)
            if all(start == HOLE for start, _length in runs):
                if file.flags & _SF_DATALESS:
                    self.dataless += 1
                    return None
                if store.versioned or not whole:
                    return None
        else:
            return None
        parent, name = file.parent, file.name
        if not name:
            parent, name = store.names.get(ident, (parent, f"fichier_{ident}"))
        first = next((start for start, _length in runs if start != HOLE), 0)
        info = {
            "name": name,
            "type": _file_type(name),
            "offset": first,
            "size_kb": max(1, -(-size // 1024)),
            "size_bytes": size,
            "device": "",
            "integrity": 95 if whole else 40,
            "mft_path": f"{self._prefix}{self._folder(parent)}/{name}",
            "source": "apfs",
            "fs": "APFS",
            "data_runs": runs,
            **extra,
        }
        if modified := _iso(file.modified):
            info["modified"] = modified
        return info

    def _packed(
        self, store: _Records, ident: int
    ) -> tuple[list[tuple[int, int]], bool, int, dict] | None:
        """Runs of the packed bytes of a file compressed by macOS."""
        attr = store.packed.get(ident)
        if attr is None or attr.kind not in PACKED_TYPES or not attr.unpacked:
            return None
        extra = {"decmpfs": attr.kind}
        if not PACKED_TYPES[attr.kind][1]:
            return [(attr.position + 16, attr.size - 16)], True, attr.unpacked, extra
        fork = store.forks.get(ident)
        if fork is None or not fork.size:
            return None
        if fork.stream:
            runs, whole = self._runs(store, fork.stream, fork.size)
        else:
            runs, whole = [(fork.position, fork.size)], True
        return runs, whole, attr.unpacked, extra

    def _runs(self, store: _Records, stream: int, size: int) -> tuple[list[tuple[int, int]], bool]:
        """
        ``(byte runs, all there)`` of a data stream. Parts that are not on the
        disk (sparse files) are HOLE runs.
        """
        block, limit = self.container.block_size, self.container.block_count
        runs: list[tuple[int, int]] = []
        whole = True

        def add(start: int, length: int) -> None:
            if runs and start != HOLE and runs[-1][0] != HOLE and sum(runs[-1]) == start:
                runs[-1] = (runs[-1][0], runs[-1][1] + length)
            elif runs and start == HOLE and runs[-1][0] == HOLE:
                runs[-1] = (HOLE, runs[-1][1] + length)
            else:
                runs.append((start, length))

        spans = sorted(store.extents.get(stream, ()))
        pos = 0
        for i, (logical, length, phys, xid) in enumerate(spans):
            end = min(logical + length, size)
            if i + 1 < len(spans) and spans[i + 1][0] < end and spans[i + 1][3] >= xid:
                end = spans[i + 1][0]  # rewritten since
            if end <= pos:
                continue
            if logical > pos:
                add(HOLE, logical - pos)
                whole = False
                pos = logical
            if phys and phys + length // block > limit:
                whole = False
                phys = 0
            add(phys * block + pos - logical if phys else HOLE, end - pos)
            pos = end
        if pos < size:
            add(HOLE, size - pos)
            whole = whole and bool(spans) and not store.versioned and self._whole
        return runs, whole

    def _folder(self, ident: int) -> str:
        """Path of a folder, from any of the trees that know it."""
        chain: list[int] = []
        names: list[str] = []
        path = ""
        while ident not in (0, 1, _ROOT_DIR, _PRIVATE_DIR):
            if ident in self._folders:
                path = self._folders[ident]
                break
            for store in (self.now, self.past, self.old):
                if ident in store.dirs:
                    parent, name = store.dirs[ident]
                    if not name:
                        parent, name = store.names.get(ident, (parent, f"dossier_{ident}"))
                    break
            else:
                path = "/Dossier inconnu"
                break
            if ident in chain:
                break
            chain.append(ident)
            names.append(name)
            ident = parent
        for ident, name in zip(reversed(chain), reversed(names), strict=True):
            path = f"{path}/{name}"
            self._folders[ident] = path
        return path

    def _judge(self, info: dict) -> int:
        """Integrity of a deleted file, 0 when its contents are gone."""
        runs = [(s, n) for s, n in info["data_runs"] if s != HOLE]
        if "decmpfs" in info and not PACKED_TYPES[info["decmpfs"]][1]:
            return 85  # the bytes are in the node that was just checked
        start, length = runs[0]
        try:
            head = self.container._read(start, min(length, 4096))
        except OSError:
            return 25
        if not any(head):
            return 0  # erased by the SSD (TRIM)
        reused = any(self._in_use.overlaps(s, n) for s, n in runs)
        verdict = None if "decmpfs" in info else self._check_type(info["type"], head)
        if info["integrity"] < 90:
            return 40 if verdict is not False and not reused else 25
        if verdict is False:
            return 25
        if reused:
            return 60 if verdict else 30
        return 85 if verdict else 70

    def _check_type(self, kind: str, head: bytes) -> bool | None:
        return self.container._check_head(kind, head[:16])

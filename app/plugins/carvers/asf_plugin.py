"""
Lumina — ASF carver plugin (WMV / WMA, Windows Media 7-12).

An ASF file is a sequence of objects ``GUID(16) + u64 LE size + payload``:

    Header Object  (contains File Properties, Stream Properties, …)
    Data Object
    [Simple Index / Index objects]

The *File Properties Object* stores the exact file size (unless the file was
written in broadcast mode). The plugin cross-checks it against the Header and
Data object sizes before trusting it, and chooses .wmv / .wma from the
stream types declared in the header.
"""

from __future__ import annotations

import struct

from ._source_view import SourceView
from .base_plugin import BaseCarverPlugin, Measurement

_HEADER_GUID = bytes.fromhex("3026B2758E66CF11A6D900AA0062CE6C")
_DATA_GUID = bytes.fromhex("3626B2758E66CF11A6D900AA0062CE6C")
_FILE_PROPS_GUID = bytes.fromhex("A1DCAB8C47A9CF118EE400C00C205365")
_VIDEO_MEDIA_GUID = bytes.fromhex("C0EF19BC4D5BCF11A8FD00805F5C442B")
_AUDIO_MEDIA_GUID = bytes.fromhex("409E69F84D5BCF11A8FD00805F5C442B")

_INDEX_GUIDS = frozenset(bytes.fromhex(h) for h in (
    "90080033B1E5CF1189F400A0C90349CB",  # Simple Index
    "D329E2D6DA35D111903400A0C90349BE",  # Index
    "F803B1FEAD12644C840F2A1D2F7AD48C",  # Media Object Index
    "D03FB73C4A0C0348953DEDF7B6228F0C",  # Timecode Index
))

_MAX_HEADER = 16 * 1024 * 1024
_MAX_INDEX_OBJECTS = 16


class AsfPlugin(BaseCarverPlugin):
    extension = ".wmv"
    category = "video"
    min_size = 30
    default_size_kb = 20000
    handled_extensions = (".wmv", ".wma", ".asf")

    @property
    def signatures(self) -> list[tuple[bytes, bytes | None]]:
        return [(_HEADER_GUID, None)]

    def validate_mime(self, file_bytes: bytes) -> bool:
        if len(file_bytes) < 30 or file_bytes[:16] != _HEADER_GUID:
            return False
        header_size = struct.unpack_from("<Q", file_bytes, 16)[0]
        n_objects = struct.unpack_from("<I", file_bytes, 24)[0]
        return (
            30 < header_size <= _MAX_HEADER
            and 1 <= n_objects <= 1000
            and file_bytes[28] == 0x01
            and file_bytes[29] == 0x02
        )

    def refine_extension(self, data: bytes, idx: int) -> str:
        window = data[idx: idx + 64 * 1024]
        has_video = _VIDEO_MEDIA_GUID in window
        has_audio = _AUDIO_MEDIA_GUID in window
        if has_audio and not has_video:
            return ".wma"
        return ".wmv"

    def measure(self, data, start, footer, read_at, abs_offset):
        view = SourceView(data, start, read_at, abs_offset)
        head = view.get(0, 30)
        if len(head) < 30:
            return None
        header_size = struct.unpack_from("<Q", head, 16)[0]
        n_objects = struct.unpack_from("<I", head, 24)[0]
        if not 30 < header_size <= _MAX_HEADER:
            return None

        header = view.get(0, header_size)
        file_size, broadcast = self._file_properties(header, n_objects)

        data_obj = view.get(header_size, 24)
        data_size = 0
        if len(data_obj) == 24 and data_obj[:16] == _DATA_GUID:
            data_size = struct.unpack_from("<Q", data_obj, 16)[0]
        structural = header_size + data_size if data_size >= 50 else 0

        if file_size and not broadcast and structural and structural <= file_size:
            if self._objects_end(view, structural, file_size):
                return Measurement(file_size, 100, True)
            return Measurement(file_size, 75, False)
        if structural:
            # Broadcast / unknown file size: header + data, plus index objects.
            end = self._skip_index_objects(view, structural)
            return Measurement(end, 75, False)
        if file_size and not broadcast:
            return Measurement(file_size, 70, False)
        return None

    @staticmethod
    def _file_properties(header: bytes, n_objects: int) -> tuple[int, bool]:
        pos = 30
        for _ in range(min(n_objects, 1000)):
            if pos + 24 > len(header):
                break
            guid = header[pos: pos + 16]
            size = struct.unpack_from("<Q", header, pos + 16)[0]
            if size < 24:
                break
            if guid == _FILE_PROPS_GUID and pos + 92 <= len(header):
                file_size = struct.unpack_from("<Q", header, pos + 40)[0]
                flags = struct.unpack_from("<I", header, pos + 88)[0]
                return file_size, bool(flags & 0x1)
            pos += size
        return 0, False

    @staticmethod
    def _objects_end(view: SourceView, pos: int, file_size: int) -> bool:
        """True when the objects after the Data Object end exactly at file_size."""
        for _ in range(_MAX_INDEX_OBJECTS):
            if pos == file_size:
                return True
            hdr = view.get(pos, 24)
            if len(hdr) < 24:
                return False
            size = struct.unpack_from("<Q", hdr, 16)[0]
            if size < 24 or pos + size > file_size:
                return False
            pos += size
        return pos == file_size

    @staticmethod
    def _skip_index_objects(view: SourceView, pos: int) -> int:
        for _ in range(_MAX_INDEX_OBJECTS):
            hdr = view.get(pos, 24)
            if len(hdr) < 24 or hdr[:16] not in _INDEX_GUIDS:
                break
            size = struct.unpack_from("<Q", hdr, 16)[0]
            if size < 24 or size > 256 * 1024 * 1024:
                break
            pos += size
        return pos

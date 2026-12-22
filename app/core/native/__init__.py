"""Rust signature search.

``client.py`` lets the helper scan an image file by itself. ``stream.py`` scans
physical disks: Lumina reads the disk (``device.py``) and streams its blocks to
the helper.
"""

from app.core.native.client import (
    NativeAnomalyError,
    NativeProtocolError,
    NativeScanClient,
    NativeScanError,
    NativeUnavailableError,
)
from app.core.native.protocol import (
    NativeCandidate,
    NativeCandidateBatch,
    NativeFinished,
    NativeProgress,
    NativeSignature,
    NativeSource,
)

__all__ = [
    "NativeAnomalyError",
    "NativeCandidate",
    "NativeCandidateBatch",
    "NativeFinished",
    "NativeProgress",
    "NativeProtocolError",
    "NativeScanClient",
    "NativeScanError",
    "NativeSignature",
    "NativeSource",
    "NativeUnavailableError",
]

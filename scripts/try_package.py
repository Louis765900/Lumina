#!/usr/bin/env python3
"""
Try a packaged Lumina the way its users will: outside the source folder.

    python scripts/try_package.py /usr/bin/lumina
    python scripts/try_package.py --extract dist/Lumina-2.0.0-x86_64.AppImage

Checks the version, a recovery from the command line (with the Rust engine),
and that the window opens and closes without an error.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import random
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def _photo(rng: random.Random) -> bytes:
    """A JPEG by its structure: enough for the scanner, not for a viewer."""
    tables = b"\xff\xdb\x00\x43\x00" + bytes([1] * 64)
    frame = b"\xff\xc0\x00\x0b\x08\x00\x40\x00\x40\x01\x01\x11\x00"
    codes = b"\xff\xc4\x00\x14\x00" + bytes([1] + [0] * 15) + b"\x00"
    head = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    scan = bytes(rng.randrange(255) for _ in range(rng.randrange(20_000, 90_000)))
    return (
        head
        + tables
        + frame
        + codes
        + b"\xff\xda\x00\x08\x01\x01\x00\x00\x3f\x00"
        + scan
        + b"\xff\xd9"
    )


def _check_scan(program: list[str], folder: Path, env: dict[str, str]) -> None:
    rng = random.Random(1)
    photos = [_photo(rng) for _ in range(5)]
    disk = bytearray(16 * 1024 * 1024)
    for i, data in enumerate(photos):
        at = (i * 3 + 1) * 1024 * 1024
        disk[at : at + len(data)] = data
    image = folder / "disque.img"
    image.write_bytes(disk)
    out = folder / "retrouvés"
    # "native" refuses to go on without the Rust engine: it must be inside.
    command = [*program, "scan", str(image), "--mode", "deep", "--engine", "native"]
    subprocess.run([*command, "--output", str(out)], check=True, env=env, timeout=120)
    found = {hashlib.sha256(p.read_bytes()).hexdigest() for p in out.rglob("*") if p.is_file()}
    assert found == {hashlib.sha256(p).hexdigest() for p in photos}, "photos missing or altered"


def _check_window(program: list[str], env: dict[str, str]) -> None:
    env = {**env, "LUMINA_TRY_WINDOW": "1"}
    if sys.platform.startswith("linux") and shutil.which("xvfb-run"):
        # The real display code, on a screen that only exists in memory.
        env.pop("QT_QPA_PLATFORM", None)
        program = ["xvfb-run", "-a", *program]
    done = subprocess.run(program, env=env, timeout=120, check=False)
    assert done.returncode == 0, f"the window failed (code {done.returncode})"


def main() -> int:
    from app.core.version import VERSION

    parser = argparse.ArgumentParser(description="Try a packaged Lumina.")
    parser.add_argument("program", type=Path)
    parser.add_argument("--extract", action="store_true", help="run an AppImage without FUSE")
    args = parser.parse_args()
    program = [str(args.program.resolve())]
    env = dict(os.environ)
    if args.extract:
        env["APPIMAGE_EXTRACT_AND_RUN"] = "1"
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        env["HOME"] = str(folder)
        os.chdir(folder)
        started = time.monotonic()
        said = subprocess.run(
            [*program, "version"], check=True, env=env, capture_output=True, text=True, timeout=60
        ).stdout
        assert VERSION in said, said
        _check_scan(program, folder, env)
        _check_window(program, env)
    print(f"[try] {args.program}: everything works ({time.monotonic() - started:.0f} s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

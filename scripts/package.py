#!/usr/bin/env python3
"""
Turn a finished build into what people download.

Usage, after ``python scripts/build.py``::

    python scripts/package.py deb        # dist/lumina-recovery_2.0.0_amd64.deb
    python scripts/package.py appimage   # dist/Lumina-2.0.0-x86_64.AppImage
    python scripts/package.py dmg        # dist/Lumina-2.0.0-arm64.dmg (on a Mac)

The version comes from app/core/version.py. The .dmg is signed and notarized
when the variables of an Apple developer account are set (see docs/SIGNING.md);
otherwise the program gets the anonymous signature that Apple processors
require, and macOS warns on the first launch.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"
LINUX = ROOT / "assets" / "linux"
APP_ID = "io.github.louis765900.lumina"
PACKAGE = "lumina-recovery"
ICON_SIZES = (64, 128, 256, 512)

# The small program at the head of every AppImage (MIT licence).
_RUNTIME = "https://github.com/AppImage/type2-runtime/releases/download/20251108/runtime-{arch}"
_RUNTIME_SHA256 = {
    "x86_64": "2fca8b443c92510f1483a883f60061ad09b46b978b2631c807cd873a47ec260d",
    "aarch64": "00cbdfcf917cc6c0ff6d3347d59e0ca1f7f45a6df1a428a0d6d8a78664d87444",
}


def _run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    print(f"[package] $ {' '.join(cmd)}", flush=True)
    return subprocess.run(cmd, check=True, **kw)


def version() -> str:
    text = (ROOT / "app" / "core" / "version.py").read_text(encoding="utf-8")
    found = re.search(r'VERSION = "([^"]+)"', text)
    assert found, "app/core/version.py holds no VERSION"
    return found.group(1)


def debian_version(value: str) -> str:
    """``2.1.0-rc1`` comes before ``2.1.0``: Debian writes that with a tilde."""
    return value.replace("-", "~")


# ── Linux ────────────────────────────────────────────────────────────────────


def _install_linux(target: Path, program: str) -> None:
    """The program and its desktop files under *target*."""
    build = DIST / "lumina"
    if not (build / "lumina").is_file():
        raise SystemExit("[package] dist/lumina is missing: run python scripts/build.py first")
    shutil.copytree(build, target / program, symlinks=True)

    share = target / "usr" / "share"
    copies = [
        (ROOT / "assets" / "lumina.desktop", share / "applications" / f"{APP_ID}.desktop"),
        (LINUX / f"{APP_ID}.metainfo.xml", share / "metainfo" / f"{APP_ID}.metainfo.xml"),
    ]
    for size in ICON_SIZES:
        icons = share / "icons" / "hicolor" / f"{size}x{size}" / "apps"
        copies.append((ROOT / "assets" / "logo" / f"lumina-{size}.png", icons / f"{APP_ID}.png"))
    for source, dest in copies:
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, dest)

    info = share / "metainfo" / f"{APP_ID}.metainfo.xml"
    day = time.strftime("%Y-%m-%d", time.gmtime(_source_date()))
    text = info.read_text(encoding="utf-8")
    text = text.replace("@VERSION@", debian_version(version())).replace("@DATE@", day)
    info.write_text(text, encoding="utf-8")


def _source_date() -> int:
    if value := os.environ.get("SOURCE_DATE_EPOCH"):
        return int(value)
    done = subprocess.run(
        ["git", "log", "-1", "--format=%ct"], cwd=ROOT, capture_output=True, text=True, check=False
    )
    return int(done.stdout.strip() or time.time())


def _elf_files(folder: Path) -> list[Path]:
    found = []
    for path in sorted(folder.rglob("*")):
        if path.is_file() and not path.is_symlink():
            with path.open("rb") as f:
                if f.read(4) == b"\x7fELF":
                    found.append(path)
    return found


def _set_modes(folder: Path) -> None:
    folder.chmod(0o755)
    programs = {"lumina", "lumina_scan", "AppRun"}
    for path in folder.rglob("*"):
        if not path.is_symlink():
            path.chmod(0o755 if path.is_dir() or path.name in programs else 0o644)


def system_packages(folder: Path) -> list[str]:
    """The Debian packages of the libraries the program takes from the system."""
    inside = str(folder)
    env = {**os.environ, "LD_LIBRARY_PATH": str(folder / "_internal")}
    outside, missing, glibc = set(), set(), (2, 0)
    for path in _elf_files(folder):
        listing = subprocess.run(
            ["ldd", str(path)], capture_output=True, text=True, env=env, check=False
        ).stdout
        for line in listing.splitlines():
            name, arrow, where = line.strip().partition(" => ")
            if where.startswith("not found"):
                missing.add(f"{name} ({path.name})")
            elif arrow and where.startswith("/") and not where.startswith(inside):
                outside.add(where.split(" (")[0])
        needed = re.findall(rb"GLIBC_(\d+)\.(\d+)", path.read_bytes())
        glibc = max([glibc, *((int(a), int(b)) for a, b in needed)])
    if missing:
        raise SystemExit(
            "[package] libraries missing on this machine, the program would not start "
            f"elsewhere either: {', '.join(sorted(missing))}"
        )
    packages = set()
    for library in outside:
        real = os.path.realpath(library)
        for candidate in (library, real, library.removeprefix("/usr"), real.removeprefix("/usr")):
            done = subprocess.run(
                ["dpkg", "-S", candidate], capture_output=True, text=True, check=False
            )
            owners = [x for x in done.stdout.splitlines() if "diversion " not in x]
            if owners:
                packages.add(owners[0].split(":", 1)[0])
                break
        else:
            raise SystemExit(f"[package] no Debian package holds {library}")
    packages.discard("libc6")
    return [f"libc6 (>= {glibc[0]}.{glibc[1]})", *sorted(packages)]


def build_deb() -> Path:
    arch = subprocess.run(
        ["dpkg", "--print-architecture"], capture_output=True, text=True, check=True
    ).stdout.strip()
    number = debian_version(version())
    out = DIST / f"{PACKAGE}_{number}_{arch}.deb"
    with tempfile.TemporaryDirectory() as tmp:
        tree = Path(tmp) / "deb"
        _install_linux(tree, "usr/lib/lumina")
        (tree / "usr" / "bin").mkdir()
        (tree / "usr" / "bin" / "lumina").symlink_to("../lib/lumina/lumina")
        policy = tree / "usr" / "share" / "polkit-1" / "actions" / f"{APP_ID}.policy"
        policy.parent.mkdir(parents=True)
        shutil.copyfile(LINUX / policy.name, policy)
        docs = tree / "usr" / "share" / "doc" / PACKAGE
        docs.mkdir(parents=True)
        shutil.copyfile(LINUX / "copyright", docs / "copyright")
        _set_modes(tree)

        size = sum(p.lstat().st_size for p in tree.rglob("*")) // 1024
        control = (LINUX / "control.in").read_text(encoding="utf-8")
        for name, value in {
            "PACKAGE": PACKAGE,
            "VERSION": number,
            "ARCH": arch,
            "SIZE": str(size),
            "DEPENDS": ", ".join(system_packages(tree / "usr" / "lib" / "lumina")),
        }.items():
            control = control.replace(f"@{name}@", value)
        meta = tree / "DEBIAN"
        meta.mkdir(mode=0o755)
        (meta / "control").write_text(control, encoding="utf-8")
        sums = [
            f"{hashlib.md5(p.read_bytes()).hexdigest()}  {p.relative_to(tree)}\n"
            for p in sorted((tree / "usr").rglob("*"))
            if p.is_file() and not p.is_symlink()
        ]
        (meta / "md5sums").write_text("".join(sums), encoding="utf-8")
        env = {**os.environ, "SOURCE_DATE_EPOCH": str(_source_date())}
        _run(["dpkg-deb", "--root-owner-group", "-Zxz", "--build", str(tree), str(out)], env=env)
    return out


def _runtime(arch: str) -> bytes:
    with urllib.request.urlopen(_RUNTIME.format(arch=arch), timeout=60) as reply:
        data = reply.read()
    if hashlib.sha256(data).hexdigest() != _RUNTIME_SHA256[arch]:
        raise SystemExit("[package] the AppImage runtime is not the expected file")
    return data


def build_appimage() -> Path:
    arch = platform.machine()
    out = DIST / f"Lumina-{version()}-{arch}.AppImage"
    with tempfile.TemporaryDirectory() as tmp:
        tree = Path(tmp) / "Lumina.AppDir"
        _install_linux(tree, "usr/lib/lumina")
        system_packages(tree / "usr" / "lib" / "lumina")  # fails when one is missing
        (tree / "AppRun").symlink_to("usr/lib/lumina/lumina")
        (tree / f"{APP_ID}.desktop").symlink_to(f"usr/share/applications/{APP_ID}.desktop")
        icon = f"usr/share/icons/hicolor/256x256/apps/{APP_ID}.png"
        (tree / f"{APP_ID}.png").symlink_to(icon)
        (tree / ".DirIcon").symlink_to(icon)
        _set_modes(tree)
        image = Path(tmp) / "image"
        # Every date comes from SOURCE_DATE_EPOCH: same source, same file.
        env = {**os.environ, "SOURCE_DATE_EPOCH": str(_source_date())}
        _run(
            [
                *("mksquashfs", str(tree), str(image), "-root-owned", "-noappend", "-quiet"),
                *("-no-progress", "-comp", "zstd", "-Xcompression-level", "19"),
            ],
            env=env,
        )
        with out.open("wb") as f, image.open("rb") as squashfs:
            f.write(_runtime(arch))
            shutil.copyfileobj(squashfs, f)
    out.chmod(0o755)
    return out


# ── macOS ────────────────────────────────────────────────────────────────────


def _is_macho(path: Path) -> bool:
    with path.open("rb") as f:
        return f.read(4) in (b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe")


def _sign_app(app: Path, identity: str) -> None:
    """Sign every program and library from the inside out, then the app."""
    options = ["--force", "--sign", identity]
    if identity != "-":
        entitlements = ROOT / "assets" / "macos" / "entitlements.plist"
        options += ["--timestamp", "--options", "runtime", "--entitlements", str(entitlements)]
    inner = [p for p in app.rglob("*") if p.is_file() and not p.is_symlink() and _is_macho(p)]
    main = app / "Contents" / "MacOS" / "Lumina"
    for path in sorted(inner, key=lambda p: -len(p.parts)):
        if path != main:
            subprocess.run(["codesign", *options, str(path)], check=True)
    for framework in sorted(app.rglob("*.framework"), key=lambda p: -len(p.parts)):
        subprocess.run(["codesign", *options, str(framework)], check=True)
    _run(["codesign", *options, str(app)])
    _run(["codesign", "--verify", "--deep", "--strict", str(app)])


def build_dmg() -> Path:
    app = DIST / "Lumina.app"
    if not app.is_dir():
        raise SystemExit("[package] dist/Lumina.app is missing: run python scripts/build.py first")
    identity = os.environ.get("MACOS_SIGN_IDENTITY") or "-"
    _sign_app(app, identity)
    out = DIST / f"Lumina-{version()}-{platform.machine()}.dmg"
    out.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp) / "Lumina"
        folder.mkdir()
        _run(["ditto", str(app), str(folder / "Lumina.app")])
        (folder / "Applications").symlink_to("/Applications")
        create = ["hdiutil", "create", "-volname", "Lumina", "-srcfolder", str(folder)]
        _run([*create, "-fs", "HFS+", "-format", "UDZO", "-ov", str(out)])
    if identity == "-":
        print("[package] no Apple certificate: anonymous signature, macOS will warn")
        return out
    _run(["codesign", "--force", "--timestamp", "--sign", identity, str(out)])
    account = {
        "--apple-id": os.environ.get("MACOS_NOTARY_APPLE_ID", ""),
        "--team-id": os.environ.get("MACOS_NOTARY_TEAM_ID", ""),
        "--password": os.environ.get("MACOS_NOTARY_PASSWORD", ""),
    }
    if not all(account.values()):
        raise SystemExit("[package] signed, but the notarization account is incomplete")
    print("[package] sending the .dmg to Apple for notarization", flush=True)
    credentials = [word for pair in account.items() for word in pair]
    subprocess.run(
        ["xcrun", "notarytool", "submit", str(out), *credentials, "--wait", "--timeout", "30m"],
        check=True,
    )
    _run(["xcrun", "stapler", "staple", str(out)])
    _run(
        ["spctl", "--assess", "--type", "open", "--context", "context:primary-signature", str(out)]
    )
    return out


BUILDERS = {"deb": build_deb, "appimage": build_appimage, "dmg": build_dmg}


def main() -> int:
    parser = argparse.ArgumentParser(description="Package a finished Lumina build.")
    parser.add_argument("kind", nargs="+", choices=sorted(BUILDERS))
    for kind in parser.parse_args().kind:
        out = BUILDERS[kind]()
        print(f"[done] {out.relative_to(ROOT)} ({out.stat().st_size / 1e6:.0f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

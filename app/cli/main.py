"""
Lumina CLI — scriptable data recovery interface.

Usage:
    lumina scan <source> [options]
    lumina list-disks [--format json|table]
    lumina modules [--format json|table]
    lumina recover <source> --files <report.json> --output <dir>
    lumina info <source>
    lumina version

Exit codes:
    0 — success
    1 — error
    2 — scan interrupted (Ctrl+C)
    3 — no files found
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import signal
import sys
import threading
from typing import Any

from app.core.platform import give_to_user, is_admin, make_dirs
from app.core.version import VERSION

_VERSION = VERSION
_log = logging.getLogger("lumina.cli")
_stop_event = threading.Event()


def _setup_logging(verbose: bool, quiet: bool) -> None:
    level = logging.DEBUG if verbose else (logging.ERROR if quiet else logging.WARNING)
    # The lumina.* loggers set their own INFO level for lumina.log, so the
    # level must sit on the console handler too, or they still print here.
    handler = logging.StreamHandler(sys.stderr)
    handler.setLevel(level)
    handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    logging.basicConfig(level=level, handlers=[handler])


def _handle_sigint(signum: int, frame: Any) -> None:
    _stop_event.set()


# ── list-disks ────────────────────────────────────────────────────────────────

def cmd_list_disks(args: argparse.Namespace) -> int:
    from app.core.disk_detector import DiskDetector
    disks = DiskDetector.list_physical_disks() if getattr(args, "physical", False) else DiskDetector.list_disks()
    if args.format == "json":
        print(json.dumps(disks, indent=2))
    else:
        # Table
        header = f"{'Device':<20} {'Name':<40} {'Size GB':>8} {'Model':<20}"
        print(header)
        print("-" * len(header))
        for d in disks:
            print(
                f"{d.get('device', '?'):<20} {d.get('name', '?'):<40} "
                f"{d.get('size_gb', 0):>8.1f} {d.get('model', '?'):<20}"
            )
    return 0


# ── image ────────────────────────────────────────────────────────────────────

def _fmt_bytes(n: float) -> str:
    for unit in ("o", "Ko", "Mo", "Go", "To"):
        if abs(n) < 1024 or unit == "To":
            return f"{n:.1f} {unit}" if unit != "o" else f"{int(n)} o"
        n /= 1024
    return f"{n:.1f} To"


def cmd_image(args: argparse.Namespace) -> int:
    from app.core.imaging import (
        DeviceStalledError,
        DiskImager,
        ImagingError,
        ImagingProgress,
        check_destination,
    )
    from app.core.platform import PLATFORM, device_size, to_raw_device

    source = args.source
    if PLATFORM == "win32" and len(source) == 2 and source[1] == ":":
        source = to_raw_device(source)

    size = device_size(source)
    try:
        check_destination(source, args.output, size, resume=not args.no_resume)
    except ImagingError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    imager = DiskImager(
        source,
        args.output,
        map_path=args.map,
        block_size=args.block_size * 1024,
        sector_size=args.sector_size,
        retries=args.retries,
        read_timeout_s=args.timeout,
        resume=not args.no_resume,
        priority_files=args.photos_first,
    )

    def on_progress(p: ImagingProgress) -> None:
        if args.quiet:
            return
        print(
            f"\r[{p.phase:<5}] {p.percent:5.1f}%  sauvé {_fmt_bytes(p.rescued)}"
            f"  illisible {_fmt_bytes(p.bad)}  erreurs {p.read_errors}"
            f"  {_fmt_bytes(p.rate_bps)}/s   ",
            end="", file=sys.stderr, flush=True,
        )

    try:
        result = imager.run(progress_cb=on_progress, stop_flag=_stop_event.is_set)
    except DeviceStalledError as exc:
        print(f"\nError: {exc}\nDébranchez puis rebranchez le disque et relancez la même "
              "commande : l'image reprendra où elle s'est arrêtée.", file=sys.stderr)
        return 3
    except (ImagingError, OSError) as exc:
        print(f"\nError: {exc}", file=sys.stderr)
        return 2

    if not args.quiet:
        print(file=sys.stderr)
    summary = {
        "completed": result.completed,
        "stopped": result.stopped,
        "size": result.size,
        "rescued": result.rescued,
        "bad": result.bad,
        "read_errors": result.read_errors,
        "elapsed_s": round(result.elapsed_s, 1),
        "image": result.image_path,
        "map": result.map_path,
        "bad_ranges": result.bad_ranges[:1000],
    }
    print(json.dumps(summary, indent=2))
    return 0 if result.completed else 1


# ── info ─────────────────────────────────────────────────────────────────────

def cmd_info(args: argparse.Namespace) -> int:
    from app.core.platform import PLATFORM, to_raw_device
    source = args.source
    raw = to_raw_device(source) if PLATFORM == "win32" else source
    print(f"Source : {source}")
    print(f"Raw    : {raw}")
    # Try to detect FS
    try:
        flags = os.O_RDONLY
        if hasattr(os, "O_BINARY"):
            flags |= os.O_BINARY  # type: ignore[attr-defined]
        fd = os.open(raw, flags)
        try:
            from app.core.fs_parser import detect_fs
            parser = detect_fs(raw, fd)
            if parser:
                print(f"FS     : {parser.name}")
            else:
                print("FS     : Unknown (carving only)")
        finally:
            os.close(fd)
    except OSError as exc:
        print(f"FS     : Cannot open device — {exc}")
    # File size if it's a regular file
    try:
        size = os.path.getsize(source)
        print(f"Size   : {size:,} bytes ({size / 1024 / 1024:.1f} MB)")
    except OSError:
        pass
    return 0


# ── version ───────────────────────────────────────────────────────────────────

def cmd_version(args: argparse.Namespace) -> int:
    print(f"Lumina v{_VERSION}")
    return 0


def cmd_modules(args: argparse.Namespace) -> int:
    from app.modules import get_module_registry

    registry = get_module_registry()
    rows = [
        {
            "id": manifest.module_id,
            "status": manifest.status,
            "enabled": registry.is_enabled(manifest.module_id),
            "priority": manifest.priority,
            "pyinstaller_safe": manifest.pyinstaller_safe,
            "windows_v2_safe": manifest.windows_v2_safe,
        }
        for manifest in registry.manifests()
    ]
    if args.format == "json":
        print(json.dumps(rows, indent=2))
    else:
        header = f"{'Module':<26} {'Status':<12} {'Enabled':<8} {'Priority':<8}"
        print(header)
        print("-" * len(header))
        for row in rows:
            priority = "-" if row["priority"] is None else str(row["priority"])
            enabled = "yes" if row["enabled"] else "no"
            print(f"{row['id']:<26} {row['status']:<12} {enabled:<8} {priority:<8}")
    return 0


# ── Report formatters ─────────────────────────────────────────────────────────

def _emit_json(files: list[dict], output_file: str | None) -> None:
    from app.modules.reporting_suite import emit_json

    emit_json(files, output_file)


def _emit_jsonl(file_info: dict) -> None:
    from app.modules.reporting_suite import emit_jsonl

    emit_jsonl(file_info)


def _emit_dfxml(files: list[dict], source: str, output_file: str | None) -> None:
    from app.modules.reporting_suite import emit_dfxml

    emit_dfxml(files, source, output_file)


def _emit_csv(files: list[dict], output_file: str | None) -> None:
    from app.modules.reporting_suite import emit_csv

    emit_csv(files, output_file)


# ── scan ─────────────────────────────────────────────────────────────────────


def _carve_sync(
    raw: str, engine: str, *, progress_cb: Any, file_found_cb: Any, dedup_check: Any
) -> None:
    """Signature search with the Rust engine, or the Python one without it."""
    from app.core.file_carver import ClaimSet, FileCarver
    from app.core.native.client import NativeScanError
    from app.core.native.stream import NativeStreamError, carve_device

    carver = FileCarver()
    counter: dict[str, int] = {}
    claims = ClaimSet()
    start = 0
    if engine != "python":
        try:
            summary = carve_device(
                raw,
                carver,
                on_file=file_found_cb,
                on_progress=progress_cb,
                stop_flag=_stop_event.is_set,
                dedup_check=dedup_check,
                counter=counter,
                claims=claims,
            )
            if summary.end in ("lost", "stalled"):
                raise OSError(summary.message)
            if summary.bad_zones:
                print(
                    f"{summary.bad_zones} unreadable zone(s), {summary.bad_bytes} bytes skipped.",
                    file=sys.stderr,
                )
            return
        except NativeScanError as exc:
            if engine == "native":
                raise OSError(str(exc)) from exc
            start = exc.resume_offset if isinstance(exc, NativeStreamError) else 0
            print(f"Rust engine unavailable, using Python: {exc}", file=sys.stderr)
    carver.scan(
        raw,
        progress_cb=progress_cb,
        file_found_cb=file_found_cb,
        stop_flag=_stop_event.is_set,
        dedup_check=dedup_check,
        start_offset=start,
        counter=counter,
        claims=claims,
    )


def _run_scan_sync(
    source: str,
    scan_mode: str,
    engine: str,
    types_filter: set[str] | None,
    min_size_kb: int,
    max_size_kb: int | None,
    progress: bool,
    quiet: bool,
    jsonl_streaming: bool,
) -> tuple[list[dict], bool]:
    """
    Run a synchronous (non-Qt) scan. Returns (files, was_interrupted).
    Uses FileCarver + fs_parser directly, bypassing ScanWorker/QThread.
    """
    from app.core.dedup import _DedupIndex, claimed_runs
    from app.core.fs_parser import detect_fs
    from app.core.platform import PLATFORM, to_raw_device
    from app.modules import get_module_registry
    from app.modules.search_filters import FilterCriteria, matches_file

    raw = to_raw_device(source) if PLATFORM == "win32" else source
    files: list[dict] = []
    was_interrupted = False
    registry = get_module_registry()
    integrity_score_enabled = registry.is_enabled("integrity-score")
    storage_index_enabled = registry.is_enabled("storage-index")
    search_filters_enabled = registry.is_enabled("search-filters")
    criteria = FilterCriteria(
        types=frozenset(types_filter or ()),
        min_size_kb=min_size_kb,
        max_size_kb=max_size_kb,
    )

    def _stop() -> bool:
        return _stop_event.is_set()

    def _progress(pct: int) -> None:
        if progress and not quiet:
            print(f"\r[{pct:3d}%] Scanning...", end="", file=sys.stderr, flush=True)

    def _file_found(fi: dict) -> None:
        if integrity_score_enabled:
            from app.modules.integrity_score import enrich_file

            fi = enrich_file(fi)
        if search_filters_enabled:
            if not matches_file(fi, criteria):
                return
        else:
            if types_filter and fi.get("type", "").upper() not in types_filter:
                return
            sz = fi.get("size_kb", 0)
            if sz < min_size_kb:
                return
            if max_size_kb is not None and sz > max_size_kb:
                return
        if jsonl_streaming:
            _emit_jsonl(fi)
        files.append(fi)

    # Phase 1: FS metadata
    dedup = _DedupIndex()
    fs_ok = False
    flags = os.O_RDONLY
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY  # type: ignore[attr-defined]
    try:
        fd = os.open(raw, flags)
    except OSError as exc:
        print(f"Error: cannot open {raw!r}: {exc}", file=sys.stderr)
        if isinstance(exc, PermissionError) and not is_admin():
            print("Reading a disk needs administrator rights.", file=sys.stderr)
        return [], False

    try:
        parser = detect_fs(raw, fd)
        if parser:
            def _mft_found(fi: dict) -> None:
                for start, length in claimed_runs(fi):
                    dedup.add(start, length)
                _file_found(fi)
            parser.enumerate_files(
                stop_flag=_stop,
                progress_cb=lambda p: _progress(p // 5),
                file_found_cb=_mft_found,
            )
            for note in parser.notes:
                print(f"Note: {note}", file=sys.stderr)
            dedup.freeze()
            fs_ok = bool(len(dedup))

        # Phase 2: carving (deep scan only)
        if scan_mode == "deep":
            _carve_sync(
                raw,
                engine,
                progress_cb=lambda p: _progress(20 + p * 80 // 100),
                file_found_cb=_file_found,
                dedup_check=dedup.overlaps if fs_ok else None,
            )
    except KeyboardInterrupt:
        was_interrupted = True
    except OSError as exc:
        print(f"Error during scan: {exc}", file=sys.stderr)
    finally:
        os.close(fd)

    if progress and not quiet:
        print(file=sys.stderr)  # newline after progress

    if storage_index_enabled and files:
        from app.modules.storage_index import index_scan_results

        index_scan_results(files, source=source)

    return files, was_interrupted or _stop_event.is_set()


def _recover_files(
    files: list[dict], output_dir: str, compute_hash: bool, source: str
) -> list[dict]:
    """Extract files to output_dir. Returns list of successfully recovered file_infos."""
    from app.core.extraction import iter_recovered, plan_reads, recovery_relpath, unique_path
    from app.core.platform import PLATFORM, to_raw_device
    from app.core.recovery import validate_recovery_destination

    check = validate_recovery_destination([{"device": source}], output_dir)
    if check.blocked:
        print(f"Error: {check.message}", file=sys.stderr)
        return []
    raw = to_raw_device(source) if PLATFORM == "win32" else source
    recovered = []

    flags = os.O_RDONLY
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY  # type: ignore[attr-defined]
    try:
        fd = os.open(raw, flags)
    except OSError as exc:
        print(f"Error: cannot open {raw!r} for extraction: {exc}", file=sys.stderr)
        return []

    try:
        for fi in files:
            if _stop_event.is_set():
                break
            ranges, keep = plan_reads(fi)
            if not ranges or not keep:
                continue
            dest = unique_path(os.path.join(output_dir, recovery_relpath(fi)))
            try:
                make_dirs(os.path.dirname(dest) or output_dir)
                sha = hashlib.sha256()
                written = 0
                with open(dest, "wb") as out:
                    give_to_user(dest)
                    for chunk in iter_recovered(fd, fi):
                        out.write(chunk)
                        sha.update(chunk)
                        written += len(chunk)
                if compute_hash:
                    fi["sha256"] = sha.hexdigest()
                if written < keep:
                    fi["partial"] = True
                fi["extracted_name"] = dest
                recovered.append(fi)
            except OSError as exc:
                print(f"  Warning: failed to extract {fi.get('name')}: {exc}", file=sys.stderr)
    finally:
        os.close(fd)
    return recovered


def cmd_scan(args: argparse.Namespace) -> int:
    source = args.source
    scan_mode = args.mode
    fmt = args.format
    types_filter = {t.strip().upper() for t in args.types.split(",")} if args.types else None
    min_size_kb = args.min_size or 0
    max_size_kb = args.max_size

    jsonl_streaming = fmt == "json" and not args.report
    _setup_logging(args.verbose, args.quiet)

    if not args.quiet:
        print(f"Scanning {source!r} ({scan_mode} mode)...", file=sys.stderr)

    files, interrupted = _run_scan_sync(
        source=source,
        scan_mode=scan_mode,
        engine=args.engine,
        types_filter=types_filter,
        min_size_kb=min_size_kb,
        max_size_kb=max_size_kb,
        progress=args.progress,
        quiet=args.quiet,
        jsonl_streaming=jsonl_streaming,
    )

    if not args.quiet:
        print(f"Found {len(files)} file(s).", file=sys.stderr)

    # Recovery
    if not args.no_recover and args.output and files:
        recovered = _recover_files(files, args.output, args.hash, source)
        if not args.quiet:
            print(f"Recovered {len(recovered)} file(s) to {args.output!r}.", file=sys.stderr)

    # Report
    if not jsonl_streaming:
        if fmt == "json":
            _emit_json(files, args.report)
        elif fmt == "csv":
            _emit_csv(files, args.report)
        elif fmt == "dfxml":
            _emit_dfxml(files, source, args.report)

    if interrupted:
        return 2
    if not files:
        return 3
    return 0


# ── recover ───────────────────────────────────────────────────────────────────

def cmd_recover(args: argparse.Namespace) -> int:
    report_path = args.files
    output_dir = args.output
    try:
        with open(report_path, encoding="utf-8") as f:
            files = json.load(f)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Error reading report {report_path!r}: {exc}", file=sys.stderr)
        return 1

    recovered = _recover_files(files, output_dir, getattr(args, "hash", False), args.source)
    print(f"Recovered {len(recovered)}/{len(files)} file(s) to {output_dir!r}.")
    return 0 if recovered else 1


# ── parser ────────────────────────────────────────────────────────────────────

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="lumina",
        description="Lumina — data recovery CLI",
    )
    sub = p.add_subparsers(dest="command")

    # scan
    ps = sub.add_parser("scan", help="Scan a disk or image for recoverable files")
    ps.add_argument("source", help="Device or image path (e.g. C:, /dev/sda, disk.img)")
    ps.add_argument("--mode", choices=["quick", "deep"], default="deep")
    ps.add_argument("--engine", choices=["auto", "native", "python"], default="auto")
    ps.add_argument("--output", "-o", help="Output directory for recovered files")
    ps.add_argument("--format", "-f", choices=["json", "csv", "dfxml"], default="json")
    ps.add_argument("--report", "-r", help="Write report to this file instead of stdout")
    ps.add_argument("--types", help="Comma-separated file extensions to include (e.g. jpg,png)")
    ps.add_argument("--min-size", type=int, default=0, metavar="KB")
    ps.add_argument("--max-size", type=int, default=None, metavar="KB")
    ps.add_argument("--no-recover", action="store_true", help="Scan only, do not extract files")
    ps.add_argument("--hash", action="store_true", help="Compute SHA-256 after extraction")
    ps.add_argument("--verbose", "-v", action="store_true")
    ps.add_argument("--quiet", "-q", action="store_true")
    ps.add_argument("--progress", action="store_true", help="Show progress on stderr")

    # list-disks
    pl = sub.add_parser("list-disks", help="List available disks")
    pl.add_argument("--format", choices=["json", "table"], default="table")
    pl.add_argument("--physical", action="store_true",
                    help="List whole physical disks (also those without a drive letter)")

    # image
    pim = sub.add_parser(
        "image",
        help="Copy a whole disk to an image file (ddrescue-style, resumable)",
    )
    pim.add_argument("source", help=r"Disk or volume (e.g. \\.\PhysicalDrive1, E:, /dev/sdb)")
    pim.add_argument("output", help="Image file to create (e.g. maxtor.img)")
    pim.add_argument("--map", help="Map file (default: <output>.map.json)")
    pim.add_argument("--retries", type=int, default=1, help="Extra passes over bad sectors")
    pim.add_argument("--block-size", type=int, default=1024, metavar="KB")
    pim.add_argument("--sector-size", type=int, default=512)
    pim.add_argument("--timeout", type=float, default=60.0, metavar="S",
                     help="Give up when the disk does not answer for this long")
    pim.add_argument("--no-resume", action="store_true",
                     help="Start over even if a map file exists")
    pim.add_argument("--photos-first", action="store_true",
                     help="Copy the photos, videos and documents found on the disk first")
    pim.add_argument("--quiet", "-q", action="store_true")

    # modules
    pm = sub.add_parser("modules", help="List optional Lumina modules")
    pm.add_argument("--format", choices=["json", "table"], default="table")

    # recover
    pr = sub.add_parser("recover", help="Recover files from a previous scan report")
    pr.add_argument("source", help="Device or image path")
    pr.add_argument("--files", required=True, help="Path to scan report JSON")
    pr.add_argument("--output", "-o", required=True, help="Output directory")
    pr.add_argument("--hash", action="store_true")

    # info
    pi = sub.add_parser("info", help="Show volume information")
    pi.add_argument("source")

    # version
    sub.add_parser("version", help="Show version")

    return p


def main() -> None:
    signal.signal(signal.SIGINT, _handle_sigint)
    parser = build_parser()
    args = parser.parse_args()

    if not args.command:
        parser.print_help()
        sys.exit(1)

    dispatch = {
        "scan": cmd_scan,
        "list-disks": cmd_list_disks,
        "image": cmd_image,
        "modules": cmd_modules,
        "recover": cmd_recover,
        "info": cmd_info,
        "version": cmd_version,
    }
    fn = dispatch.get(args.command)
    if fn is None:
        parser.print_help()
        sys.exit(1)

    try:
        code = fn(args)
    except SystemExit:
        raise
    except Exception as exc:
        print(f"Fatal error: {exc}", file=sys.stderr)
        _log.exception("CLI fatal error")
        code = 1

    sys.exit(code)


if __name__ == "__main__":
    main()

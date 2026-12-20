#!/usr/bin/env python3
"""
Write the GitHub release notes for one version.

Usage::

    python scripts/release_notes.py 2.0.0 [--sha256 dist/SHA256SUMS.txt] [--output notes.md]

The body is the version's section of CHANGELOG.md, after a short block on how
to download and check the executable.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPO = "https://github.com/Louis765900/Lumina"


def changelog_section(text: str, version: str) -> str:
    """Return the body of ``## [version]`` in a Keep a Changelog file."""
    heading = re.compile(rf"^## \[{re.escape(version)}\][^\n]*\n", re.MULTILINE)
    found = heading.search(text)
    if not found:
        raise SystemExit(f"CHANGELOG.md has no section for {version}")
    rest = text[found.end() :]
    end = re.search(r"^## \[|^\[[^\]]+\]: ", rest, re.MULTILINE)
    return (rest[: end.start()] if end else rest).strip()


_BLOCK_START = re.compile(r"^(\s*[-*+] |\s*\d+\. |#|>|\||```)")


def unwrap(markdown: str) -> str:
    """Join hard-wrapped lines: GitHub release bodies keep every line break."""
    out: list[str] = []
    in_code = False
    for line in markdown.splitlines():
        if line.startswith("```"):
            in_code = not in_code
            out.append(line)
            continue
        joinable = (
            not in_code
            and out
            and out[-1].strip()
            and line.strip()
            and not _BLOCK_START.match(line)
            and not out[-1].startswith(("#", "```"))
        )
        if joinable:
            out[-1] = f"{out[-1].rstrip()} {line.strip()}"
        else:
            out.append(line)
    return "\n".join(out)


def build_notes(version: str, changelog: str, sha256: str | None = None) -> str:
    lines = []
    if "-" in version:
        lines += [
            "> [!NOTE]",
            "> Version de test. Elle n'a pas encore été essayée sur assez de vrais disques "
            "pour être appelée finale : vos retours sont les bienvenus dans les issues.",
            "",
        ]
    lines += [
        "## Télécharger",
        "",
        "1. Téléchargez **`Lumina.exe`** ci-dessous (Windows 10 et 11, 64 bits).",
        "2. Lancez-le et acceptez la demande administrateur : elle sert à lire les disques.",
        "3. L'exécutable n'est pas encore signé. Si SmartScreen l'arrête : "
        "*Informations complémentaires* → *Exécuter quand même*.",
        "",
        f"Guide complet : [README]({REPO}#readme).",
    ]
    if sha256:
        lines += [
            "",
            "Empreinte SHA-256 (à comparer avec `Get-FileHash Lumina.exe` dans PowerShell) :",
            "",
            "```",
            sha256.strip(),
            "```",
        ]
    lines += ["", unwrap(changelog_section(changelog, version)), ""]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("version", help="e.g. 2.0.0 (a leading v is ignored)")
    parser.add_argument("--sha256", type=Path, help="SHA256SUMS file to quote")
    parser.add_argument("--output", "-o", type=Path, help="Write here (UTF-8) instead of stdout")
    args = parser.parse_args(argv)
    version = args.version.removeprefix("v")
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    sha = args.sha256.read_text(encoding="utf-8") if args.sha256 else None
    notes = build_notes(version, changelog, sha)
    if args.output:
        args.output.write_text(notes, encoding="utf-8")
    else:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stdout.write(notes)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

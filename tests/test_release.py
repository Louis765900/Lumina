"""Release plumbing: one version everywhere, notes taken from the changelog."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

from app.core.version import VERSION
from scripts.release_notes import build_notes, changelog_section, unwrap

ROOT = Path(__file__).resolve().parent.parent


def test_version_has_a_changelog_section():
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert changelog_section(changelog, VERSION)


def test_pyproject_takes_the_version_from_the_app():
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert "version" in data["project"]["dynamic"]
    assert data["tool"]["setuptools"]["dynamic"]["version"]["attr"] == "app.core.version.VERSION"


def test_version_is_semver():
    assert re.fullmatch(r"\d+\.\d+\.\d+(-[0-9A-Za-z.]+)?", VERSION)


def test_section_stops_at_the_next_version_and_link_list():
    text = (
        "# Journal\n\n## [2.0.0] — 2026-12-20\n\n### Ajouté\n\n- A\n\n"
        "## [1.0.0]\n\n- B\n\n[2.0.0]: https://example.com\n"
    )
    assert changelog_section(text, "2.0.0") == "### Ajouté\n\n- A"
    assert changelog_section(text, "1.0.0") == "- B"


def test_unknown_version_is_refused():
    import pytest

    with pytest.raises(SystemExit):
        changelog_section("## [1.0.0]\n- B\n", "9.9.9")


def test_notes_quote_the_checksum():
    text = "## [2.0.0]\n\n- A\n"
    notes = build_notes("2.0.0", text, "abc123  Lumina.exe\n")
    assert "abc123  Lumina.exe" in notes
    assert notes.rstrip().endswith("- A")
    assert "Lumina.exe" in notes.split("```")[0]


def test_unwrap_joins_wrapped_lines_only():
    text = (
        "Intro on\ntwo lines.\n\n### Titre\n\n- item one\n  continued\n- item two\n\n"
        "```\ncode\nkept\n```"
    )
    assert unwrap(text) == (
        "Intro on two lines.\n\n### Titre\n\n- item one continued\n- item two\n\n"
        "```\ncode\nkept\n```"
    )


def test_prerelease_notes_say_so():
    text = "## [2.0.0-rc2]\n\n- A\n\n## [2.0.0]\n\n- B\n"
    assert "Version de test" in build_notes("2.0.0-rc2", text)
    assert "Version de test" not in build_notes("2.0.0", text)


def test_license_file_is_the_gpl_v3():
    head = (ROOT / "LICENSE").read_text(encoding="utf-8")[:200]
    assert "GNU GENERAL PUBLIC LICENSE" in head and "Version 3" in head


def test_notes_say_whether_the_files_are_signed():
    text = "## [2.0.0]\n\n- A\n"
    plain = build_notes("2.0.0", text)
    assert "pas encore signé" in plain
    assert "Ouvrir quand même" in plain
    signed = build_notes("2.0.0", text, windows_signed=True, macos_signed=True)
    assert "pas encore" not in signed
    for name in ("Lumina.exe", ".dmg", ".deb", ".AppImage"):
        assert name in signed


def test_debian_version_sorts_before_the_final_one():
    from scripts.package import debian_version, version

    assert debian_version("2.1.0-rc1") == "2.1.0~rc1"
    assert version() == VERSION


def test_workflows_only_use_the_secrets_that_are_documented():
    documented = (ROOT / "docs" / "SIGNING.md").read_text(encoding="utf-8")
    for path in (ROOT / ".github" / "workflows").glob("*.yml"):
        for name in re.findall(r"(?:secrets|vars)\.([A-Z_]+)", path.read_text(encoding="utf-8")):
            assert name in documented, f"{path.name}: {name}"


def test_desktop_files_share_one_identifier():
    app_id = "io.github.louis765900.lumina"
    for name in (f"assets/linux/{app_id}.policy", f"assets/linux/{app_id}.metainfo.xml"):
        assert app_id in (ROOT / name).read_text(encoding="utf-8")
    for name in ("main.py", "assets/lumina.desktop", "scripts/package.py"):
        assert app_id in (ROOT / name).read_text(encoding="utf-8")

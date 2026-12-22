"""Titanium interface: themes, reduced motion, settings and native controls."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

try:
    from PyQt6.QtCore import Qt

    HAS_QT = True
except Exception:  # pragma: no cover - CI without Qt
    HAS_QT = False

needs_qt = pytest.mark.skipif(not HAS_QT, reason="PyQt6 not available")


# ── Settings ──────────────────────────────────────────────────────────────────


def test_settings_theme_and_motion_defaults_and_validation():
    from app.core.settings import default_settings, validate_settings

    assert default_settings()["theme"] == "auto"
    assert default_settings()["reduce_motion"] == "auto"
    ok = validate_settings({"theme": " Dark ", "reduce_motion": "on"})
    assert ok["theme"] == "dark" and ok["reduce_motion"] == "on"
    bad = validate_settings({"theme": "purple", "reduce_motion": True})
    assert bad["theme"] == "auto" and bad["reduce_motion"] == "auto"


def test_resolve_theme_env_wins_then_setting(monkeypatch):
    from app.ui import system_prefs

    monkeypatch.setenv("LUMINA_THEME", "dark")
    assert system_prefs.resolve_theme("light") == "dark"
    monkeypatch.delenv("LUMINA_THEME")
    assert system_prefs.resolve_theme("light") == "light"
    monkeypatch.setattr(system_prefs, "system_dark", lambda: True)
    assert system_prefs.resolve_theme("auto") == "dark"
    monkeypatch.setattr(system_prefs, "system_dark", lambda: False)
    assert system_prefs.resolve_theme("auto") == "light"


def test_reduced_motion_env_setting_and_os(monkeypatch):
    from app.ui import system_prefs

    monkeypatch.setattr(system_prefs, "_os_reduced_motion", lambda: True)
    monkeypatch.setattr(system_prefs, "_settings", lambda: {"reduce_motion": "auto"})
    monkeypatch.delenv("LUMINA_REDUCE_MOTION", raising=False)
    system_prefs.refresh()
    assert system_prefs.reduced_motion() is True
    monkeypatch.setattr(system_prefs, "_settings", lambda: {"reduce_motion": "off"})
    system_prefs.refresh()
    assert system_prefs.reduced_motion() is False
    monkeypatch.setenv("LUMINA_REDUCE_MOTION", "1")
    system_prefs.refresh()
    assert system_prefs.reduced_motion() is True
    system_prefs.refresh()


def test_system_probes_never_raise(monkeypatch):
    from app.ui import system_prefs

    def boom(*_a, **_k):
        raise OSError("no such tool")

    monkeypatch.setattr(system_prefs.subprocess, "run", boom)
    assert system_prefs._run(["gsettings"]) == ""
    assert isinstance(system_prefs._os_reduced_motion(), bool)


# ── Palette ───────────────────────────────────────────────────────────────────


def _contrast(a: str, b: str) -> float:
    def lum(h: str) -> float:
        h = h.lstrip("#")
        rgb = [int(h[i : i + 2], 16) / 255 for i in (0, 2, 4)]
        lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
        return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]

    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def test_both_themes_define_the_same_tokens():
    from app.ui.palette import DARK, LIGHT

    assert set(LIGHT) == set(DARK)
    for theme in (LIGHT, DARK):
        assert all(re.fullmatch(r"#[0-9A-F]{6}", v) for v in theme.values())
        # The identity colours of the brief stay the same in both themes.
        assert theme["ACCENT"] == "#FF6A00"
        assert theme["ACCENT2"] == "#FF852E"
        assert theme["LED_OK"] == "#32D074"
        assert theme["LED_ERR"] == "#FF453A"


@pytest.mark.parametrize("theme_name", ["LIGHT", "DARK"])
def test_text_contrast_meets_wcag_aa(theme_name):
    import app.ui.palette as pal

    t = getattr(pal, theme_name)
    pairs = [
        ("TEXT", "BG"),
        ("TEXT", "SURFACE"),
        ("TEXT", "SURFACE2"),
        ("SUB", "SURFACE"),
        ("SUB", "BG"),
        ("MUTED", "SURFACE"),
        ("MUTED", "BG"),
        ("ACCENT_TEXT", "SURFACE"),
        ("ACCENT_TEXT", "ACCENT_SOFT"),
        ("ACCENT_ON", "ACCENT"),
        ("OK", "OK_BG"),
        ("WARN", "WARN_BG"),
        ("ERR", "ERR_BG"),
        ("SIDE_TEXT", "SIDEBAR"),
        ("SIDE_MUTED", "SIDEBAR"),
        ("TOOLTIP_TEXT", "TOOLTIP_BG"),
        ("TEXT", "BTN_BOTTOM"),
    ]
    for fg, bg in pairs:
        assert _contrast(t[fg], t[bg]) >= 4.5, (theme_name, fg, bg)


@needs_qt
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_stylesheet_resolves_every_token_in_each_theme(theme):
    """palette.py picks the theme at import: check each one in a fresh process."""
    code = (
        "import json, re, sys\n"
        "from PyQt6.QtWidgets import QApplication\n"
        "app = QApplication(sys.argv)\n"
        "from app.ui import palette\n"
        "from app.ui.theme import stylesheet, load_fonts\n"
        "qss = re.sub(r'/\\*.*?\\*/', '', stylesheet(), flags=re.S)\n"
        "print(json.dumps({'theme': palette.THEME, 'left': sorted(set(re.findall(r'@[A-Z_]+', qss))),"
        " 'fonts': load_fonts()}))\n"
    )
    env = dict(os.environ, LUMINA_THEME=theme, QT_QPA_PLATFORM="offscreen")
    out = subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, timeout=120
    )
    assert out.returncode == 0, out.stderr
    data = json.loads(out.stdout.strip().splitlines()[-1])
    assert data["theme"] == theme
    assert data["left"] == []
    assert "DSEG7 Modern" in data["fonts"]


def test_font_licence_is_shipped_next_to_the_font():
    fonts = ROOT / "app" / "ui" / "assets" / "fonts"
    assert (fonts / "DSEG7Modern-Bold.ttf").is_file()
    licence = (fonts / "DSEG-LICENSE.txt").read_text(encoding="utf-8")
    assert "SIL OPEN FONT LICENSE" in licence.upper()
    notices = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    assert "DSEG" in notices and "Uiverse" in notices


def test_design_references_keep_their_credit_and_licence():
    refs = ROOT / "docs" / "design" / "references"
    assert "MIT License" in (refs / "LICENSE-uiverse.txt").read_text(encoding="utf-8")
    pages = list(refs.glob("*.html"))
    assert len(pages) >= 20
    for page in pages:
        text = page.read_text(encoding="utf-8")
        assert "From Uiverse.io by" in text, page.name
        # Offline: nothing is fetched from the network.
        assert not re.search(r"(src|href)\s*=\s*[\"']https?://", text), page.name
        assert "@import" not in text, page.name


# ── Native controls ───────────────────────────────────────────────────────────


@pytest.fixture
def reduced(monkeypatch):
    from app.ui import system_prefs

    monkeypatch.setenv("LUMINA_REDUCE_MOTION", "1")
    system_prefs.refresh()
    yield
    system_prefs.refresh()


@needs_qt
def test_toggle_switch_behaves_like_a_checkbox(qapp, reduced):
    from PyQt6.QtCore import QEvent
    from PyQt6.QtGui import QKeyEvent

    from app.ui.titanium import ToggleSwitch

    sw = ToggleSwitch("Masquer les fichiers système")
    seen: list[bool] = []
    sw.toggled.connect(seen.append)
    sw.show()
    assert not sw.isChecked()
    sw.setChecked(True)
    assert sw.isChecked() and sw._pos == 1.0  # no animation with reduced motion
    sw.click()
    assert not sw.isChecked()
    sw.setFocus()
    for kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
        qapp.sendEvent(sw, QKeyEvent(kind, Qt.Key.Key_Space, Qt.KeyboardModifier.NoModifier, " "))
    assert sw.isChecked()
    assert seen == [True, False, True]
    assert sw.accessibleName() == "Masquer les fichiers système"
    assert sw.sizeHint().width() > sw.minimumSizeHint().width()
    sw.grab()  # paints without error


@needs_qt
def test_ring_gauge_shows_only_given_values(qapp):
    from app.ui.titanium import RingGauge

    g = RingGauge(120)
    assert g.value() == 0.0
    g.set_value(150)
    assert g.value() == 100.0
    g.set_value(-3)
    assert g.value() == 0.0
    g.set_value(None)
    assert g.value() is None
    assert "inconnue" in g.accessibleDescription()
    for state in ("run", "pause", "done", "error"):
        g.set_state(state)
        g.grab()
    # The gauge has no timer: it never moves by itself.
    from PyQt6.QtCore import QTimer

    assert not g.findChildren(QTimer)


@needs_qt
def test_segmented_bar_and_control(qapp, reduced):
    from PyQt6.QtCore import QEvent
    from PyQt6.QtGui import QKeyEvent

    from app.ui.titanium import SegmentedBar, SegmentedControl

    bar = SegmentedBar(1.7)
    assert bar.fraction() == 1.0
    bar.set_fraction(0.25)
    assert bar.accessibleDescription() == "25 %"
    bar.resize(200, 8)
    bar.grab()

    ctl = SegmentedControl(["Rapide", "Approfondi", "Image"], 0)
    got: list[int] = []
    ctl.changed.connect(got.append)
    ctl.resize(ctl.sizeHint())
    ctl.show()
    for key in (Qt.Key.Key_Right, Qt.Key.Key_End, Qt.Key.Key_Right, Qt.Key.Key_Home):
        qapp.sendEvent(ctl, QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier))
    assert got == [1, 2, 0]
    assert ctl.current_text() == "Rapide"
    ctl.grab()


@needs_qt
def test_led_does_not_blink_with_reduced_motion(qapp, reduced):
    from app.ui.titanium import Led

    led = Led("off")
    led.set_state("accent", blink=True)
    assert not led._timer.isActive()
    assert led.state() == "accent"
    assert "orange" in led.accessibleDescription()


@needs_qt
def test_led_blinks_when_motion_is_allowed(qapp, monkeypatch):
    from app.ui import system_prefs
    from app.ui.titanium import Led

    monkeypatch.setenv("LUMINA_REDUCE_MOTION", "0")
    system_prefs.refresh()
    try:
        led = Led("off")
        led.set_state("accent", blink=True)
        assert led._timer.isActive()
        led.set_state("ok")
        assert not led._timer.isActive()
    finally:
        system_prefs.refresh()


@needs_qt
def test_led_icon_has_on_and_off_states(qapp):
    from PyQt6.QtGui import QIcon

    from app.ui.titanium import led_icon

    icon = led_icon()
    off = icon.pixmap(14, 14, QIcon.Mode.Normal, QIcon.State.Off).toImage()
    on = icon.pixmap(14, 14, QIcon.Mode.Normal, QIcon.State.On).toImage()
    assert off != on


@needs_qt
def test_main_window_switches_screens_at_once_with_reduced_motion(qapp, reduced, monkeypatch):
    import app.ui.main_window as mw

    monkeypatch.setattr(mw.HomeScreen, "refresh_disks", lambda self: None)
    win = mw.MainWindow()
    try:
        win._fade_to(mw.IDX_TOOLS)
        assert win._stack.currentIndex() == mw.IDX_TOOLS
        assert win._stack.graphicsEffect() is None
        # Keyboard: Enter on a navigation line opens its screen.
        from PyQt6.QtCore import QEvent
        from PyQt6.QtGui import QKeyEvent

        item = win.sidebar_item(mw.IDX_PARTITIONS)
        assert item.focusPolicy() == Qt.FocusPolicy.StrongFocus
        qapp.sendEvent(
            item, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier)
        )
        assert win._stack.currentIndex() == mw.IDX_PARTITIONS
        # Status lamp follows the scan state.
        win._set_status("Scan en cours", "accent", blink=True)
        assert win._status_led.state() == "accent"
    finally:
        win._tray.hide()
        win.deleteLater()


@needs_qt
def test_appearance_choice_is_saved(qapp, reduced, monkeypatch, tmp_path):
    import app.core.settings as settings_mod
    import app.ui.main_window as mw

    path = tmp_path / "settings.json"
    monkeypatch.setattr(settings_mod, "settings_path", lambda env=None: path)
    monkeypatch.setattr(mw.HomeScreen, "refresh_disks", lambda self: None)
    win = mw.MainWindow()
    try:
        from app.ui import palette

        # Choosing the theme already shown saves it and asks nothing.
        win._set_theme(palette.THEME)
        assert json.loads(path.read_text(encoding="utf-8"))["theme"] == palette.THEME
        win._set_motion("on")
        assert json.loads(path.read_text(encoding="utf-8"))["reduce_motion"] == "on"
    finally:
        win._tray.hide()
        win.deleteLater()


@needs_qt
def test_scan_screen_gauge_follows_real_progress(qapp, reduced):
    from app.ui.screen_scan import ScanScreen

    screen = ScanScreen()
    screen._on_progress(37)
    assert screen._gauge.value() == 37
    assert screen._prog_bar.fraction() == pytest.approx(0.37)
    assert screen._pct_lbl.text() == "37%"

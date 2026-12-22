"""What the operating system says about appearance: dark mode and reduced motion.

Every probe has a short timeout and never raises: an unanswered question
means "light" and "animations allowed", like the system defaults.

    resolve_theme()    -> "light" | "dark"  (setting, LUMINA_THEME, then the OS)
    reduced_motion()   -> bool              (setting, LUMINA_REDUCE_MOTION, then the OS)
"""

from __future__ import annotations

import os
import subprocess
import sys
from functools import lru_cache

_TIMEOUT = 1.5


def _run(cmd: list[str]) -> str:
    try:
        out = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=_TIMEOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return (out.stdout or "").strip()


def _settings() -> dict:
    try:
        from app.core.settings import load_settings

        return load_settings()
    except Exception:  # never stop the start-up for a preference
        return {}


# ── Dark mode ─────────────────────────────────────────────────────────────────


def _qt_dark() -> bool | None:
    try:
        from PyQt6.QtCore import Qt
        from PyQt6.QtGui import QGuiApplication

        if QGuiApplication.instance() is None:
            return None
        scheme = QGuiApplication.styleHints().colorScheme()
    except Exception:
        return None
    if scheme == Qt.ColorScheme.Dark:
        return True
    if scheme == Qt.ColorScheme.Light:
        return False
    return None


def _os_dark() -> bool | None:
    if sys.platform == "win32":
        try:
            import winreg

            key = winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
            )
            value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
            return value == 0
        except OSError:
            return None
    if sys.platform == "darwin":
        return _run(["defaults", "read", "-g", "AppleInterfaceStyle"]).lower() == "dark"
    scheme = _run(["gsettings", "get", "org.gnome.desktop.interface", "color-scheme"])
    if scheme:
        return "dark" in scheme
    return None


def system_dark() -> bool:
    """True when the desktop uses a dark appearance."""
    qt = _qt_dark()
    if qt is not None:
        return qt
    return bool(_os_dark())


def resolve_theme(setting: str | None = None) -> str:
    env = os.environ.get("LUMINA_THEME", "").strip().lower()
    choice = env or (setting if setting is not None else _settings().get("theme", "auto"))
    if choice in ("light", "dark"):
        return choice
    return "dark" if system_dark() else "light"


# ── Reduced motion ────────────────────────────────────────────────────────────


def _os_reduced_motion() -> bool:
    if sys.platform == "win32":
        try:
            import ctypes

            enabled = ctypes.c_int(1)
            spi_getclientareaanimation = 0x1042
            ok = ctypes.windll.user32.SystemParametersInfoW(
                spi_getclientareaanimation, 0, ctypes.byref(enabled), 0
            )
            return bool(ok) and not enabled.value
        except Exception:
            return False
    if sys.platform == "darwin":
        return _run(["defaults", "read", "com.apple.universalaccess", "reduceMotion"]) == "1"
    if _run(["gsettings", "get", "org.gnome.desktop.interface", "enable-animations"]) == "false":
        return True
    factor = _run(["kreadconfig5", "--group", "KDE", "--key", "AnimationDurationFactor"])
    return factor in ("0", "0.0")


@lru_cache(maxsize=1)
def reduced_motion() -> bool:
    """True when animations should be skipped (setting, env, then the OS)."""
    env = os.environ.get("LUMINA_REDUCE_MOTION", "").strip().lower()
    if env in ("1", "true", "yes", "on"):
        return True
    if env in ("0", "false", "no", "off"):
        return False
    choice = _settings().get("reduce_motion", "auto")
    if choice == "on":
        return True
    if choice == "off":
        return False
    return _os_reduced_motion()


def refresh() -> None:
    """Forget the cached answer (after the user changed the setting)."""
    reduced_motion.cache_clear()

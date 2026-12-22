"""
Lumina — colours of the interface ("Titanium" design).

Two themes inspired by precision instruments:

* ``light`` — Aluminium: brushed-aluminium canvas, satin plates, a graphite
  control strip on the left.
* ``dark``  — Graphite: graphite plates on a carbon canvas.

Both share one signal orange for actions and the progress of real work, and
LED colours (green, amber, red) for states. The theme is chosen once, when
this module is first imported: ``LUMINA_THEME`` (light/dark), else the
``theme`` setting (auto/light/dark), else the operating system. A new theme
takes effect at the next start of Lumina, because every screen copies its
colours at import:

    from app.ui.palette import ACCENT as _ACCENT, LINE as _LINE

The WIN98_* / BEVEL_* / CARD names are kept as aliases so older imports still
work; do not use them in new code.
"""

from app.ui.system_prefs import resolve_theme

LIGHT: dict[str, str] = {
    # Canvas and plates
    "BG": "#E4E4E1",
    "SURFACE": "#F4F4F2",
    "SURFACE_LOW": "#ECECE9",  # lower edge of a plate's satin gradient
    "SURFACE2": "#EBEBE8",  # insets, consoles, table headers
    "WELL": "#D6D6D2",  # recessed tracks (switches, segmented controls)
    "WELL_SHADE": "#B9B9B5",  # inner shadow at the top of a well
    # Lines
    "LINE": "#CFCFCB",
    "LINE2": "#B8B8B5",  # titanium: input and button edges
    "LINE_HI": "#FFFFFF",  # light catching the top edge of a plate
    # Text
    "TEXT": "#111113",
    "TEXT2": "#2A2A2D",
    "SUB": "#48484C",
    "MUTED": "#626266",
    "DISABLED": "#9A9A97",
    # Signal orange
    "ACCENT": "#FF6A00",
    "ACCENT2": "#FF852E",
    "ACCENT_HOVER": "#FF7A1A",
    "ACCENT_PRESSED": "#E85F00",
    "ACCENT_EDGE": "#B84C00",
    "ACCENT_TEXT": "#B34700",  # orange that stays readable as text on plates
    "ACCENT_ON": "#111113",  # labels printed on orange keys
    "ACCENT_SOFT": "#FFE8D6",
    "ACCENT_SOFT2": "#FFC59A",
    # States (text colours, then their soft backgrounds and lines)
    "OK": "#18794A",
    "OK_BG": "#E3F4EA",
    "OK_LINE": "#A9DDBE",
    "WARN": "#8F5300",
    "WARN_BG": "#FFF1D6",
    "WARN_LINE": "#F2CF8C",
    "ERR": "#B3261E",
    "ERR_BG": "#FDE7E5",
    "ERR_LINE": "#F4B5AF",
    # LEDs (lit colours are the same in both themes)
    "LED_OK": "#32D074",
    "LED_WARN": "#FFB020",
    "LED_ERR": "#FF453A",
    "LED_OFF": "#8D8D8A",
    # Interaction
    "HOVER": "#EAEAE7",
    "TRACK": "#CFCFCB",
    "NEUTRAL_BG": "#E7E7E4",
    "BTN_TOP": "#FBFBFA",
    "BTN_BOTTOM": "#E4E4E1",
    "BTN_EDGE": "#ADADAA",
    "BTN_SHADOW": "#8E8E8B",  # the key's lower edge: its travel
    "BTN_PRESSED_TOP": "#D9D9D5",
    "BTN_PRESSED_BOTTOM": "#E8E8E5",
    "TOOLTIP_BG": "#242426",
    "TOOLTIP_TEXT": "#F2F2EF",
    "DIM": "#0E1116",  # tutorial veil (drawn with transparency)
    # Graphite control strip (the sidebar is dark in both themes)
    "SIDEBAR": "#242426",
    "SIDE_TEXT": "#DCDCD8",
    "SIDE_MUTED": "#8F8F8B",
    "SIDE_LINE": "#343437",
    "SIDE_HOVER": "#2E2E31",
    "SIDE_ACTIVE": "#1A1A1C",
}

DARK: dict[str, str] = {
    "BG": "#18181A",
    "SURFACE": "#252527",
    "SURFACE_LOW": "#212123",
    "SURFACE2": "#1D1D1F",
    "WELL": "#121214",
    "WELL_SHADE": "#000000",
    "LINE": "#343437",
    "LINE2": "#48484C",
    "LINE_HI": "#3B3B3E",
    "TEXT": "#EDEDEA",
    "TEXT2": "#D4D4D0",
    "SUB": "#ABABA7",
    "MUTED": "#8E8E8A",
    "DISABLED": "#5E5E5B",
    "ACCENT": "#FF6A00",
    "ACCENT2": "#FF852E",
    "ACCENT_HOVER": "#FF7A1A",
    "ACCENT_PRESSED": "#E85F00",
    "ACCENT_EDGE": "#A84300",
    "ACCENT_TEXT": "#FF8F3F",
    "ACCENT_ON": "#111113",
    "ACCENT_SOFT": "#3B2414",
    "ACCENT_SOFT2": "#6E3A12",
    "OK": "#4ADE8A",
    "OK_BG": "#163021",
    "OK_LINE": "#23513A",
    "WARN": "#FFB547",
    "WARN_BG": "#33270E",
    "WARN_LINE": "#5C4515",
    "ERR": "#FF7A71",
    "ERR_BG": "#3A1917",
    "ERR_LINE": "#6A2A25",
    "LED_OK": "#32D074",
    "LED_WARN": "#FFB020",
    "LED_ERR": "#FF453A",
    "LED_OFF": "#4A4A4D",
    "HOVER": "#2C2C2F",
    "TRACK": "#111113",
    "NEUTRAL_BG": "#2B2B2E",
    "BTN_TOP": "#38383B",
    "BTN_BOTTOM": "#2A2A2D",
    "BTN_EDGE": "#121214",
    "BTN_SHADOW": "#060607",
    "BTN_PRESSED_TOP": "#222224",
    "BTN_PRESSED_BOTTOM": "#2D2D30",
    "TOOLTIP_BG": "#F0F0ED",
    "TOOLTIP_TEXT": "#111113",
    "DIM": "#000000",
    "SIDEBAR": "#111113",
    "SIDE_TEXT": "#D4D4D0",
    "SIDE_MUTED": "#7E7E7A",
    "SIDE_LINE": "#26262A",
    "SIDE_HOVER": "#1D1D20",
    "SIDE_ACTIVE": "#070708",
}

THEMES = {"light": LIGHT, "dark": DARK}
THEME = resolve_theme()
IS_DARK = THEME == "dark"
_T = THEMES[THEME]

# ── Canvas and plates ─────────────────────────────────────────────────────────
BG = _T["BG"]
SURFACE = _T["SURFACE"]
SURFACE_LOW = _T["SURFACE_LOW"]
SURFACE2 = _T["SURFACE2"]
WELL = _T["WELL"]
WELL_SHADE = _T["WELL_SHADE"]
CARD = SURFACE
BG2 = SURFACE

# ── Lines ─────────────────────────────────────────────────────────────────────
LINE = _T["LINE"]
LINE2 = _T["LINE2"]
LINE_HI = _T["LINE_HI"]
BORDER = LINE2

# ── Text ──────────────────────────────────────────────────────────────────────
TEXT = _T["TEXT"]
TEXT2 = _T["TEXT2"]
SUB = _T["SUB"]
MUTED = _T["MUTED"]
DISABLED = _T["DISABLED"]

# ── Signal orange ─────────────────────────────────────────────────────────────
ACCENT = _T["ACCENT"]
ACCENT2 = _T["ACCENT2"]
ACCENT_HOVER = _T["ACCENT_HOVER"]
ACCENT_PRESSED = _T["ACCENT_PRESSED"]
ACCENT_EDGE = _T["ACCENT_EDGE"]
ACCENT_TEXT = _T["ACCENT_TEXT"]
ACCENT_ON = _T["ACCENT_ON"]
ACCENT_SOFT = _T["ACCENT_SOFT"]
ACCENT_SOFT2 = _T["ACCENT_SOFT2"]
ACCENT_SELECTION = ACCENT

# ── States ────────────────────────────────────────────────────────────────────
OK = _T["OK"]
OK_BG = _T["OK_BG"]
OK_LINE = _T["OK_LINE"]
WARN = _T["WARN"]
WARN_BG = _T["WARN_BG"]
WARN_LINE = _T["WARN_LINE"]
ERR = _T["ERR"]
ERR_BG = _T["ERR_BG"]
ERR_LINE = _T["ERR_LINE"]

LED_OK = _T["LED_OK"]
LED_WARN = _T["LED_WARN"]
LED_ERR = _T["LED_ERR"]
LED_OFF = _T["LED_OFF"]

# ── Interaction ───────────────────────────────────────────────────────────────
HOVER = _T["HOVER"]
HBORDER = ACCENT
TRACK = _T["TRACK"]
NEUTRAL_BG = _T["NEUTRAL_BG"]
BTN_TOP = _T["BTN_TOP"]
BTN_BOTTOM = _T["BTN_BOTTOM"]
BTN_EDGE = _T["BTN_EDGE"]
BTN_SHADOW = _T["BTN_SHADOW"]
BTN_PRESSED_TOP = _T["BTN_PRESSED_TOP"]
BTN_PRESSED_BOTTOM = _T["BTN_PRESSED_BOTTOM"]
TOOLTIP_BG = _T["TOOLTIP_BG"]
TOOLTIP_TEXT = _T["TOOLTIP_TEXT"]
DIM = _T["DIM"]

# ── Graphite control strip ────────────────────────────────────────────────────
SIDEBAR = _T["SIDEBAR"]
SIDE_TEXT = _T["SIDE_TEXT"]
SIDE_MUTED = _T["SIDE_MUTED"]
SIDE_LINE = _T["SIDE_LINE"]
SIDE_HOVER = _T["SIDE_HOVER"]
SIDE_ACTIVE = _T["SIDE_ACTIVE"]

# ── Typography ────────────────────────────────────────────────────────────────
# The first installed family wins: Windows, macOS, then Linux.
FONT = (
    "'Segoe UI Variable Text', 'Segoe UI', '-apple-system', 'SF Pro Text', "
    "'Helvetica Neue', 'Inter', 'Ubuntu', 'Cantarell', 'Noto Sans', Arial, sans-serif"
)
FONT_FAMILIES = [
    "Segoe UI Variable Text",
    "Segoe UI",
    ".AppleSystemUIFont",
    "SF Pro Text",
    "Helvetica Neue",
    "Inter",
    "Ubuntu",
    "Cantarell",
    "Noto Sans",
    "Arial",
]
# Figures of instruments: tabular digits, then the bundled seven-segment font.
MONO_FAMILIES = [
    "Cascadia Mono",
    "Consolas",
    "SF Mono",
    "Menlo",
    "JetBrains Mono",
    "DejaVu Sans Mono",
    "Liberation Mono",
    "monospace",
]
SEGMENT_FAMILY = "DSEG7 Modern"  # bundled in app/ui/assets/fonts (SIL OFL 1.1)
RADIUS = 4

# ── Former names (Windows 98 theme), now mapped to the new colours ────────────
WIN98_SILVER = BG
WIN98_WHITE = SURFACE
WIN98_GRAY = LINE2
WIN98_DARK = MUTED
WIN98_BLACK = TEXT
WIN98_NAVY = ACCENT
WIN98_TEAL = BG
WIN98_TITLE1 = ACCENT
WIN98_TITLE2 = ACCENT2
BEVEL_LIGHT = SURFACE
BEVEL_SHADOW = LINE2
BEVEL_INSET_LIGHT = LINE2
BEVEL_INSET_SHADOW = SURFACE
TITLE_TEXT = ACCENT_ON

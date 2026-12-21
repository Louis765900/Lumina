"""
Lumina — colours of the interface.

One light, neutral theme: white surfaces on a soft grey canvas, a single blue
taken from the logo, thin grey lines and small corner radii. Every screen
imports its colours from here, for example:

    from app.ui.palette import ACCENT as _ACCENT, LINE as _LINE

The WIN98_* names are kept as aliases so older imports still work; they now
point to the new theme.
"""

# ── Canvas and surfaces ───────────────────────────────────────────────────────
BG       = "#F5F6F8"   # window canvas behind the cards
SIDEBAR  = "#EEF0F3"   # navigation column
SURFACE  = "#FFFFFF"   # cards, inputs, tables
SURFACE2 = "#F9FAFB"   # subtle fill inside a card (headers, rows)
CARD     = SURFACE
BG2      = SURFACE

# ── Lines ─────────────────────────────────────────────────────────────────────
LINE     = "#E3E6EB"   # card borders and separators
LINE2    = "#D0D5DD"   # input and button borders
BORDER   = LINE2

# ── Text ──────────────────────────────────────────────────────────────────────
TEXT  = "#161B22"
TEXT2 = "#344054"
SUB   = "#475467"
MUTED = "#6B7480"

# ── Accent (the blue of the logo) ─────────────────────────────────────────────
ACCENT           = "#1E66B5"
ACCENT2          = "#2B7BD0"
ACCENT_HOVER     = "#17528F"
ACCENT_SOFT      = "#EAF2FB"   # selected item background
ACCENT_SOFT2     = "#D6E6F7"   # selected item border
ACCENT_SELECTION = ACCENT

# ── Status ────────────────────────────────────────────────────────────────────
OK      = "#15803D"
OK_BG   = "#ECF8F0"
WARN    = "#B45309"
WARN_BG = "#FFF6E5"
ERR     = "#B42318"
ERR_BG  = "#FEF1F0"

# ── Interaction ───────────────────────────────────────────────────────────────
HOVER   = "#F2F4F7"
HBORDER = ACCENT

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
RADIUS = 6

# ── Former names (Windows 98 theme), now mapped to the new colours ────────────
WIN98_SILVER = BG
WIN98_WHITE  = SURFACE
WIN98_GRAY   = LINE2
WIN98_DARK   = MUTED
WIN98_BLACK  = TEXT
WIN98_NAVY   = ACCENT
WIN98_TEAL   = BG
WIN98_TITLE1 = ACCENT
WIN98_TITLE2 = ACCENT2
BEVEL_LIGHT        = SURFACE
BEVEL_SHADOW       = LINE2
BEVEL_INSET_LIGHT  = LINE2
BEVEL_INSET_SHADOW = SURFACE
TITLE_TEXT = "#FFFFFF"

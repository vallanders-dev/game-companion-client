"""client/gui/tokens.py — the one place a shared colour is written (0.3.0 groundwork, 2026-12-23).

Before this file the same value was typed again in each view that needed it (the chat's panel
colour in four files, the coral in three, the hairline's alpha in three). "One element, one look,
everywhere" (the owner's 0.3.0 direction, 2026-12-23; docs/plans/0.3.0_redesign.md) needs one
source first: a view that wants a shared colour imports it from here, under its own local name
if it has one.

Plain values only, no Qt import: any module may import this one, and a test can read it without
a QApplication. `widgets.py` still exports the same names, so nothing that imports from it changes.

What is NOT here yet, on purpose: the colours only one view uses (the in-game pane's plates, the
shadow head's body, the pixel sky), the overlay's `theme.py`, and the literals typed inside paint
code. They move here as each view is restyled. `shadow.py` keeps its own coral, magenta and blue
for good: tools/clips loads that file by path beside an older checkout of `client`, so it must
import nothing of ours.
"""
from __future__ import annotations

# -- surfaces, darkest first ---------------------------------------------------------------
BAR = "#0C0E12"         # the title bar
CHAT_BG = "#0E0F13"     # behind the chat
BG = "#111318"          # the window
PANEL = "#16181E"       # a panel on the chat: cards, the input box, a settings card
CARD = "#1A1D24"        # a card on the window; a panel under the mouse
CONTROL = "#2A2E38"     # buttons, fields, the player's bubble
MARK_DISC = "#14161C"   # Ombri's mark, the run pill's ink

# -- text ----------------------------------------------------------------------------------
TEXT = "#E7E9ED"
TEXT_2 = "#A3A8B3"
TEXT_3 = "#8A919E"
CHIP_TEXT = "#C9CDD4"

# -- the palette: coral, blue, magenta (the shadow head's neon, 2026-11-19) -----------------
CORAL = "#FF6B4A"       # the accent: speaking, the primary action, what is chosen
ALERT = CORAL           # failed, an error, offline, a thumb down: never the theme's colour
ACCENT = CORAL          # the theme's colour: a bar's fill, the main button. A theme changes this one name
BLUE = "#5B7CFF"        # listening, connected
WALL = BLUE             # what a bar can never reach (the volume's last 20%): set against the accent, a theme changes it too
ACCENT_INK = "#14161C"  # words on the accent (the main button). ACCENT, WALL, ACCENT_INK and BASE are written by client/gui/themes.apply:
BASE = BG               # the window behind the cards. Read them when used (tokens.ACCENT), never keep them from import time
MAGENTA = "#E25DD0"     # thinking
GRAD = ("#FF8A5C", CORAL, "#E2503A")       # the site's --grad
CREAM = "#F3E9D7"       # markers on dark (the volume grid)
RUN_PILL = TEXT         # the plan card's "Salvar"
KEEP_BLUE = "#2F6BFF"   # the plan card's "Manter"

# -- hairlines: white at a low alpha ---------------------------------------------------------
HAIRLINE = "rgba(255,255,255,0.07)"      # for style sheets
HAIRLINE_HI = "rgba(255,255,255,0.13)"   # under the mouse
HAIR_ALPHA = 18          # the same two for paint code: QColor(255, 255, 255, HAIR_ALPHA)
HAIR_HOVER_ALPHA = 34

# -- spacing and radii (painting.md §0): one scale, nothing off it -----------------------------
S1, S2, S3, S4, S5, S6 = 4, 8, 12, 16, 24, 32
R_SM, R_MD, R_LG, R_PILL = 8, 12, 16, 999

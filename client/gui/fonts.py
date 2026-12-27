"""gui/fonts.py — the bundled app font, loaded via QFontDatabase.

PROPOSED 2026-12-25 (Harry, on a picture of the real window in four fonts; it goes back on the owner's choice
of 2026-11-23 below, so the PR asks them): the whole app is Inter, and the chat's text is 15 px (it was 14).
Why: over a theme's glass panel Istok Web's thin, widely spaced letters were the hardest of the four to read;
Inter has a fuller stroke, a tall x-height and four real weights (Istok Web has no semibold: 600 drew as Bold).
OFL, gui/assets/fonts/Inter/OFL.txt, from rsms/inter. The four files are static instances (opsz 14) of
InterVariable.ttf subset to Latin, made once by tools/make_inter_font.py (needs fonttools, not a dependency
of the app); a character outside the subset is drawn by the system's font. No italic file: Qt slants it.
Going back is one line: HEADING_FAMILY / BODY_FAMILY = "Istok Web" (still bundled).

Since 2026-11-23 the whole app is Istok Web (owner: "a better font family across
the app", a free Frutiger-style humanist sans; OFL, gui/assets/fonts/IstokWeb/
OFL.txt, from google/fonts). It ships Regular and Bold only (+ italics): a
semibold request renders as Bold. The earlier pair below stays bundled, one line
away (HEADING_FAMILY / BODY_FAMILY):

Both are Google Fonts under the OFL (see gui/assets/fonts/*/OFL.txt).
Chakra Petch (headings) ships static weight files upstream. Noto Sans (body
since 2026-09-29, chosen for being the closest free match to Discord's look -
Discord's own font stack falls back to it; it replaced Manrope) ships only as
a variable font (`NotoSans[wdth,wght].ttf`, google/fonts), so the 400/500/
600/700 static instances here were generated once with `fonttools
varLib.instancer` and subset to Latin (pt/en) plus common punctuation -
~80 KB each instead of 2 MB - a build-time step, not a runtime dependency
(fonttools is not in requirements.txt).

If any file fails to load (missing, corrupt, wrong path), heading_font()
and body_font() silently fall back to FALLBACK_FAMILY instead of leaving
a blank/broken font — verified by pointing FONT_FILES at nonexistent
paths and confirming QFontDatabase.addApplicationFont() returns -1 and
these two functions fall back correctly (see this session's report).
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtGui import QFont, QFontDatabase

_FONT_DIR = Path(__file__).parent / "assets" / "fonts"

FONT_FILES = [
    _FONT_DIR / "Inter" / "Inter-Regular.ttf",
    _FONT_DIR / "Inter" / "Inter-Medium.ttf",
    _FONT_DIR / "Inter" / "Inter-SemiBold.ttf",
    _FONT_DIR / "Inter" / "Inter-Bold.ttf",
    _FONT_DIR / "IstokWeb" / "IstokWeb-Regular.ttf",
    _FONT_DIR / "IstokWeb" / "IstokWeb-Bold.ttf",
    _FONT_DIR / "IstokWeb" / "IstokWeb-Italic.ttf",
    _FONT_DIR / "IstokWeb" / "IstokWeb-BoldItalic.ttf",
    _FONT_DIR / "ChakraPetch" / "ChakraPetch-SemiBold.ttf",
    _FONT_DIR / "ChakraPetch" / "ChakraPetch-Bold.ttf",
    _FONT_DIR / "NotoSans" / "NotoSans-Regular.ttf",
    _FONT_DIR / "NotoSans" / "NotoSans-Medium.ttf",
    _FONT_DIR / "NotoSans" / "NotoSans-SemiBold.ttf",
    _FONT_DIR / "NotoSans" / "NotoSans-Bold.ttf",
]

HEADING_FAMILY = "Inter"  # "Istok Web" from 2026-11-23, "Chakra Petch" up to 0.1.24
BODY_FAMILY = "Inter"  # "Istok Web" from 2026-11-23, "Noto Sans" up to 0.1.24
CHAT_PX = 15   # the conversation's text: questions and answers (14 until 2026-12-25)
FALLBACK_FAMILY = "Segoe UI"

_loaded = False
_load_ok = False


def ensure_fonts_loaded() -> bool:
    """Registers the bundled fonts with QFontDatabase. Idempotent, safe to
    call more than once (e.g. from both overlay.py and demo.py)."""
    global _loaded, _load_ok
    if _loaded:
        return _load_ok
    _loaded = True
    ok = True
    for path in FONT_FILES:
        font_id = QFontDatabase.addApplicationFont(str(path))
        if font_id == -1:
            ok = False
    _load_ok = ok
    return ok


def heading_font(weight: QFont.Weight, size: float, tracking_percent: int | None = None) -> QFont:
    """HEADING_FAMILY (state labels, section captions, uppercase text)."""
    family = HEADING_FAMILY if _load_ok else FALLBACK_FAMILY
    font = QFont(family)
    font.setPointSizeF(size)
    font.setWeight(weight)
    if tracking_percent is not None:
        font.setLetterSpacing(QFont.SpacingType.PercentageSpacing, float(tracking_percent))
    return font


def body_font(weight: QFont.Weight, size: float, italic: bool = False) -> QFont:
    """BODY_FAMILY (body text, labels, buttons)."""
    family = BODY_FAMILY if _load_ok else FALLBACK_FAMILY
    font = QFont(family)
    font.setPointSizeF(size)
    font.setWeight(weight)
    font.setItalic(italic)
    return font

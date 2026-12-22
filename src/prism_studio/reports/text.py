"""Set text in any script. ReportLab alone would print Arabic backwards and Chinese as empty boxes."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

import arabic_reshaper
from bidi.algorithm import get_display
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Flowable, Paragraph

WIDE = "PrismWide"  # Latin, Greek, Cyrillic, Hebrew, Arabic and symbols
pdfmetrics.registerFont(TTFont(WIDE, str(Path(__file__).parent / "fonts" / "DejaVuSans.ttf")))

RTL = re.compile("[\u0590-\u08ff\ufb1d-\ufdff\ufe70-\ufefc]")
KANA, HANGUL = re.compile("[\u3040-\u30ff]"), re.compile("[\u1100-\u11ff\uac00-\ud7af]")
HAN = re.compile("[\u2e80-\u2fdf\u3000-\u303f\u3400-\u9fff\uf900-\ufaff\uff00-\uffef]")


def _font_for(text: str, preferred: str) -> str:
    try:
        text.encode("cp1252")
        return preferred
    except UnicodeEncodeError:
        pass
    # PDF viewers carry these East Asian fonts, so they need no embedding.
    for pattern, name in ((KANA, "HeiseiKakuGo-W5"), (HANGUL, "HYGothic-Medium"), (HAN, "STSong-Light")):
        if pattern.search(text):
            if name not in pdfmetrics.getRegisteredFontNames():
                pdfmetrics.registerFont(UnicodeCIDFont(name))
            return name
    return WIDE


class RightToLeft(Flowable):
    """A paragraph with Arabic or Hebrew: letters joined, wrapped in reading order, then each line reordered."""

    def __init__(self, text: str, style: ParagraphStyle) -> None:
        super().__init__()
        self._style = style
        self._logical = [arabic_reshaper.reshape(part) for part in text.split("\n")]
        first = next((letter for letter in text if letter.isalpha()), "")
        self._right = bool(RTL.match(first))
        self._lines: list[str] = []

    def _measure(self, text: str) -> float:
        return float(pdfmetrics.stringWidth(text, WIDE, self._style.fontSize))

    def _break(self, word: str, width: float) -> list[str]:
        pieces, piece = [], ""
        for letter in word:
            if piece and self._measure(piece + letter) > width:
                pieces.append(piece)
                piece = ""
            piece += letter
        return [*pieces, piece]

    def wrap(self, width: float, _height: float) -> tuple[float, float]:
        self._lines = []
        for part in self._logical:
            line = ""
            for word in part.split():
                longer = f"{line} {word}".strip()
                if self._measure(longer) <= width:
                    line = longer
                    continue
                if line:
                    self._lines.append(line)
                *full, line = self._break(word, width)
                self._lines += full
            self._lines.append(line)
        self.width, self.height = width, len(self._lines) * self._style.leading + self._style.spaceAfter
        return width, self.height

    def draw(self) -> None:
        canvas: Any = self.canv
        canvas.setFont(WIDE, self._style.fontSize)
        canvas.setFillColor(self._style.textColor)
        baseline = self.height - self._style.fontSize
        for number, line in enumerate(self._lines):
            shown = get_display(line, base_dir="R" if self._right else "L")
            y = baseline - number * self._style.leading
            if self._right:
                canvas.drawRightString(self.width, y, shown)
            else:
                canvas.drawString(0, y, shown)


def paragraph(value: object, style: ParagraphStyle, color: Any = None) -> Flowable:
    text = str(value)
    font = _font_for(text, style.fontName)
    if font != style.fontName or color:
        wrap = "CJK" if HAN.search(text) or KANA.search(text) else None
        style = ParagraphStyle(
            "v", parent=style, fontName=font, textColor=color or style.textColor, wordWrap=wrap or style.wordWrap
        )
    if RTL.search(text):
        return RightToLeft(text, style)
    return Paragraph(escape(text).replace("\n", "<br/>"), style)

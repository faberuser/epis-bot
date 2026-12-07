"""Draw a verification question as a picture.

A picture can't be copied as text, so pasting a question into a chatbot takes
an extra step, and some chatbots limit how many pictures they read. The noise
(a faint pattern, lines and slightly uneven text) is light enough for people
and makes automatic text reading a little harder.
"""

import io
import os
import random
import re
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFont

WIDTH = 900
PADDING = 36
SIZE = 26
LINE_GAP = 10
QUOTE_INDENT = 26

# A Docker image gets DejaVu from fonts-dejavu-core; Windows and macOS have their own.
FONTS = {
    "regular": [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "C:/Windows/Fonts/segoeui.ttf",
        "C:/Windows/Fonts/arial.ttf",
        "/System/Library/Fonts/Supplemental/Arial.ttf",
    ],
    "bold": [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "C:/Windows/Fonts/segoeuib.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    ],
}


@lru_cache(maxsize=4)
def font(weight: str, size: int = SIZE) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    # Without FreeType, load_default gives Pillow's basic bitmap font; callers
    # only measure (getlength) and draw text, which both kinds do.
    override = os.getenv("VERIFY_FONT_BOLD" if weight == "bold" else "VERIFY_FONT", "").strip()
    for path in ([override] if override else []) + FONTS[weight]:
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default(size)


def plain(text: str) -> str:
    """Discord markdown the picture shows without its marks."""
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"(?<!\w)[*_](.+?)[*_](?!\w)", r"\1", text)
    return text.replace("`", "")


def _wrap(text: str, face, width: int) -> list[str]:
    lines, line = [], ""
    for word in text.split():
        trial = f"{line} {word}".strip()
        if line and face.getlength(trial) > width:
            lines.append(line)
            line = word
        else:
            line = trial
    return lines + [line] if line else lines or [""]


def _blocks(question: str, choices: tuple[str, ...], letters: str):
    """(kind, text) to draw: "text", "bold", "quote", "choice" or "gap"."""
    for raw in question.split("\n"):
        line = raw.strip()
        if not line:
            yield "gap", ""
        elif line.startswith(">"):
            yield "quote", plain(line.lstrip("> ").strip())
        elif line.startswith("**") and line.endswith("**"):
            yield "bold", plain(line)
        else:
            yield "text", plain(line)
    if choices:
        yield "gap", ""
        for letter, choice in zip(letters, choices):
            yield "choice", f"{letter}.  {plain(choice)}"


def render(question: str, choices: tuple[str, ...] = (), letters: str = "ABCDE", rng=None) -> bytes:
    """A PNG of the question and its lettered choices."""
    rng = rng or random.Random()
    regular, bold = font("regular"), font("bold")
    inner = WIDTH - 2 * PADDING
    height = SIZE + LINE_GAP
    rows = []  # (x, face, colour, text, kind, first line of its block)
    ink, quote_ink, bar_ink = (32, 34, 40), (60, 66, 80), (150, 160, 180)
    for kind, text in _blocks(question, choices, letters):
        if kind == "gap":
            rows.append(None)
            continue
        face = bold if kind == "bold" else regular
        indent = QUOTE_INDENT if kind == "quote" else 0
        wrapped = _wrap(text, face, inner - indent - (40 if kind == "choice" else 0))
        for number, part in enumerate(wrapped):
            x = PADDING + indent + (40 if kind == "choice" and number else 0)
            rows.append((x, face, quote_ink if kind == "quote" else ink, part, kind, number == 0))
    total = PADDING * 2 + sum(height if row else height // 2 for row in rows)

    shade = rng.randint(236, 248)
    image = Image.new("RGB", (WIDTH, total), (shade, shade + rng.randint(-4, 4), shade + rng.randint(-2, 6)))
    draw = ImageDraw.Draw(image)
    # Faint noise behind the text.
    for _ in range(WIDTH * total // 900):
        x, y = rng.randrange(WIDTH), rng.randrange(total)
        tone = shade - rng.randint(10, 35)
        draw.point((x, y), fill=(tone, tone, tone))
    for _ in range(6):
        tone = shade - rng.randint(12, 25)
        draw.line(
            [(rng.randrange(WIDTH), rng.randrange(total)), (rng.randrange(WIDTH), rng.randrange(total))],
            fill=(tone, tone + 4, tone + 8),
            width=1,
        )

    y = PADDING
    for row in rows:
        if row is None:
            y += height // 2
            continue
        x, face, colour, text, kind, first = row
        if kind == "quote":
            draw.rectangle([PADDING, y - 3, PADDING + 4, y + height - 3], fill=bar_ink)
        if kind == "choice" and first:
            # The letter in bold, its text after it.
            letter, rest = text.split(".", 1)
            draw.text((x, y), letter + ".", font=bold, fill=colour)
            x += 40
            text = rest.strip()
        jitter = rng.randint(-1, 1)
        draw.text((x + rng.randint(0, 2), y + jitter), text, font=face, fill=colour)
        y += height
    output = io.BytesIO()
    image.save(output, "PNG", optimize=True)
    return output.getvalue()

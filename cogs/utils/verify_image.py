"""Draw a verification question as a picture.

A picture can't be copied as text, so pasting a question into a chatbot takes
an extra step, and some chatbots limit how many pictures they read. The noise
(a faint pattern, lines and slightly uneven text) is light enough for people
and makes automatic text reading a little harder.

render_window makes an animated GIF instead: the question shows a few words at
a time, in reading order, and repeats, so a screenshot catches only those few
words. Its first frame, shown for a moment too short to notice, has no words at
all, only a note to hover over or tap the picture: Discord shows that frame
whenever a GIF isn't playing, and Copy Image, link previews and most chatbots
given the GIF take only that frame.
"""

import io
import math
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

# Small differences between letters, which throw off text recognition (the kind
# phones and "copy text from image" tools use) far more than they bother people.
VARY_BASELINE = 2.0  # pixels each letter may sit above or below the line
VARY_SPACING = (-0.9, 0.9)  # pixels added between letters (even, so words keep their spaces)
VARY_SIZE = 2  # point sizes a letter may be bigger or smaller
VARY_ANGLE = 5.0  # degrees a letter may lean either way
HATCH_GAP = (7, 13)  # pixels between the background's fine lines
WAVES = 4  # thin wavy lines drawn across the text

# The reading window.
WINDOW_WORDS = 4  # words shown at once
WORD_MS = 320  # how long the window stays on each word
END_MS = 900  # pause on the last words before it starts again
FIRST_MS = 20  # the wordless first frame: too short for people to notice
BANNER_HEIGHT = 36
BANNER_TEXT = "Not moving? Hover over or tap the picture to play the question."
BANNER_COLOUR = (88, 101, 242)
INK = (32, 34, 40)
QUOTE_INK = (60, 66, 80)
BAR_INK = (150, 160, 180)
PLACEHOLDER = (212, 215, 224)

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


@lru_cache(maxsize=16)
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


def _layout(question, choices, letters, regular, bold, width, padding, size, gap):
    """Rows to draw, (x, face, kind, text, first line of its block) or None for a gap, and the height."""
    inner = width - 2 * padding
    indent_quote = round(QUOTE_INDENT * size / SIZE)
    indent_choice = round(40 * size / SIZE)
    rows = []
    for kind, text in _blocks(question, choices, letters):
        if kind == "gap":
            rows.append(None)
            continue
        face = bold if kind == "bold" else regular
        indent = indent_quote if kind == "quote" else 0
        wrapped = _wrap(text, face, inner - indent - (indent_choice if kind == "choice" else 0))
        for number, part in enumerate(wrapped):
            x = padding + indent + (indent_choice if kind == "choice" and number else 0)
            rows.append((x, face, kind, part, number == 0))
    line = size + gap
    total = padding * 2 + sum(line if row else line // 2 for row in rows)
    return rows, total


def _draw_text(image, draw, x, y, text, face, weight, colour, rng):
    """Draw text a letter at a time, each slightly moved, resized and tilted."""
    drift = 0.0
    for index, char in enumerate(text):
        drift += rng.uniform(*VARY_SPACING)
        if char.isspace():
            continue
        size = SIZE + rng.randint(-VARY_SIZE, VARY_SIZE)
        letter = font(weight, size)
        left = x + face.getlength(text[:index]) + drift
        top = y + rng.uniform(-VARY_BASELINE, VARY_BASELINE) + (SIZE - size) * 0.8
        angle = rng.uniform(-VARY_ANGLE, VARY_ANGLE)
        if abs(angle) < 1:
            draw.text((left, top), char, font=letter, fill=colour)
            continue
        box = int(size * 1.6)
        glyph = Image.new("RGBA", (box, box), (0, 0, 0, 0))
        ImageDraw.Draw(glyph).text((box * 0.2, box * 0.1), char, font=letter, fill=(*colour, 255))
        glyph = glyph.rotate(angle, resample=Image.Resampling.BICUBIC, center=(box * 0.45, box * 0.55))
        image.paste(glyph, (round(left - box * 0.2), round(top - box * 0.1)), glyph)


def _draw_rows(image, rows, size, gap, bold, colours, rng):
    """Draw laid-out rows; colours maps "ink", "quote" and "bar" to fills."""
    draw = ImageDraw.Draw(image)
    line = size + gap
    indent_choice = round(40 * size / SIZE)
    y = PADDING
    for row in rows:
        if row is None:
            y += line // 2
            continue
        x, face, kind, text, first = row
        colour = colours["quote"] if kind == "quote" else colours["ink"]
        weight = "bold" if face is bold else "regular"
        if kind == "quote":
            bar = max(4, size // 6)
            draw.rectangle([PADDING, y - 3, PADDING + bar, y + line - 3], fill=colours["bar"])
        if kind == "choice" and first:
            # The letter in bold, its text after it.
            letter, rest = text.split(".", 1)
            _draw_text(image, draw, x, y, letter + ".", bold, "bold", colour, rng)
            x += indent_choice
            text = rest.strip()
        _draw_text(image, draw, x + rng.randint(0, 2), y, text, face, weight, colour, rng)
        y += line


def _hatch(draw, width, height, shade, rng):
    """Two crossing sets of fine, faint lines over the whole picture."""
    for _ in range(2):
        angle = rng.uniform(-0.6, 0.6)  # slope of the lines
        gap = rng.uniform(*HATCH_GAP)
        offset = -abs(angle) * width - gap
        while offset < height + abs(angle) * width:
            tone = shade - rng.randint(22, 42)
            draw.line([(0, offset), (width, offset + angle * width)], fill=(tone, tone + 2, tone + 6), width=1)
            offset += gap * rng.uniform(0.7, 1.3)


def _waves(draw, width, top, bottom, rng):
    """Thin wavy lines across the text, close to the ink's colour, crossing the letters."""
    for _ in range(WAVES):
        base = rng.uniform(top, bottom)
        amplitude, length, phase = rng.uniform(4, 14), rng.uniform(120, 320), rng.uniform(0, 6.3)
        slope = rng.uniform(-0.08, 0.08)
        tone = rng.randint(70, 120)
        points = [(x, base + slope * x + amplitude * math.sin(x / length * 6.283 + phase)) for x in range(0, width + 8, 8)]
        draw.line(points, fill=(tone, tone + 2, tone + 8), width=1)


def render(question: str, choices: tuple[str, ...] = (), letters: str = "ABCDE", rng=None) -> bytes:
    """A PNG of the question and its lettered choices."""
    rng = rng or random.Random()
    regular, bold = font("regular"), font("bold")
    rows, total = _layout(question, choices, letters, regular, bold, WIDTH, PADDING, SIZE, LINE_GAP)

    shade = rng.randint(236, 248)
    image = Image.new("RGB", (WIDTH, total), (shade, shade + rng.randint(-4, 4), shade + rng.randint(-2, 6)))
    draw = ImageDraw.Draw(image)
    # Faint noise and fine lines behind the text.
    for _ in range(WIDTH * total // 900):
        x, y = rng.randrange(WIDTH), rng.randrange(total)
        tone = shade - rng.randint(10, 35)
        draw.point((x, y), fill=(tone, tone, tone))
    _hatch(draw, WIDTH, total, shade, rng)
    colours = {"ink": INK, "quote": QUOTE_INK, "bar": BAR_INK}
    _draw_rows(image, rows, SIZE, LINE_GAP, bold, colours, rng)
    _waves(draw, WIDTH, PADDING, total - PADDING, rng)
    output = io.BytesIO()
    image.save(output, "PNG", optimize=True)
    return output.getvalue()


def _words(rows, bold, top):
    """Each word to draw, in reading order, as (x, y, text, weight, colour), and the quote bars."""
    line = SIZE + LINE_GAP
    words, bars = [], []
    y = top + PADDING
    for row in rows:
        if row is None:
            y += line // 2
            continue
        x, face, kind, text, first = row
        colour = QUOTE_INK if kind == "quote" else INK
        weight = "bold" if face is bold else "regular"
        if kind == "quote":
            bars.append((PADDING, y - 3, PADDING + max(4, SIZE // 6), y + line - 3))
        if kind == "choice" and first:
            letter, rest = text.split(".", 1)
            words.append((x, y, letter + ".", "bold", colour))
            x += 40  # as _layout indents a choice's text
            text = rest.strip()
        position = 0
        for word in text.split(" "):
            if word:
                words.append((x + face.getlength(text[:position]), y, word, weight, colour))
            position += len(word) + 1
        y += line
    return words, bars


def _draw_words(image, words, shown, seed):
    """Draw the words whose index is in shown, and a grey bar in place of the rest.

    Each word is drawn with its own seeded randomness, so it looks the same in every frame.
    """
    draw = ImageDraw.Draw(image)
    for index, (x, y, text, weight, colour) in enumerate(words):
        if index in shown:
            _draw_text(image, draw, x, y, text, font(weight), weight, colour, random.Random(seed + index))
        else:
            width = font(weight).getlength(text)
            draw.rounded_rectangle([x, y + SIZE * 0.45, x + width, y + SIZE * 0.75], 4, fill=PLACEHOLDER)


def _background(height, shade, seed):
    image = Image.new("RGB", (WIDTH, height), (shade, shade + 1, shade + 4))
    _hatch(ImageDraw.Draw(image), WIDTH, height, shade, random.Random(seed))
    return image


def _banner(image):
    draw = ImageDraw.Draw(image)
    draw.rectangle([0, 0, WIDTH, BANNER_HEIGHT - 4], fill=BANNER_COLOUR)
    middle = (BANNER_HEIGHT - 4) / 2
    draw.polygon([(PADDING, middle - 7), (PADDING, middle + 7), (PADDING + 12, middle)], fill=(255, 255, 255))
    draw.text((PADDING + 22, middle - 11), BANNER_TEXT, font=font("bold", 18), fill=(255, 255, 255))


def render_window(question: str, choices: tuple[str, ...] = (), letters: str = "ABCDE", rng=None) -> bytes:
    """An animated GIF of the question shown a few words at a time; see the module notes."""
    rng = rng or random.Random()
    regular, bold = font("regular"), font("bold")
    rows, total = _layout(question, choices, letters, regular, bold, WIDTH, PADDING, SIZE, LINE_GAP)
    height = total + BANNER_HEIGHT
    shade, seed = rng.randint(238, 246), rng.randrange(1 << 30)
    words, bars = _words(rows, bold, BANNER_HEIGHT)
    background = _background(height, shade, seed)
    draw = ImageDraw.Draw(background)
    for bar in bars:
        draw.rectangle(bar, fill=BAR_INK)

    # The first frame: every word hidden, and the note to play the picture.
    first = background.copy()
    _draw_words(first, words, set(), seed)
    _banner(first)
    frames, durations = [first], [FIRST_MS]
    for start in range(1 - WINDOW_WORDS, len(words)):
        frame = background.copy()
        _draw_words(frame, words, set(range(start, start + WINDOW_WORDS)), seed)
        frames.append(frame)
        durations.append(WORD_MS)
    durations[-1] = END_MS

    # One palette for every frame, taken from the whole question and the banner.
    sample = Image.new("RGB", (WIDTH, height * 2))
    whole = background.copy()
    _draw_words(whole, words, set(range(len(words))), seed)
    sample.paste(whole, (0, 0))
    sample.paste(first, (0, height))
    palette = sample.quantize(colors=64)
    indexed = [frame.quantize(palette=palette, dither=Image.Dither.NONE) for frame in frames]
    output = io.BytesIO()
    indexed[0].save(output, "GIF", save_all=True, append_images=indexed[1:], duration=durations, loop=0)
    return output.getvalue()

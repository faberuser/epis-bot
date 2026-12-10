"""Draw the `verify stats` chart: where tests ended, and passes and failures over time.

The picture is 400 units wide, about the size Discord shows an embed's picture
at, and drawn at SCALE times that so it stays sharp when opened.
"""

import io
import math
from datetime import UTC, datetime

from PIL import Image, ImageDraw

from .verify_image import font

SCALE = 3
WIDTH = 400
MARGIN = 16
DAY = 86400
MAX_COLUMNS = 14

SURFACE = (25, 25, 25)
INK = (239, 239, 239)
MUTED = (156, 156, 156)
GRID = (48, 48, 48)
AXIS = (71, 71, 71)
# Blue and orange rather than green and red, which colour-blind people mix up.
PASSED = (51, 140, 237)
FAILED = (231, 102, 36)

ROW = 22  # height of each row of the first panel
BAR = 12
PLOT = 84  # height of the columns in the second panel
COLUMN = 18  # widest a column gets


def time_buckets(attempts: list[dict], start: int, now: int) -> tuple[int, list[tuple[int, int, int]]]:
    """Days per bucket, and (first day's start, passed, failed) for each, in UTC days up to today."""
    first, today = start // DAY, now // DAY
    days = max(today - first + 1, 1)
    size = next((s for s in (1, 2, 7, 14, 28) if days <= s * MAX_COLUMNS), math.ceil(days / MAX_COLUMNS))
    count = math.ceil(days / size)
    # The last bucket ends today, so only the oldest can be partly before the period.
    origin = today + 1 - count * size
    totals = [[0, 0] for _ in range(count)]
    for attempt in attempts:
        index = (attempt["started_at"] // DAY - origin) // size
        if 0 <= index < count:
            totals[index][attempt["result"] != "passed"] += 1
    return size, [((origin + i * size) * DAY, passed, failed) for i, (passed, failed) in enumerate(totals)]


def _axis_step(top: int) -> int:
    """A round step that splits 0 to top into at most three."""
    power = 1
    while True:
        for step in (power, 2 * power, 5 * power):
            if step * 3 >= top:
                return step
        power *= 10


class _Canvas:
    """Drawing in chart units; everything is scaled up here."""

    def __init__(self, height: float):
        self.image = Image.new("RGB", (WIDTH * SCALE, round(height * SCALE)), SURFACE)
        self.draw = ImageDraw.Draw(self.image)

    def text(self, x, y, text, size=11, colour=MUTED, weight="regular", anchor="lm"):
        self.draw.text((x * SCALE, y * SCALE), text, font=font(weight, size * SCALE), fill=colour, anchor=anchor)

    def box(self, left, top, right, bottom, colour, corners=(False, False, False, False), radius=4.0):
        """corners: which of top-left, top-right, bottom-right, bottom-left are rounded."""
        edges = [round(v * SCALE) for v in (left, top, right, bottom)]
        edges[2] = max(edges[2] - 1, edges[0])
        edges[3] = max(edges[3] - 1, edges[1])
        radius = min(radius * SCALE, (edges[2] - edges[0]) / 2, (edges[3] - edges[1]) / 2)
        self.draw.rounded_rectangle(edges, radius, fill=colour, corners=corners)

    def line(self, y, colour, left):
        self.box(left, y, WIDTH - MARGIN, y + 1, colour)


def _width(text: str, size: int) -> float:
    return font("regular", size * SCALE).getlength(text) / SCALE


def _outcomes(canvas: _Canvas, top: float, rows: list[tuple[str, int, bool]]):
    canvas.text(MARGIN, top + 8, "Where tests ended", 13, INK, "bold")
    left = MARGIN + max(_width(label, 11) for label, _, _ in rows) + 10
    most = max(count for _, count, _ in rows) or 1
    room = WIDTH - MARGIN - left - _width(str(most), 11) - 6
    y = top + 26
    for label, count, passed in rows:
        middle = y + ROW / 2
        canvas.text(MARGIN, middle, label)
        length = max(count / most * room, 2) if count else 0
        if count:
            canvas.box(
                left, middle - BAR / 2, left + length, middle + BAR / 2,
                PASSED if passed else FAILED, (False, True, True, False),
            )
        canvas.text(left + length + 6, middle, str(count), 11, INK)
        y += ROW
    canvas.box(left - 1, top + 26, left, y, AXIS)


def _timeline(canvas: _Canvas, top: float, size: int, buckets: list[tuple[int, int, int]]):
    title = "Tests per day" if size == 1 else f"Tests per {size} days"
    canvas.text(MARGIN, top + 8, title, 13, INK, "bold")
    right = WIDTH - MARGIN
    for label, colour in (("Failed", FAILED), ("Passed", PASSED)):
        right -= _width(label, 11)
        canvas.text(right, top + 8, label)
        right -= 12
        canvas.box(right, top + 4, right + 8, top + 12, colour, (True,) * 4, 2)
        right -= 12

    base = top + 30 + PLOT
    highest = max(passed + failed for _, passed, failed in buckets)
    step = _axis_step(highest)
    limit = step * math.ceil(highest / step)
    left = MARGIN + _width(str(limit), 10) + 8
    for value in range(0, limit + 1, step):
        y = base - value / limit * PLOT
        canvas.line(y, GRID if value else AXIS, left)
        canvas.text(left - 8, y, str(value), 10, anchor="rm")

    slot = (WIDTH - MARGIN - left) / len(buckets)
    width = min(COLUMN, slot * 0.7)
    # Label every nth column, counting back from the latest, so dates never touch.
    every = math.ceil((_width("30 Sep", 10) + 8) / slot)
    for index, (start, passed, failed) in enumerate(buckets):
        middle = left + slot * (index + 0.5)
        y = base
        for count, colour, is_top in ((passed, PASSED, not failed), (failed, FAILED, True)):
            if not count:
                continue
            height = count / limit * PLOT
            # A gap of 2 between the two parts of a column, taken from the upper one.
            bottom = y - 2 if y != base else y
            canvas.box(
                middle - width / 2, min(y - height, bottom - 1), middle + width / 2, bottom,
                colour, (is_top, is_top, False, False),
            )
            y -= height
        if (len(buckets) - 1 - index) % every == 0:
            date = datetime.fromtimestamp(start, UTC)
            canvas.text(middle, base + 11, f"{date.day} {date:%b}", 10, anchor="mm")
    note = "Days are in UTC." if size == 1 else "Each date is the first of its days, in UTC."
    canvas.text(MARGIN, base + 28, note, 10)


def render_stats(rows: list[tuple[str, int, bool]], size: int, buckets: list[tuple[int, int, int]]) -> bytes:
    """A PNG of the chart.

    rows are (label, tests, whether they passed); size and buckets come from
    time_buckets. With a single bucket there is no trend, so that panel is left out.
    """
    outcomes = 26 + ROW * len(rows)
    timeline = 30 + PLOT + 34 if len(buckets) > 1 else 0
    canvas = _Canvas(MARGIN * 2 + outcomes + (18 + timeline if timeline else 0))
    _outcomes(canvas, MARGIN, rows)
    if timeline:
        _timeline(canvas, MARGIN + outcomes + 18, size, buckets)
    output = io.BytesIO()
    canvas.image.save(output, "PNG", optimize=True)
    return output.getvalue()

"""Draws chart.svg for the README from rounds of run.py, with the median of each number.

    python benchmarks/chart.py package/files benchmarks/chart.svg benchmarks/results/chart-*.json

Needs fonttools and brotli, and the font from npm's @fontsource/dm-mono, unpacked. Text is drawn as
outlines, because GitHub shows README images without web fonts.
"""

import json
import math
import random
import sys
from pathlib import Path
from statistics import median

from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.transformPen import TransformPen
from fontTools.ttLib import TTFont

RED, BACK, WHITE, GREY, DIM = "#d13d47", "#0c0c0c", "#ececec", "#a3a3a3", "#8a8a8a"
WIDTH, HEIGHT, SIZE = 1060, 618, 14.6
BAR, THICK = 200, 11
BAYER = ((0, 8, 2, 10), (12, 4, 14, 6), (3, 11, 1, 9), (15, 7, 13, 5))
ENGINES = {"spikedb": "SpikeDB", "qdrant-edge": "Qdrant Edge", "lancedb-hnsw": "LanceDB"}


class Drawing:
    def __init__(self, fonts: Path):
        self.fonts = {w: TTFont(fonts / f"dm-mono-latin-{w}-normal.woff2") for w in (400, 500)}
        self.parts, self.words = [], []
        self.random = random.Random(7)

    def width(self, text: str, size: float = SIZE) -> float:
        font = self.fonts[400]
        return len(text) * font["hmtx"]["a"][0] * size / font["head"].unitsPerEm

    def text(self, x, y, text, fill, size=SIZE, weight=400, right=False) -> float:
        font = self.fonts[weight]
        names, glyphs = font.getBestCmap(), font.getGlyphSet()
        scale = size / font["head"].unitsPerEm
        advance = glyphs[names[ord("a")]].width * scale
        if right:
            x -= advance * len(text)
        pen = SVGPathPen(glyphs, ntos=lambda v: f"{v:.1f}".rstrip("0").rstrip("."))
        for i, letter in enumerate(text):
            glyphs[names[ord(letter)]].draw(TransformPen(pen, (scale, 0, 0, -scale, x + i * advance, y)))
        self.parts.append(f'<path fill="{fill}" d="{pen.getCommands()}"/>')
        return x + advance * len(text)

    def underline(self, x, y, width) -> None:
        steps = max(4, int(width / 9))

        def off():
            return self.random.uniform(-0.7, 0.7)

        top = [(x + width * i / steps + (off() if 0 < i < steps else 0), y + off()) for i in range(steps + 1)]
        bottom = [(x + width * i / steps, y + 2.4 + off()) for i in range(steps, -1, -1)]
        points = " ".join(f"{a:.1f},{b:.1f}" for a, b in top + bottom)
        self.parts.append(f'<polygon fill="{RED}" points="{points}"/>')

    def bar(self, x, y, width, engine, seed=0) -> None:
        width = max(2, round(width))
        if engine == 1:
            self.parts.append(f'<rect x="{x}" y="{y}" width="{width}" height="{THICK}" fill="#858585"/>')
            return
        if engine == 2:
            self.parts.append(
                f'<rect x="{x + 0.5}" y="{y + 0.5}" width="{width - 1}" height="{THICK - 1}" fill="url(#h)" stroke="#5c5c5c"/>'
            )
            return
        path = ""
        for j in range(THICK):
            start = None
            for i in range(width + 1):
                shade = 0.74 + 0.2 * math.sin(i / 17 + j / 5 + seed * 2.1) + 0.2 * math.sin(i / 9 - j / 4 + seed)
                on = i < width and shade + max(0, i - width + 7) / 10 > (BAYER[j % 4][i % 4] + 0.5) / 16
                if on and start is None:
                    start = i
                if not on and start is not None:
                    path += f"M{x + start} {y + j}h{i - start}v1h{start - i}z"
                    start = None
        self.parts.append(f'<path fill="{RED}" shape-rendering="crispEdges" d="{path}"/>')

    def panel(self, x, y, title, rows) -> None:
        end = self.text(x, y, title, WHITE)
        self.underline(x, y + 10, end - x)
        self.text(x + 484, y, "shorter is better", RED, 13, right=True)
        for n, (label, under, values, shown) in enumerate(rows):
            top = y + 34 + n * 62
            self.text(x, top + 16, label, WHITE)
            self.text(x, top + 34, under, DIM, 12)
            for i, value in enumerate(values):
                best = value == min(values)
                length = max(2, round(BAR * value / max(values)))
                self.bar(x + 196, top + i * 15, length, i, n + x)
                at = x + 196 + length + 8
                self.text(at, top + i * 15 + 10, shown(value), WHITE if best else GREY, 12.5, 500 if best else 400)
            each = ", ".join(f"{name} {shown(value)}" for name, value in zip(ENGINES.values(), values))
            self.words.append(f"{title.capitalize()}, {label.lower()}, {under}: {each}.")


def milliseconds(value: float) -> str:
    if value >= 1000:
        return f"{value / 1000:.1f} s"
    return f"{value:.{2 if value < 2 else 1 if value < 10 else 0}f} ms"


def gigabytes(value: float) -> str:
    return f"{value / 1e9:.1f} GB"


def draw(runs: list[dict], fonts: Path) -> str:
    setup = runs[0]["setup"]
    rounds = [{result["engine"]: result for result in run["results"]} for run in runs]
    drawing = Drawing(fonts)

    def row(label, under, shown, *keys):
        def number(value):
            for key in keys:
                value = value[key]
            return value

        return label, under, [median(number(found[name]) for found in rounds) for name in ENGINES], shown

    def searches(key):
        return [
            row("Vector", "nearest 10", milliseconds, "queries", "vector", key),
            row("Filtered", "1 row in 10 passes", milliseconds, "queries", "filtered", key),
            row("Hybrid", "vector, text, filter", milliseconds, "queries", "hybrid", key),
        ]

    drawing.text(28, 44, "SEARCHING A MILLION ROWS", WHITE, 16)
    at = 1032 - (3 * 34 + 2 * 24 + drawing.width("".join(ENGINES.values())))
    for i, name in enumerate(ENGINES.values()):
        drawing.bar(round(at), 34, 26, i, 2)
        at = drawing.text(at + 34, 44, name, RED if i == 0 else GREY) + 24
    drawing.panel(28, 96, "TYPICAL SEARCH", searches("p50"))
    drawing.panel(28, 358, "SLOWEST 1%", searches("p99"))
    drawing.panel(548, 96, "START", [row("First result", "after opening", milliseconds, "first_result_ms")])
    drawing.panel(
        548,
        234,
        "SPACE",
        [
            row("Memory", "while searching", gigabytes, "resident_bytes"),
            row("Disk", "after clean-up", gigabytes, "clean_disk_bytes"),
        ],
    )
    versions = [rounds[0][name]["version"] for name in ENGINES]
    drawing.text(548, 454, "White marks the best of the three.", GREY, 13)
    notes = (
        f"{setup['rows']:,} Wikipedia passages, {setup['dim']} dimensions,",
        "int8. Each engine at its cheapest setting that",
        "finds 95% of the true nearest 10, one search at a",
        f"time, median of {len(runs)} rounds on one {setup['cores']}-core cloud",
        f"machine. Qdrant Edge {versions[1]}, LanceDB {versions[2]}",
        f"(IVF-HNSW-SQ), {setup['date']}.",
    )
    for i, line in enumerate(notes):
        drawing.text(548, 478 + i * 20, line, DIM, 13)
    body = "\n".join(drawing.parts)
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {HEIGHT}" width="{WIDTH}" height="{HEIGHT}" role="img" aria-labelledby="t d">
<title id="t">SpikeDB, Qdrant Edge and LanceDB compared on search time, start, memory and disk</title>
<desc id="d">{" ".join(drawing.words)}</desc>
<defs><pattern id="h" width="6" height="6" patternUnits="userSpaceOnUse"><path d="M-1 7L7 -1M-1 1L1 -1M5 7L7 5" stroke="#6a6a6a" stroke-width=".9"/></pattern></defs>
<rect width="{WIDTH}" height="{HEIGHT}" rx="6" fill="{BACK}"/>
{body}
</svg>
"""


def main() -> None:
    fonts, out, *results = map(Path, sys.argv[1:])
    out.write_text(draw([json.loads(result.read_text()) for result in results], fonts))


if __name__ == "__main__":
    main()

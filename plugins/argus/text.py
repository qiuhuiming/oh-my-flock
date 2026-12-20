"""Fitting text into terminal cells."""
from __future__ import annotations

import os
import re
import time
import unicodedata
from pathlib import Path


def width(text: str) -> int:
    return sum(0 if unicodedata.combining(c) else 2 if unicodedata.east_asian_width(c) in "WF" else 1
               for c in text)


def clean(text: str) -> str:
    """One line without control characters. Private-use characters are the logo font."""
    return "".join(c if c.isprintable() or unicodedata.category(c) == "Co" else " " for c in text)


def plain(markdown: str) -> str:
    text = re.sub(r"\[([^\]]+)\]\([^)\s]+\)", r"\1", markdown)
    return re.sub(r"\*\*(.+?)\*\*", r"\1", text)


def clip(text: str, cols: int) -> str:
    text = clean(text)
    if width(text) <= cols:
        return text
    out, used = "", 0
    for c in text:
        used += width(c)
        if used > cols - 1:
            break
        out += c
    return out + "…"


def pad(text: str, cols: int) -> str:
    text = clip(text, cols)
    return text + " " * (cols - width(text))


def wrap(text: str, cols: int) -> list[str]:
    """Wrap by display width, at spaces where possible. Keeps the text's own line breaks."""
    lines = []
    for part in text.split("\n"):
        line = ""
        for word in clean(part).split(" "):
            if line and width(line) + 1 + width(word) > cols:
                lines.append(line)
                line = word
            else:
                line = f"{line} {word}" if line else word
            while width(line) > cols:  # a path or a run of CJK text longer than the line
                cut = next(k for k in range(1, len(line) + 1)
                           if k == len(line) or width(line[:k + 1]) > cols)
                lines.append(line[:cut])
                line = line[cut:]
        lines.append(line)
    return lines


def age(since: float) -> str:
    m = max(0, int(time.time() - since) // 60)
    return "now" if m < 1 else f"{m}m" if m < 60 else f"{m // 60}h" if m < 1440 else f"{m // 1440}d"


def span(seconds: float) -> str:
    m = max(0, int(seconds)) // 60
    return "<1m" if m < 1 else f"{m}m" if m < 60 else f"{m // 60}h{m % 60}m"


def count(n: int) -> str:
    """58.5M, 758.7k, 12k, 940"""
    for size, unit in ((1_000_000, "M"), (1000, "k")):
        if n >= size * 0.99995:  # what would round to 1000k is 1M
            return f"{n / size:.1f}".removesuffix(".0") + unit
    return str(n)


def short_dir(cwd: str, cols: int) -> str:
    """The folder with ~ for home, or only its name if that doesn't fit."""
    home = str(Path.home())
    path = "~" + cwd[len(home):] if cwd == home or cwd.startswith(home + "/") else cwd
    return path if width(path) <= cols else os.path.basename(path.rstrip("/"))

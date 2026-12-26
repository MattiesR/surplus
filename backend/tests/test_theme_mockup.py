"""docs/design/themes/index.html: the user opens it from disk, without a network, to choose a theme (T-174)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PAGE = (ROOT / "docs/design/themes/index.html").read_text(encoding="utf-8")
THEMES = ("calm", "mission", "energy")
# Text colour on background, as the mockup's CSS pairs them.
TEXT = [("ink", "bg"), ("ink", "card"), ("ink2", "bg"), ("ink2", "card"), ("on-accent", "accent")]
USAGE = ("you", "apps", "agents")


def _tokens(theme: str, mode: str) -> dict[str, str]:
    block = re.search(rf'^\[data-theme="{theme}"\]\[data-mode="{mode}"\] \{{(.*?)^\}}', PAGE, re.M | re.S)
    assert block, f"no colours for {theme} in {mode}"
    return dict(re.findall(r"--([\w-]+): (#[0-9a-f]{6});", block[1]))


def _luminance(colour: str) -> float:
    parts = [int(colour[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    r, g, b = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in parts)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contrast(a: str, b: str) -> float:
    dark, light = sorted((_luminance(a), _luminance(b)))
    return (light + 0.05) / (dark + 0.05)


def test_it_loads_nothing_from_elsewhere() -> None:
    assert re.findall(r"https?://|@import|<script[^>]+src|<img|fetch\(|localStorage", PAGE) == []
    assert re.findall(r"url\((?!data:)", PAGE) == []
    assert all(href.startswith("data:") for href in re.findall(r'href="([^"]*)"', PAGE))


@pytest.mark.parametrize("mode", ["light", "dark"])
@pytest.mark.parametrize("theme", THEMES)
def test_text_and_usage_colours_have_enough_contrast(theme: str, mode: str) -> None:
    c = _tokens(theme, mode)
    assert {p: round(r, 2) for p in TEXT if (r := _contrast(c[p[0]], c[p[1]])) < 4.5} == {}
    assert {u: round(r, 2) for u in USAGE if (r := _contrast(c[u], c["card"])) < 3} == {}


def test_usage_has_a_pattern_besides_its_colour() -> None:
    rules = {u: re.search(rf"^\.u-{u} \{{(.*)\}}$", PAGE, re.M) for u in USAGE}
    kinds = {
        u: next(k for k in ("repeating-linear", "radial", "var(") if m and k in m[1])
        for u, m in rules.items()
    }
    assert kinds == {"you": "var(", "apps": "repeating-linear", "agents": "radial"}


def test_the_fonts_come_with_their_license() -> None:
    notice = (ROOT / "docs/design/themes/FONTS.md").read_text(encoding="utf-8")
    families = {
        f.removesuffix(" Variable") for f in re.findall(r'@font-face \{ font-family: "([^"]+)"', PAGE)
    }
    assert len(families) == 4
    assert [f for f in families if f not in notice] == []
    assert "SIL OPEN FONT LICENSE Version 1.1" in notice

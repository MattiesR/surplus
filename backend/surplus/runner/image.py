"""Which Containerfile the runner image was built from (ADR 0052).

`surplus runner build` puts a hash of the Containerfile on the image as a label; `surplus doctor` compares it
with the Containerfile of this copy of Surplus. File times and the image's creation date cannot answer this: a
checkout sets new file times, and a rebuild from the cache keeps the old creation date.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

CONTAINERFILE = Path(__file__).resolve().parents[3] / "runner-image" / "Containerfile"
SOURCE_LABEL = "org.surplus.containerfile"
CUSTOM = "custom"  # built with `surplus runner build --containerfile`: nothing here to compare it with


def source_id(containerfile: Path) -> str:
    """The label value for an image built from `containerfile`."""
    if containerfile.resolve() != CONTAINERFILE:
        return CUSTOM
    return "sha256:" + hashlib.sha256(containerfile.read_bytes()).hexdigest()


def build_command(image: str, containerfile: Path) -> list[str]:
    label = f"{SOURCE_LABEL}={source_id(containerfile)}"
    folder = str(containerfile.parent)
    return ["podman", "build", "--tag", image, "--label", label, "--file", str(containerfile), folder]


def parse_label(labels_json: str) -> str | None:
    """The label's value in Podman's `{{json .Labels}}` output; None when the image has none."""
    try:
        labels = json.loads(labels_json)
    except json.JSONDecodeError:
        return None
    value = labels.get(SOURCE_LABEL) if isinstance(labels, dict) else None
    return value if isinstance(value, str) else None


def outdated(image: str, built_from: str | None, current: str) -> str | None:
    """Why `image` should be rebuilt, in words for the user; None when it is up to date."""
    if built_from in (current, CUSTOM):
        return None
    if built_from is None:
        return (
            f"image {image} may be older than its Containerfile: it does not say what it was built from "
            "(run `surplus runner build` once)"
        )
    return (
        f"image {image} is out of date: runner-image/Containerfile changed since it was built "
        "(run `surplus runner build`)"
    )

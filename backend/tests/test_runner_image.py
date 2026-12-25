"""`surplus doctor` says when the runner image is older than its Containerfile (ADR 0052)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from surplus import doctor
from surplus.cli import app
from surplus.config import Paths, Settings
from surplus.runner import image as runner_image
from surplus.runner.image import CONTAINERFILE, CUSTOM, SOURCE_LABEL, build_command, parse_label, source_id
from surplus.secrets import CLAUDE_TOKEN, write_secret

IMAGE = "localhost/surplus-runner:latest"


class FakePodman:
    """Answers the doctor's Podman calls for one image with the given labels."""

    def __init__(self, labels: dict[str, str] | None, *, exists: bool = True, inspect_rc: int = 0) -> None:
        self.labels, self.exists, self.inspect_rc = labels, exists, inspect_rc
        self.calls: list[list[str]] = []

    def __call__(self, cmd: list[str], timeout: float = 15) -> subprocess.CompletedProcess[str]:
        self.calls.append(cmd[1:])
        match cmd[1:3]:
            case ["image", "exists"]:
                return subprocess.CompletedProcess(cmd, 0 if self.exists else 1, "", "")
            case ["image", "inspect"]:
                return subprocess.CompletedProcess(
                    cmd, self.inspect_rc, json.dumps(self.labels) + "\n", "boom"
                )
            case ["network", "inspect"]:
                return subprocess.CompletedProcess(cmd, 0, "true\n", "")
        raise AssertionError(f"unexpected call: {cmd}")


def check(paths: Paths, monkeypatch: pytest.MonkeyPatch, podman: FakePodman) -> doctor.Check:
    write_secret(paths.secrets_file, CLAUDE_TOKEN, "not-a-real-token")
    monkeypatch.setattr(doctor.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(doctor, "_run", podman)
    return doctor.check_runner(paths, Settings(runner_image=IMAGE))


def test_image_from_the_current_containerfile_is_ok(paths: Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    res = check(paths, monkeypatch, FakePodman({SOURCE_LABEL: source_id(CONTAINERFILE)}))
    assert res.level is doctor.Level.OK, res.detail


def test_changed_containerfile_is_a_warning(
    paths: Paths, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    file = tmp_path / "Containerfile"
    file.write_text("FROM debian\n")
    monkeypatch.setattr(runner_image, "CONTAINERFILE", file)
    podman = FakePodman({SOURCE_LABEL: source_id(file)})
    assert check(paths, monkeypatch, podman).level is doctor.Level.OK
    file.write_text("FROM debian\nRUN apt-get install ffmpeg\n")
    res = check(paths, monkeypatch, podman)
    assert res.level is doctor.Level.WARN
    assert "out of date" in res.detail and "`surplus runner build`" in res.detail


@pytest.mark.parametrize("labels", [None, {}, {"org.surplus.role": "runner"}])
def test_image_without_a_record_may_be_old(
    paths: Paths, monkeypatch: pytest.MonkeyPatch, labels: dict[str, str] | None
) -> None:
    res = check(paths, monkeypatch, FakePodman(labels))
    assert res.level is doctor.Level.WARN
    assert "may be older" in res.detail and "`surplus runner build`" in res.detail


def test_own_containerfile_is_never_out_of_date(paths: Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    assert check(paths, monkeypatch, FakePodman({SOURCE_LABEL: CUSTOM})).level is doctor.Level.OK


def test_missing_image_is_only_reported_as_missing(paths: Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    podman = FakePodman(None, exists=False)
    res = check(paths, monkeypatch, podman)
    assert "missing" in res.detail and "older" not in res.detail
    assert not any(c[:2] == ["image", "inspect"] for c in podman.calls)


def test_failed_inspect_is_a_warning(paths: Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    res = check(paths, monkeypatch, FakePodman(None, inspect_rc=125))
    assert res.level is doctor.Level.WARN and "could not be inspected: boom" in res.detail


def test_no_containerfile_means_no_claim(
    paths: Paths, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(runner_image, "CONTAINERFILE", tmp_path / "gone")
    assert check(paths, monkeypatch, FakePodman(None)).level is doctor.Level.OK


def test_parse_label_survives_other_output() -> None:
    assert parse_label("") is None and parse_label("[]") is None and parse_label("<no value>") is None


def test_build_records_the_containerfile(tmp_path: Path) -> None:
    cmd = build_command(IMAGE, CONTAINERFILE)
    assert cmd[cmd.index("--label") + 1] == f"{SOURCE_LABEL}={source_id(CONTAINERFILE)}"
    assert cmd[-1] == str(CONTAINERFILE.parent) and source_id(CONTAINERFILE).startswith("sha256:")
    own = tmp_path / "Containerfile"
    own.write_text("FROM debian\n")
    assert f"{SOURCE_LABEL}={CUSTOM}" in build_command(IMAGE, own)


def test_runner_build_runs_that_command(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []

    def call(cmd: list[str]) -> int:
        seen.append(cmd)
        return 0

    monkeypatch.setattr(subprocess, "call", call)
    res = CliRunner().invoke(app, ["runner", "build", "--tag", IMAGE])
    assert res.exit_code == 0, res.output
    assert seen == [build_command(IMAGE, CONTAINERFILE)]

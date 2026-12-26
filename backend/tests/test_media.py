# ruff: noqa: F811 - the run fixtures (`env`) are imported from test_runner_service
"""Files handed over with a run (ADR 0056): what is kept, what is refused, and how it is served."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from fixtures.fake_runtime import init, report_block, result
from test_review import client_for  # noqa: F401 - fixture
from test_runner_service import Env, add_readings, commit_hello, env, git, git_identity, run_to_end  # noqa: F401

from surplus.db.models import RunRow
from surplus.runner import media
from surplus.runner.report import RunReport, extract_report

PNG = b"\x89PNG\r\n\x1a\n" + b"p" * 20
MP4 = b"\x00\x00\x00\x18ftypisom" + bytes(range(256)) * 8
HTML = (
    "<!doctype html><style>b{background:url(data:image/png;base64,AA)}</style>"
    '<a href="https://example.com">source</a><img src="data:image/png;base64,AA"><script>let a = 1</script>'
)
GOOD = {
    "a.png": PNG,
    "a.jpg": b"\xff\xd8\xff\xe0jfif",
    "a.webp": b"RIFF\x00\x00\x00\x00WEBPVP8 ",
    "a.gif": b"GIF89a....",
    "a.svg": b'<svg xmlns="http://www.w3.org/2000/svg"/>',
    "a.pdf": b"%PDF-1.7\n",
    "a.mp4": MP4,
    "a.webm": b"\x1a\x45\xdf\xa3....",
    "a.html": HTML.encode(),
}


@pytest.fixture
def box(tmp_path: Path) -> tuple[Path, Path]:
    source, runs = tmp_path / "handed", tmp_path / "proj/.surplus/runs"
    source.mkdir()
    runs.mkdir(parents=True)
    return source, runs


def rep(*files: str) -> RunReport:
    return RunReport.model_validate({"summary": "s", "media": [{"file": f} for f in files]})


def refusal(box: tuple[Path, Path], file: str) -> str:
    got = media.collect(*box, "r1", rep(file))
    assert got.kept == [] and got.report.media == []
    assert not (box[1] / "media/r1").exists()
    [r] = got.refused
    return r.reason


# ---------------------------------------------------------------- the report


def test_old_reports_stay_valid() -> None:
    old = extract_report(report_block()).report
    assert old is not None and old.media == [] and old.questions[0].media == []


@pytest.mark.parametrize(
    ("value", "files"),
    [
        (None, []),
        ("a.png", ["a.png"]),
        ({"file": "a.png", "caption": 3, "option": []}, ["a.png"]),
        (["a.png", {"caption": "no file"}, 7, None], ["a.png", "", "", ""]),
    ],
)
def test_a_malformed_media_list_does_not_cost_the_report(value: Any, files: list[str]) -> None:
    got = extract_report(report_block(media=value)).report
    assert got is not None and [m.file for m in got.media] == files


# ---------------------------------------------------------------- collecting


def test_keeps_every_allowed_type_and_only_listed_files(box: tuple[Path, Path]) -> None:
    source, runs = box
    for name, data in GOOD.items():
        (source / name).write_bytes(data)
    (source / "unlisted.png").write_bytes(PNG)
    got = media.collect(source, runs, "r1", rep(*GOOD))
    assert got.refused == [] and got.kept == list(GOOD)
    assert {p.name: p.read_bytes() for p in (runs / "media/r1").iterdir()} == GOOD
    assert (runs / "media/.gitignore").read_text() == "*\n"


def test_names_are_flat_safe_and_unique(box: tuple[Path, Path]) -> None:
    source, runs = box
    (source / "x y").mkdir()
    for name in ("x y/ä (1).PNG", "x-y-1.png"):
        (source / name).write_bytes(PNG)
    got = media.collect(source, runs, "r1", rep("/media/x y/ä (1).PNG", "x-y-1.png", "./x-y-1.png"))
    assert got.kept == ["x-y-1.png", "x-y-1-2.png"]
    assert [m.file for m in got.report.media] == ["x-y-1.png", "x-y-1-2.png", "x-y-1-2.png"]


def test_links_a_file_to_an_option_by_letter_or_text(box: tuple[Path, Path]) -> None:
    source, runs = box
    (source / "a.png").write_bytes(PNG)
    options = ["A yes", "B no", "Bigger"]
    named = ["A", "B no", "B", "C", None]
    q = {
        "id": "Q1",
        "text": "?",
        "options": options,
        "media": [{"file": "a.png", "option": o} for o in named],
    }
    got = media.collect(source, runs, "r1", RunReport.model_validate({"summary": "s", "questions": [q]}))
    assert [m.option for m in got.report.questions[0].media] == ["A yes", "B no", "B no", None, None]


@pytest.mark.parametrize(
    "file",
    ["/etc/passwd.png", "../secret.png", "/media/../secret.png", "sub/../../secret.png", "/mediax/a.png"],
)
def test_refuses_paths_outside_the_folder(box: tuple[Path, Path], file: str) -> None:
    (box[0].parent / "secret.png").write_bytes(PNG)
    assert "outside /media" in refusal(box, file)


def test_refuses_links_and_special_files(box: tuple[Path, Path]) -> None:
    source, _ = box
    outside = source.parent / "outside"
    outside.mkdir()
    (outside / "a.png").write_bytes(PNG)
    (source / "link.png").symlink_to(outside / "a.png")
    (source / "dir").symlink_to(outside)
    os.mkfifo(source / "pipe.png")
    (source / "folder.png").mkdir()
    assert "symlink" in refusal(box, "link.png")
    assert "symlink" in refusal(box, "dir/a.png")
    assert "not a regular file" in refusal(box, "pipe.png")  # and does not wait for a writer
    assert "not a regular file" in refusal(box, "folder.png")


@pytest.mark.parametrize(
    ("name", "data", "reason"),
    [
        ("a.exe", b"MZ", "not allowed"),
        ("a", b"x", "not allowed"),
        ("a.png", b"<script>", "not png"),
        ("a.svg", b"<html>", "not svg"),
        ("a.html", b"\xff\xfe\x00", "UTF-8"),
        ("a.html", b'<script src="https://cdn.example/x.js"></script>', "loads https://cdn.example/x.js"),
        ("a.html", b'<link rel="stylesheet" href="style.css">', "loads style.css"),
        ("a.html", b"<style>@import 'x.css';</style>", "loads x.css"),
        ("a.html", b'<p style="background:url(bg.png)">', "loads bg.png"),
    ],
)
def test_refuses_other_types_and_content(box: tuple[Path, Path], name: str, data: bytes, reason: str) -> None:
    (box[0] / name).write_bytes(data)
    assert reason in refusal(box, name)


def test_refuses_what_is_missing_or_unnamed(box: tuple[Path, Path]) -> None:
    assert "no such file" in refusal(box, "gone.png")
    assert "no file name" in refusal(box, "")
    (box[0] / "nul.png").write_bytes(PNG)
    assert refusal(box, "nul\0.png")


def test_limits_on_size_and_number(box: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    source, runs = box
    monkeypatch.setattr(media, "MAX_FILE_BYTES", 100)
    monkeypatch.setattr(media, "MAX_TOTAL_BYTES", 200)
    monkeypatch.setattr(media, "MAX_FILES", 3)
    sizes = {"big": 101, "a": 90, "b": 90, "c": 90, "d": 20, "e": 1}
    for name, size in sizes.items():
        (source / f"{name}.png").write_bytes(PNG[:8].ljust(size, b"x") if size >= 8 else PNG[:size])
    got = media.collect(source, runs, "r1", rep(*(f"{n}.png" for n in sizes)))
    assert got.kept == ["a.png", "b.png", "d.png"]
    assert [(r.file, r.reason.split(" than")[0]) for r in got.refused] == [
        ("big.png", "it is larger"),
        ("c.png", "the run's files are larger"),
        ("e.png", "a run can hand over at most 3 files"),
    ]
    assert sorted(p.name for p in (runs / "media/r1").iterdir()) == got.kept  # no partial copies


def test_never_writes_or_reads_through_a_link_in_the_project(box: tuple[Path, Path]) -> None:
    source, runs = box
    elsewhere = source.parent / "elsewhere"
    (elsewhere / "r1").mkdir(parents=True)
    (elsewhere / "r1/a.png").write_bytes(PNG)
    (source / "b.png").write_bytes(PNG)
    (runs / "media").symlink_to(elsewhere)
    got = media.collect(source, runs, "r1", rep("b.png"))
    assert got.kept == [] and "could not be copied" in got.refused[0].reason
    assert not (elsewhere / "r1/b.png").exists()
    assert media.stored_file(runs, "r1", "a.png") is None


# ---------------------------------------------------------------- a whole run, and the API


def media_agent(files: dict[str, bytes], **report: Any):  # type: ignore[no-untyped-def]
    def agent(ws: Path, argv: list[str], prompt: str, secrets: dict[str, str]) -> list[str]:
        commit_hello(ws)
        for name, data in files.items():
            (ws.parent / "media" / name).write_bytes(data)
        return [init(), result(report_block(**report))]

    return agent


QUESTION = {
    "id": "Q1",
    "text": "Which menu?",
    "options": ["A top", "B side"],
    "media": [{"file": "/media/a.png", "caption": "Menu at\nthe top", "option": "A"}],
}


async def test_a_run_hands_over_files(env: Env, client_for: Callable[[], TestClient]) -> None:
    listed = [{"file": n} for n in ("a.mp4", "a.html", "a.svg", "gone.png")]
    files = {n: GOOD[n] for n in ("a.png", "a.mp4", "a.html", "a.svg")}
    env.runtime.agents.append(media_agent(files, questions=[QUESTION], media=listed))
    run = await run_to_end(env)
    assert (run.state, run.report_source, run.commits) == ("awaiting_feedback", "agent", 1), run.error
    spec = env.runtime.specs[env.svc.container_name(run.id)]
    assert spec.media == env.svc.run_dir(run.id) / "media" and not spec.media.is_relative_to(spec.workspace)
    logged = [e["text"] for e in env.svc.log_entries(run.id)]
    assert "file not kept: gone.png: there is no such file" in logged
    assert run.report_path is not None
    md = Path(run.report_path).read_text()
    assert "- [a.png](media/r1/a.png) — Menu at the top (option: A top)" in md
    assert (Path(run.report_path).parent / "media/r1/a.png").read_bytes() == PNG
    assert "media" not in git(env.folder, "diff", "--name-only", f"main..{run.branch}")

    c = client_for()
    got = c.get(f"/api/runs/{run.id}").json()["report"]
    assert [m["file"] for m in got["media"]] == ["a.mp4", "a.html", "a.svg"]
    assert got["questions"][0]["media"] == [
        {"file": "a.png", "caption": "Menu at the top", "option": "A top"}
    ]

    [asked] = c.get("/api/inbox").json()
    assert asked["media"] == got["questions"][0]["media"]
    [waiting] = c.get("/api/review").json()["runs"]
    assert waiting["media"] == got["media"]

    url = f"/api/runs/{run.id}/media"
    png = c.get(f"{url}/a.png")
    assert png.content == PNG and png.headers["content-type"] == "image/png"
    assert png.headers["x-content-type-options"] == "nosniff"
    for name, dest, scripts in (
        ("a.html", "iframe", True),
        ("a.html", "document", False),
        ("a.html", "", False),
        ("a.svg", "iframe", False),
    ):
        res = c.get(f"{url}/{name}", headers={"Sec-Fetch-Dest": dest})
        assert res.status_code == 200 and res.content == GOOD[name]
        csp = {d.split()[0]: d.split()[1:] for d in res.headers["content-security-policy"].split("; ")}
        assert csp["sandbox"] == (["allow-scripts"] if scripts else [])
        assert csp["default-src"] == ["'none'"] and "connect-src" not in csp
        assert not any(
            "http" in v or v in ("*", "'self'") for k, vs in csp.items() if k.endswith("-src") for v in vs
        )

    part = c.get(f"{url}/a.mp4", headers={"Range": "bytes=4-7"})
    assert (part.status_code, part.content) == (206, b"ftyp")
    assert part.headers["content-range"] == f"bytes 4-7/{len(MP4)}"
    assert c.get(f"{url}/a.mp4").headers["accept-ranges"] == "bytes"
    assert c.get(f"{url}/a.mp4", headers={"Range": "bytes=99999-"}).status_code == 416

    for bad in ("gone.png", ".gitignore", "..%2F..%2F..%2Fbacklog.md", "%2Fetc%2Fpasswd"):
        assert c.get(f"{url}/{bad}").status_code == 404, bad
    assert c.get("/api/runs/99/media/a.png").status_code == 404
    c.cookies.clear()
    assert c.get(f"{url}/a.png").status_code == 401


async def test_the_dashboard_keeps_its_frames_on_its_own_address(
    client_for: Callable[[], TestClient], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "index.html").write_text("<title>Surplus</title>")
    monkeypatch.setattr("surplus.api.app.STATIC_DIR", tmp_path)
    c = client_for()
    for path in ("/", "/runs/1", "/index.html"):
        assert c.get(path).headers["content-security-policy"] == "frame-src 'self'"


async def test_a_failure_while_collecting_does_not_fail_the_run(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(media, "collect", broken)
    env.runtime.agents.append(media_agent({"a.png": PNG}, questions=[QUESTION]))
    run = await run_to_end(env)
    assert run.state == "awaiting_feedback" and run.report_json is not None
    assert json.loads(run.report_json)["questions"][0]["media"] == []
    assert any("boom" in e["text"] for e in env.svc.log_entries(run.id))


async def test_a_continuation_gets_the_files_made_so_far(env: Env) -> None:
    env.runtime.agents.append(media_agent({"a.png": PNG}))
    run = await run_to_end(env)
    with env.sm.begin() as s:
        row = s.get(RunRow, run.id)
        assert row is not None
        row.exit_reason = "max_turns"
    add_readings(env.sm, env.clock)
    env.runtime.agents.append(lambda *_: [init(), result(report_block(media=[{"file": "a.png"}]))])
    child = await env.svc.continue_run(run.id, 90)
    await env.svc._tasks[child.id]
    assert not (env.svc.run_dir(run.id) / "media").exists()
    assert (env.folder / f".surplus/runs/media/r{child.id}/a.png").read_bytes() == PNG
    await env.svc.discard(child.id)
    assert not (env.svc.run_dir(child.id) / "media").exists()  # the agent's folder; the kept copy stays
    assert (env.folder / f".surplus/runs/media/r{child.id}/a.png").exists()

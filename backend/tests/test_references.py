"""Reference files (ADR 0057): what is stored, listed, refused and served, and that git never sees them."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker
from test_projects_api import client  # noqa: F401 - fixture

from surplus.api.auth import CSRF_HEADER
from surplus.clock import FakeClock
from surplus.domain.events import EventBus
from surplus.files import MissingError, RefusedError
from surplus.projects import references as refs
from surplus.projects import repo
from surplus.projects.registry import ProjectRegistry
from surplus.projects.service import ProjectService
from surplus.projects.watcher import ProjectWatcher

PNG = b"\x89PNG\r\n\x1a\n" + b"p" * 20
MP4 = b"\x00\x00\x00\x18ftypisom" + bytes(range(256)) * 8
GOOD = {
    "a.png": (PNG, "image/png"),
    "a.JPG": (b"\xff\xd8\xff\xe0jfif", "image/jpeg"),
    "a.webp": (b"RIFF\x00\x00\x00\x00WEBPVP8 ", "image/webp"),
    "a.gif": (b"GIF89a....", "image/gif"),
    "a.pdf": (b"%PDF-1.7\n", "application/pdf"),
    "a.mp4": (MP4, "video/mp4"),
    "a.webm": (b"\x1a\x45\xdf\xa3....", "video/webm"),
    "a.mov": (b"\x00\x00\x00\x14ftypqt  ....", "video/quicktime"),
    "old.mov": (b"\x00\x00\x00\x08wide\x00\x00\x00\x00mdat", "video/quicktime"),
    "a.txt": ("één\n".encode(), "text/plain; charset=utf-8"),
    "a.md": (b"# Hi <script>alert(1)</script>", "text/plain; charset=utf-8"),
}
URL = "/api/projects/demo/references"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    (tmp_path / "proj/.surplus").mkdir(parents=True)
    return tmp_path / "proj"


@pytest.fixture
def api(client: TestClient, tmp_path: Path) -> tuple[TestClient, Path]:  # noqa: F811
    assert client.post("/api/projects", json={"name": "Demo"}).status_code == 201
    r = client.post("/api/projects/demo/backlog/tasks", json={"tasks": [{"title": "One"}, {"title": "Two"}]})
    assert r.json()["ids"] == ["T-001", "T-002"]
    return client, tmp_path / "projects/demo/.surplus/references"


def put(root: Path, name: str, data: bytes = PNG, task: str | None = None, note: str = "") -> refs.Reference:
    up = refs.Upload(root, name, task, len(data))
    try:
        up.write(data)
        return up.finish(note)
    finally:
        up.close()


def on_disk(folder: Path) -> list[str]:
    return sorted(str(p.relative_to(folder)) for p in folder.rglob("*") if p.is_file())


# ---------------------------------------------------------------- storage


@pytest.mark.parametrize("name", GOOD)
def test_every_allowed_type_is_kept(root: Path, name: str) -> None:
    data, media_type = GOOD[name]
    got = put(root, name, data)
    assert (got.name, got.media_type, got.size, got.note) == (name, media_type, len(data), None)
    assert (root / ".surplus/references" / name).read_bytes() == data
    assert refs.listing(root).files == [got]


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("page.html", b"<html>"),
        ("logo.svg", b"<svg/>"),
        ("run.sh", b"#!/bin/sh"),
        ("noext", b"text"),
        ("a.png", b"<html><script>alert(1)</script>"),
        ("a.jpg", PNG),
        ("a.pdf", b"PK\x03\x04"),
        ("a.mp4", b"\x00\x00\x00\x18ftypheic...."),  # an iPhone photo with another name
        ("a.txt", b"\xff\xfeh\x00i\x00"),
        ("a.md", b"text\0"),
    ],
)
def test_other_types_are_refused_by_name_and_by_content(root: Path, name: str, data: bytes) -> None:
    with pytest.raises(refs.NotAllowedTypeError):
        put(root, name, data)
    assert on_disk(root / ".surplus") in ([], ["references/.gitignore"])


@pytest.mark.parametrize(
    "name",
    ["", ".", "..", "../a.png", "a/b.png", "/etc/a.png", "a\\b.png", ".hidden.png", "a\n.png", "a\0.png",
     "a\u202egnp.png", " a.png", "a.png ", "a\udcff.png", "x" * 300 + ".png"],
)  # fmt: skip
def test_unsafe_names_are_refused_everywhere(root: Path, name: str) -> None:
    put(root, "a.png")
    for use in (
        lambda: refs.Upload(root, name, None).close(),
        lambda: refs.stored_file(root, name, None),
        lambda: refs.set_note(root, name, None, "x"),
        lambda: refs.delete(root, name, None),
    ):
        with pytest.raises(RefusedError):
            use()
    assert on_disk(root) == [".surplus/references/.gitignore", ".surplus/references/a.png"]


@pytest.mark.parametrize("task", ["..", "T-1", "T-001/..", "T-٠١٢", "T-001\n", ""])
def test_a_task_folder_has_a_task_id_as_its_name(root: Path, task: str) -> None:
    with pytest.raises(RefusedError, match="not a task id"):
        put(root, "a.png", task=task)


def test_unusual_but_safe_names_work(root: Path) -> None:
    name = "Schermafbeelding 2026‑12‑25 om 9.41 (één).png"
    assert put(root, name).name == name
    assert put(root, "e\u0301.png").name == "é.png"  # macOS sends letters and accents apart


def test_a_taken_name_gets_a_number_and_nothing_is_replaced(root: Path) -> None:
    names = [put(root, n, PNG + n.encode()).name for n in ("image.png", "image.png", "IMAGE.png")]
    assert names == ["image.png", "image-2.png", "IMAGE-3.png"]
    assert (root / ".surplus/references/image.png").read_bytes() == PNG + b"image.png"


def test_the_size_limits(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(refs.TYPES, ".png", refs.FileType("image/png", 100))
    monkeypatch.setattr(refs, "MAX_PROJECT_BYTES", 200)
    with pytest.raises(refs.TooLargeError, match="limit for this type"):
        refs.Upload(root, "a.png", None, 101)  # announced: refused before anything is written
    up = refs.Upload(root, "a.png", None)  # not announced: refused while it arrives
    up.write(PNG)
    with pytest.raises(refs.TooLargeError):
        up.write(b"x" * 100)
    up.close()
    with pytest.raises(RefusedError, match="empty"):
        put(root, "a.png", b"")

    put(root, "a.png", PNG.ljust(90))
    first, second = refs.Upload(root, "b.png", "T-001"), refs.Upload(root, "c.png", None)
    for up in (first, second):  # both fit when they start, but not together
        up.write(PNG.ljust(90))
    first.finish()
    with pytest.raises(refs.TooLargeError, match="together"):
        second.finish()
    first.close()
    second.close()
    with pytest.raises(refs.TooLargeError, match="delete some first"):
        refs.Upload(root, "d.png", None, 21)
    assert on_disk(root / ".surplus/references") == [".gitignore", "T-001/b.png", "a.png"]
    assert refs.listing(root).used_bytes == 180


def test_what_a_crash_left_is_removed_but_not_a_running_upload(root: Path) -> None:
    running = refs.Upload(root, "a.png", None)
    left = root / ".surplus/references/.upload.00ff.tmp"
    left.write_bytes(b"half")
    put(root, "b.png")
    assert not left.exists()
    running.write(PNG)
    assert running.finish().name == "a.png"
    running.close()


def test_files_copied_in_by_hand(root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert refs.listing(root) == refs.Listing()
    monkeypatch.setitem(refs.TYPES, ".gif", refs.FileType("image/gif", 10))
    folder = root / ".surplus/references"
    (folder / "T-012/deep").mkdir(parents=True)
    (folder / "drafts").mkdir()
    (tmp_path / "secret.png").write_bytes(PNG)
    (folder / "hand.png").write_bytes(PNG)
    (folder / ".hand.png.note").write_text("The  menu\nI want\n")
    (folder / "T-012/clip.mp4").write_bytes(MP4)
    (folder / "fake.png").write_bytes(b"<html>")
    (folder / "big.gif").write_bytes(b"GIF89a" + b"x" * 10)
    (folder / "link.png").symlink_to(tmp_path / "secret.png")
    (folder / "T-013").symlink_to(tmp_path)
    os.mkfifo(folder / "pipe.png")
    (folder / os.fsdecode(b"bad\xff.png")).write_bytes(PNG)

    got = refs.listing(root)
    assert [(f.task_id, f.name, f.note) for f in got.files] == [
        ("T-012", "clip.mp4", None),
        (None, "hand.png", "The menu I want"),
    ]
    unusable = {u.path: u.reason for u in got.unusable}
    assert set(unusable) == {"T-012/deep", "T-013", "bad?.png", "big.gif", "drafts", "fake.png", "link.png", "pipe.png"}  # fmt: skip
    assert "symlink" in unusable["link.png"] and "symlink" in unusable["T-013"]
    assert "content is not png" in unusable["fake.png"] and "larger than" in unusable["big.gif"]

    refs.delete(root, "big.gif", None)  # unusable files can be removed too
    assert not (folder / "big.gif").exists()


def test_links_are_never_followed(root: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "a.png").write_bytes(PNG)
    folder = root / ".surplus/references"
    put(root, "keep.png")
    (folder / "a.png").symlink_to(outside / "a.png")
    (folder / "T-001").symlink_to(outside)
    (folder / ".keep.png.note").symlink_to(outside / "a.png")
    for task in (None, "T-001"):
        with pytest.raises(RefusedError, match="symlink"):
            refs.stored_file(root, "a.png", task)
        with pytest.raises(RefusedError, match="symlink"):
            refs.delete(root, "a.png", task)
    with pytest.raises(RefusedError, match="symlink"):
        put(root, "b.png", task="T-001")
    assert refs.listing(root).files[0].note is None
    assert refs.set_note(root, "keep.png", None, "new").note == "new"  # replaces the link, not its target
    assert on_disk(outside) == ["a.png"] and (outside / "a.png").read_bytes() == PNG

    other = tmp_path / "other"
    (other / ".surplus").mkdir(parents=True)
    (other / ".surplus/references").symlink_to(outside)
    with pytest.raises(RefusedError, match="not used"):
        refs.listing(other)
    with pytest.raises(RefusedError, match="symlink"):
        put(other, "b.png")
    refs.keep_out_of_git(other, create=True)
    assert on_disk(outside) == ["a.png"]


def test_notes_and_deleting(root: Path) -> None:
    folder = root / ".surplus/references"
    assert put(root, "a.png", task="T-001", note=" Use the\ncolours ").note == "Use the colours"
    assert refs.set_note(root, "a.png", "T-001", "Only the font").note == "Only the font"
    assert (folder / "T-001/.a.png.note").read_text() == "Only the font\n"
    assert refs.set_note(root, "a.png", "T-001", " ").note is None
    refs.set_note(root, "a.png", "T-001", "again")
    refs.delete(root, "a.png", "T-001")
    assert on_disk(folder) == [".gitignore"] and not (folder / "T-001").exists()
    with pytest.raises(MissingError):
        refs.delete(root, "a.png", "T-001")

    (folder / ".b.png.note").write_text("of a file that is gone")
    assert put(root, "b.png").note is None


# ---------------------------------------------------------------- git, the watcher and task numbers


def git(folder: Path, *args: str) -> str:
    who = ["-c", "user.name=t", "-c", "user.email=t@localhost"]
    return subprocess.run(
        ["git", "-C", folder, *who, *args], check=True, capture_output=True, text=True
    ).stdout


def service(sm: sessionmaker[Session], root: Path, clock: FakeClock, bus: EventBus) -> ProjectService:
    return ProjectService(ProjectRegistry(sm, root, clock, bus), home=root.parent, protected=())


def test_never_in_a_commit_also_when_the_project_tracks_its_surplus_folder(
    sm: sessionmaker[Session], tmp_path: Path, clock: FakeClock
) -> None:
    folder = tmp_path / "code/app"
    folder.mkdir(parents=True)
    git(folder, "init", "-q")
    svc = service(sm, tmp_path / "projects", clock, EventBus())
    svc.create(repo.NewProject("App"), folder, git_init=False)
    references = folder / ".surplus/references"
    (references / "T-001").mkdir()  # there from the start, so also safe for files copied in by hand
    (references / "hand.png").write_bytes(PNG)
    (references / "T-001/hand.png").write_bytes(PNG)
    git(folder, "add", "--all")
    tracked = git(folder, "ls-files").splitlines()
    assert ".surplus/project.md" in tracked
    assert not [f for f in tracked if "references" in f]

    # An older project where the user made the folder: indexing adds the file, and keeps the user's own.
    (references / ".gitignore").unlink()
    svc.registry.index(folder)
    assert (references / ".gitignore").read_text() == "*\n"
    (references / ".gitignore").write_text("*.mp4\n")
    svc.registry.index(folder)
    assert (references / ".gitignore").read_text() == "*.mp4\n"


async def test_the_watcher_announces_files_copied_in_by_hand(
    sm: sessionmaker[Session], tmp_path: Path, clock: FakeClock
) -> None:
    bus = EventBus()
    svc = service(sm, tmp_path / "projects", clock, bus)
    root = svc.create(repo.NewProject("App"), None, git_init=True).root
    folder = root / ".surplus/references"
    (folder / ".gitignore").unlink()
    (folder / "T-001").mkdir()
    (folder / "T-001/a.png").write_bytes(PNG)
    watcher = ProjectWatcher(svc.registry)
    from watchfiles import Change

    async with bus.subscribe() as q:
        watcher._handle({(Change.added, str(folder / ".upload.00ff.tmp"))})
        assert q.empty() and not (folder / ".gitignore").exists()
        watcher._handle({(Change.added, str(folder / "T-001/a.png"))})
        event = q.get_nowait()
        assert (event.type, event.data) == ("project.changed", {"id": "app"})
        assert (folder / ".gitignore").exists()


def test_a_new_task_never_gets_the_files_of_a_deleted_one(api: tuple[TestClient, Path]) -> None:
    c, _ = api
    assert c.post(URL, params={"name": "a.png", "task_id": "T-002"}, content=PNG).status_code == 201
    base = c.get("/api/projects/demo").json()["docs"]["backlog"]["hash"]
    assert c.delete("/api/projects/demo/backlog/T-002", params={"base_hash": base}).status_code == 200
    r = c.post("/api/projects/demo/backlog/tasks", json={"tasks": [{"title": "New"}]})
    assert r.json()["ids"] == ["T-003"]


# ---------------------------------------------------------------- the API


def test_add_list_view_note_and_delete(api: tuple[TestClient, Path]) -> None:
    c, folder = api
    empty = c.get(URL).json()
    assert (empty["files"], empty["unusable"], empty["used_bytes"]) == ([], [], 0)
    assert empty["limits"]["file_bytes"][".mov"] == 200 * 1024**2

    r = c.post(URL, params={"name": "één menu.png", "note": "The menu"}, content=PNG)
    assert r.status_code == 201, r.text
    assert (r.json()["name"], r.json()["task_id"], r.json()["note"]) == ("één menu.png", None, "The menu")
    r = c.post(URL, params={"name": "clip.mp4", "task_id": "T-001"}, content=iter([MP4[:7], MP4[7:]]))
    assert r.status_code == 201, r.text
    assert (folder / "T-001/clip.mp4").read_bytes() == MP4
    (folder / "hand.md").write_text("# By hand")
    assert [f["name"] for f in c.get(URL).json()["files"]] == ["clip.mp4", "hand.md", "één menu.png"]

    r = c.put(f"{URL}/clip.mp4/note", params={"task_id": "T-001"}, json={"note": "The motion"})
    assert r.json()["note"] == "The motion"
    assert c.get(f"{URL}/één menu.png").content == PNG
    assert c.get(f"{URL}/clip.mp4").status_code == 404  # it belongs to the task
    assert c.delete(f"{URL}/clip.mp4", params={"task_id": "T-001"}).status_code == 204
    assert c.delete(f"{URL}/clip.mp4", params={"task_id": "T-001"}).status_code == 404
    assert on_disk(folder) == [".gitignore", ".één menu.png.note", "hand.md", "één menu.png"]


@pytest.mark.parametrize("name", GOOD)
def test_files_are_served_so_that_they_cannot_run_as_a_page(api: tuple[TestClient, Path], name: str) -> None:
    c, _ = api
    data, media_type = GOOD[name]
    assert c.post(URL, params={"name": name}, content=data).status_code == 201
    r = c.get(f"{URL}/{name}")
    assert (r.content, r.headers["content-type"]) == (data, media_type)
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["cross-origin-resource-policy"] == "same-origin"
    assert r.headers["content-disposition"].startswith("inline")
    if media_type.startswith("text/"):
        assert r.headers["content-security-policy"].startswith("sandbox; default-src 'none'")


def test_video_supports_range_requests(api: tuple[TestClient, Path]) -> None:
    c, _ = api
    c.post(URL, params={"name": "a.mov"}, content=GOOD["a.mov"][0])
    c.post(URL, params={"name": "a.mp4"}, content=MP4)
    first = c.get(f"{URL}/a.mp4", headers={"Range": "bytes=0-1"})  # what an iPhone asks for first
    assert (first.status_code, first.content) == (206, MP4[:2])
    assert first.headers["content-range"] == f"bytes 0-1/{len(MP4)}"
    assert first.headers["x-content-type-options"] == "nosniff"
    assert c.get(f"{URL}/a.mp4", headers={"Range": "bytes=2000-"}).content == MP4[2000:]
    assert c.get(f"{URL}/a.mp4", headers={"Range": "bytes=99999-"}).status_code == 416
    assert c.get(f"{URL}/a.mov").headers["accept-ranges"] == "bytes"


def test_errors_say_what_is_wrong(api: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    c, folder = api

    def add(status: int, content: Any = PNG, url: str = URL, **params: str) -> str:
        r = c.post(url, params={"name": "a.png", **params}, content=content)
        assert r.status_code == status, r.text
        return str(r.json()["detail"])

    assert "slashes" in add(400, name="../../project.md")
    assert "not allowed" in add(415, name="page.html", content=b"<html>")
    assert "content is not png" in add(415, content=b"<html>")
    assert "no task T-099" in add(404, task_id="T-099")
    assert "unknown project" in add(404, url=URL.replace("demo", "nope"))
    add(422, task_id="../x")
    monkeypatch.setitem(refs.TYPES, ".png", refs.FileType("image/png", 20))
    assert "larger than" in add(413)
    assert "larger than" in add(413, content=iter([PNG]))  # no Content-Length
    monkeypatch.undo()

    def full(*_: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(refs.Upload, "write", full)
    assert add(507) == "the disk is full"
    assert on_disk(folder) == [".gitignore"]

    (folder / "fake.png").write_bytes(b"<html>")
    (folder / "link.png").symlink_to(folder.parent / "project.md")
    assert c.get(f"{URL}/fake.png").status_code == 415
    assert "symlink" in c.get(f"{URL}/link.png").json()["detail"]
    assert "symlink" in c.delete(f"{URL}/link.png").json()["detail"]
    for path in ("..%2Fproject.md", "%2Fetc%2Fpasswd", ".gitignore"):
        for r in (c.get(f"{URL}/{path}"), c.delete(f"{URL}/{path}")):
            assert r.status_code in (400, 404, 405), path
    assert (folder.parent / "project.md").exists() and (folder / ".gitignore").exists()


def test_the_sign_in_and_csrf_checks_apply(api: tuple[TestClient, Path]) -> None:
    c, folder = api
    c.post(URL, params={"name": "a.png"}, content=PNG)
    csrf = c.headers.pop(CSRF_HEADER)
    assert c.post(URL, params={"name": "b.png"}, content=PNG).status_code == 403
    assert c.put(f"{URL}/a.png/note", json={"note": "x"}).status_code == 403
    assert c.delete(f"{URL}/a.png").status_code == 403
    assert c.get(f"{URL}/a.png").status_code == 200
    c.headers[CSRF_HEADER] = csrf
    c.cookies.clear()
    for r in (c.get(URL), c.get(f"{URL}/a.png"), c.post(URL, params={"name": "b.png"}, content=PNG)):
        assert r.status_code == 401
    assert on_disk(folder) == [".gitignore", "a.png"]


async def test_an_upload_streams_to_disk_and_a_broken_one_leaves_nothing(
    api: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Straight through ASGI: the client sends 3 MB and then goes away."""
    c, folder = api
    seen: list[int] = []
    sent = 0

    async def receive() -> dict[str, Any]:
        nonlocal sent
        seen.append(sum(p.stat().st_size for p in folder.glob(".upload.*.tmp")))
        if sent == 3:
            return {"type": "http.disconnect"}
        sent += 1
        return {"type": "http.request", "body": MP4.ljust(1024**2, b"\0"), "more_body": True}

    async def send(_: Any) -> None:
        pass

    cookie = "; ".join(f"{k}={v}" for k, v in c.cookies.items())
    headers = {"host": "127.0.0.1:8765", "cookie": cookie, CSRF_HEADER: c.headers[CSRF_HEADER]}
    scope = {
        "type": "http", "http_version": "1.1", "method": "POST", "scheme": "http", "path": URL,
        "raw_path": URL.encode(), "root_path": "", "query_string": b"name=a.mp4",
        "headers": [(k.encode(), v.encode()) for k, v in headers.items()],
        "client": ("127.0.0.1", 1), "server": ("127.0.0.1", 8765), "state": {},
    }  # fmt: skip
    try:
        await c.app(scope, receive, send)  # type: ignore[arg-type]
    except Exception as exc:
        assert type(exc).__name__ == "ClientDisconnect"  # noqa: PT017 - a server only logs it
    assert sent == 3 and max(seen) >= 2 * 1024**2  # earlier parts are on disk before the last one arrives
    assert on_disk(folder) == [".gitignore"]

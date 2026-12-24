"""Stored chats (ADR 0049): one history for every device, its limits, the import from browsers, and the API."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker
from test_chat import _fake_cli, _ndjson, _repo, make_client  # noqa: F401

from surplus.chat import history
from surplus.chat.history import (
    CUT_OFF,
    INTERRUPTED,
    MAX_ANSWER_CHARS,
    MAX_CHATS,
    OUT_OF_TURNS,
    Answer,
    Question,
    chat_title,
    fold_answer,
    messages_to_drop,
    session_of,
)
from surplus.chat.service import ChatService
from surplus.chat.store import Asked, ChatNotFoundError, ChatStore
from surplus.chat.stream import ChatEvent
from surplus.clock import FakeClock
from surplus.db.models import ChatMessageRow
from surplus.domain.events import EventBus

MakeClient = Callable[..., TestClient]
SID = "fa36a427-e345-41f6-8a6c-a5c938690c3b"
DONE: ChatEvent = {"type": "done", "session_id": SID, "is_error": False, "subtype": "success", "turns": 1}


def _text(text: str) -> ChatEvent:
    return {"type": "text", "text": text}


# ---------------------------------------------------------------- pure


def test_an_answer_is_stored_as_the_page_shows_it() -> None:
    events: list[ChatEvent] = [
        {"type": "session", "session_id": SID, "model": "m"},
        {"type": "tool", "text": "Read: a", "is_error": False},
        _text("One. "),
        _text("Two."),
    ]
    running = fold_answer(events)
    assert (running.text, running.model, running.error) == ("One. Two.", "m", INTERRUPTED)
    assert fold_answer([*events, DONE]).error is None
    assert (
        fold_answer([*events, DONE | {"is_error": True, "subtype": "error_max_turns"}]).error == OUT_OF_TURNS
    )
    assert fold_answer([{"type": "error", "message": "Stopped."}]).error == "Stopped."
    assert session_of(events) == SID
    assert session_of([{"type": "session", "session_id": "--evil", "model": None}]) is None


def test_a_cut_off_answer_says_so() -> None:
    a = fold_answer([_text("x" * (MAX_ANSWER_CHARS + 1)), DONE])
    assert len(a.text) == MAX_ANSWER_CHARS and a.error == CUT_OFF


def test_title_is_the_first_question_on_one_line() -> None:
    assert chat_title("What is\n the  progress?") == "What is the progress?"
    assert len(chat_title("x" * 200)) == 80


def test_the_oldest_exchanges_go_first_and_never_the_last() -> None:
    sizes = [("user", 1), ("assistant", 50), ("user", 1), ("assistant", 50), ("user", 1), ("assistant", 500)]
    assert messages_to_drop(sizes, 1000) == 0
    assert messages_to_drop(sizes, 560) == 2
    assert messages_to_drop(sizes, 10) == 4
    assert messages_to_drop([], 10) == 0


# ---------------------------------------------------------------- store


@pytest.fixture
def store(sm: sessionmaker[Session], clock: FakeClock) -> ChatStore:
    return ChatStore(sm, clock, EventBus())


def _ask(store: ChatStore, chat_id: str = "a", text: str = "Q?", new: bool = True) -> Asked:
    return store.ask(chat_id, text, "haiku", None, new=new)


async def test_a_chat_is_stored_continued_and_deleted(store: ChatStore, clock: FakeClock) -> None:
    async with store.bus.subscribe() as q:
        first = store.ask("a", "Q?", "haiku", "demo", new=True)
        assert first.session_id is None
        assert store.get("a")[1][1] == fold_answer([])  # a crash now leaves an interrupted answer
        store.save_answer(first, [_text("A.")], ended=False)
        store.save_answer(first, [_text("A."), DONE], ended=True)
        clock.advance(timedelta(minutes=1))
        second = _ask(store, text="More?", new=False)
        assert second.session_id == uuid.UUID(SID)
        row, messages = store.get("a")
        assert (row.title, row.project_id, row.updated_at) == ("Q?", None, clock.now())
        assert [m.text for m in messages] == ["Q?", "A.", "More?", ""]
        store.delete("a")
        assert [q.get_nowait().type for _ in range(q.qsize())] == ["chat.changed"] * 4
    store.save_answer(second, [_text("late"), DONE], ended=True)  # must not bring it back
    assert store.newest() == []
    with store.sm() as s:
        assert s.scalar(select(func.count()).select_from(ChatMessageRow)) == 0
    with pytest.raises(ChatNotFoundError):
        _ask(store, new=False)


def test_only_the_newest_chats_are_kept(store: ChatStore, clock: FakeClock) -> None:
    for i in range(MAX_CHATS + 2):
        _ask(store, f"c{i}")
        clock.advance(timedelta(seconds=1))
    ids = [c.id for c in store.newest()]
    assert len(ids) == MAX_CHATS and ids[0] == f"c{MAX_CHATS + 1}" and "c1" not in ids
    clock.advance(-timedelta(hours=1))  # a clock that was set back must not delete the chat being asked in
    _ask(store, "back")
    assert "back" in [c.id for c in store.newest()]


def test_a_long_chat_loses_its_oldest_exchange(store: ChatStore, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(history, "MAX_CHAT_CHARS", 250)
    monkeypatch.setattr(messages_to_drop, "__defaults__", (250,))
    for i in range(4):
        store.save_answer(_ask(store, text=f"Q{i}"), [_text("x" * 100), DONE], ended=True)
    row, messages = store.get("a")
    assert [m.text for m in messages if isinstance(m, Question)] == ["Q2", "Q3"]
    assert row.title == "Q0"


def test_a_browser_chat_is_added_once(store: ChatStore, clock: FakeClock) -> None:
    messages = [
        Question(role="user", text="Old?"),
        Answer(role="assistant", text="Yes.", tools=[], error=None, done=True, model=None),
    ]

    def add(chat_id: str, at: datetime, session: str | None = SID) -> bool:
        return store.add_from_browser(chat_id, messages, "opus", "demo", session, at)

    assert add("old", clock.now() - timedelta(days=1))
    assert not add("old", clock.now())
    assert len(store.get("old")[1]) == 2
    assert add("future", clock.now() + timedelta(days=9), "--evil")
    row = store.get("future")[0]
    assert row.updated_at == clock.now() and row.session_id is None
    assert _ask(store, "old", new=False).session_id == uuid.UUID(SID)


# ---------------------------------------------------------------- the running turn


async def test_a_running_answer_is_stored_now_and_then_and_at_the_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("surplus.chat.service.SAVE_SECONDS", 0)
    saved: list[tuple[int, bool]] = []
    svc = ChatService(str(_fake_cli(tmp_path, "ok")), _repo(tmp_path))
    turn = svc.start("q", "haiku", None, chat_id="a", save=lambda ev, end: saved.append((len(ev), end)))
    assert svc.running_in("a") is turn and svc.running_in("b") is None
    async for _ in turn.follow():
        pass
    assert svc.running_in("a") is None
    assert [end for _, end in saved] == [False] * (len(saved) - 1) + [True]
    assert saved[-1][0] == len(turn.events)


@pytest.mark.parametrize("started", [True, False])
async def test_a_stopped_answer_is_stored_even_before_it_began(tmp_path: Path, started: bool) -> None:
    saved: list[ChatEvent] = []
    svc = ChatService(str(_fake_cli(tmp_path, "hang")), _repo(tmp_path))
    turn = svc.start("q", "haiku", None, chat_id="a", save=lambda ev, _: saved.extend(ev))
    if started:
        await asyncio.sleep(0.1)
    await svc.stop()
    assert turn.done and saved == turn.events == [{"type": "error", "message": "Stopped."}]


async def test_a_failing_history_does_not_cost_the_answer(tmp_path: Path) -> None:
    def broken(_events: object, _ended: bool) -> None:
        raise OSError("disk full")

    svc = ChatService(str(_fake_cli(tmp_path, "ok")), _repo(tmp_path))
    turn = svc.start("q", "haiku", None, save=broken)
    assert [ev async for ev in turn.follow()][-1]["type"] == "done"


# ---------------------------------------------------------------- API


def test_api_lists_continues_and_deletes(make_client: MakeClient, tmp_path: Path) -> None:  # noqa: F811
    client = make_client()
    body = {"message": "How does pause work?", "chat_id": "pc-1", "new_chat": True, "model": "haiku"}
    events = _ndjson(client.post("/api/chat", json={**body, "project": "demo"}).text)
    assert events[0]["chat_id"] == "pc-1"
    [chat] = client.get("/api/chats").json()
    assert (chat["title"], chat["project_id"], chat["turn_id"]) == ("How does pause work?", "demo", None)
    full = client.get("/api/chats/pc-1").json()
    assert [m["role"] for m in full["messages"]] == ["user", "assistant"]
    assert full["messages"][1]["text"].startswith("The read failed")
    assert full["messages"][1]["done"] and full["messages"][1]["tools"]
    assert "session_id" not in full

    # Another device continues it: the same CLI session is resumed.
    more = client.post("/api/chat", json={"message": "And then?", "chat_id": "pc-1"})
    assert more.status_code == 200
    argv = json.loads((tmp_path / "rec" / "argv.json").read_text())["argv"]
    assert argv[argv.index("--resume") + 1] == SID
    assert len(client.get("/api/chats/pc-1").json()["messages"]) == 4

    assert client.delete("/api/chats/pc-1").status_code == 204
    assert client.delete("/api/chats/pc-1").status_code == 204  # both devices may delete it
    assert client.get("/api/chats").json() == []
    assert client.get("/api/chats/pc-1").status_code == 404
    assert client.post("/api/chat", json={"message": "x", "chat_id": "pc-1"}).status_code == 404
    assert client.post("/api/chat", json={"message": "x", "chat_id": "--resume"}).status_code == 422
    assert client.get("/api/chat").json()["max_chats"] == MAX_CHATS


def test_api_failure_is_kept_in_the_chat(make_client: MakeClient) -> None:  # noqa: F811
    client = make_client("fail")
    chat_id = _ndjson(client.post("/api/chat", json={"message": "x"}).text)[0]["chat_id"]
    assert "exited with 2" in client.get(f"/api/chats/{chat_id}").json()["messages"][1]["error"]


def test_api_import_is_once_and_needs_csrf(make_client: MakeClient) -> None:  # noqa: F811
    client = make_client()
    body = {
        "id": "mabc-1-x",
        "session_id": "not a session",
        "model": "opus",
        "updated_at": datetime(2026, 11, 1, tzinfo=UTC).timestamp() * 1000,
        "messages": [
            {"role": "user", "text": "Old?"},
            {"role": "assistant", "text": "Yes.", "tools": [{"text": "Read: a", "is_error": False}]},
        ],
    }
    assert client.post("/api/chats/import", json=body).json() == {"added": True}
    assert client.post("/api/chats/import", json=body).json() == {"added": False}
    [chat] = client.get("/api/chats").json()
    assert chat["title"] == "Old?" and chat["updated_at"].startswith("2026-11-01")
    del client.headers["x-csrf-token"]
    assert client.post("/api/chats/import", json=body).status_code == 403
    assert client.delete("/api/chats/mabc-1-x").status_code == 403


async def test_api_shows_and_stops_a_running_answer(make_client: MakeClient) -> None:  # noqa: F811
    from httpx import ASGITransport, AsyncClient

    sync = make_client("hang")
    async with AsyncClient(
        transport=ASGITransport(app=sync.app), base_url="http://127.0.0.1:8765", headers=sync.headers
    ) as client:
        client.cookies.update(dict(sync.cookies))
        asked = asyncio.ensure_future(
            client.post("/api/chat", json={"message": "x", "chat_id": "a", "new_chat": True})
        )
        for _ in range(100):
            await asyncio.sleep(0.01)
            if chats := (await client.get("/api/chats")).json():
                break
        assert chats[0]["turn_id"]
        last = (await client.get("/api/chats/a")).json()["messages"][-1]
        assert last["done"] is False and last["error"] is None
        busy = await client.post("/api/chat", json={"message": "y", "chat_id": "b", "new_chat": True})
        assert busy.status_code == 409
        assert (await client.delete("/api/chats/a")).status_code == 204
        assert "Stopped." in (await asked).text
        assert (
            await client.get("/api/chats")
        ).json() == []  # neither the refused question nor the deleted chat

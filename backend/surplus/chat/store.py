"""The stored chats (ADR 0049): one history for every device. Texts are never logged."""

from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

import structlog
from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session, sessionmaker

from surplus.chat.history import (
    INTERRUPTED,
    MAX_CHATS,
    Answer,
    ChatMessage,
    Question,
    ToolUse,
    as_session,
    chat_title,
    clip_answer,
    fold_answer,
    messages_to_drop,
    session_of,
)
from surplus.chat.stream import ChatEvent
from surplus.clock import Clock
from surplus.db.models import ChatMessageRow, ChatRow
from surplus.domain.events import Event, EventBus

log = structlog.get_logger(__name__)


class ChatNotFoundError(LookupError):
    pass


@dataclass(frozen=True)
class Asked:
    """A stored question, and the place its answer goes."""

    chat_id: str
    answer_id: int
    session_id: uuid.UUID | None
    earlier: list[ChatMessage]  # what was said before this question, oldest first


def _row(chat_id: str, m: ChatMessage) -> ChatMessageRow:
    if isinstance(m, Question):
        return ChatMessageRow(chat_id=chat_id, role="user", text=m.text)
    a = clip_answer(m)
    tools = json.dumps([t.model_dump() for t in a.tools])
    return ChatMessageRow(
        chat_id=chat_id,
        role="assistant",
        text=a.text,
        tools_json=tools,
        error=a.error,
        model=a.model,
        notice=a.notice,
    )


def _message(row: ChatMessageRow) -> ChatMessage:
    if row.role == "user":
        return Question(role="user", text=row.text)
    return Answer(
        role="assistant",
        text=row.text,
        tools=[ToolUse.model_validate(t) for t in json.loads(row.tools_json)],
        error=row.error,
        done=True,
        model=row.model,
        notice=row.notice,
    )


@dataclass
class ChatStore:
    sm: sessionmaker[Session]
    clock: Clock
    bus: EventBus

    def newest(self) -> Sequence[ChatRow]:
        with self.sm() as s:
            return s.scalars(select(ChatRow).order_by(ChatRow.updated_at.desc(), ChatRow.id)).all()

    def get(self, chat_id: str) -> tuple[ChatRow, list[ChatMessage]]:
        with self.sm() as s:
            chat = s.get(ChatRow, chat_id)
            if chat is None:
                raise ChatNotFoundError(chat_id)
            return chat, self._messages(s, chat_id)

    @staticmethod
    def _messages(s: Session, chat_id: str) -> list[ChatMessage]:
        rows = s.scalars(
            select(ChatMessageRow).where(ChatMessageRow.chat_id == chat_id).order_by(ChatMessageRow.id)
        )
        return [_message(r) for r in rows]

    def ask(self, chat_id: str, question: str, model: str, project_id: str | None, *, new: bool) -> Asked:
        """Store a question before Claude gets it. A chat deleted elsewhere is never started again."""
        with self.sm.begin() as s:
            chat = s.get(ChatRow, chat_id)
            if chat is None:
                if not new:
                    raise ChatNotFoundError(chat_id)
                chat = ChatRow(id=chat_id, title=chat_title(question))
                s.add(chat)
            chat.model = model
            chat.project_id = project_id
            chat.updated_at = self.clock.now()
            s.flush()
            earlier = self._messages(s, chat_id)
            s.add(_row(chat_id, Question(role="user", text=question)))
            s.flush()
            answer = ChatMessageRow(chat_id=chat_id, role="assistant", text="", error=INTERRUPTED)
            s.add(answer)
            s.flush()
            session = as_session(chat.session_id)
            asked = Asked(chat_id, answer.id, uuid.UUID(session) if session else None, earlier)
            self._trim(s, chat_id)
            self._forget_oldest(s, keep=chat_id)
        self._changed(chat_id)
        return asked

    def save_answer(self, asked: Asked, events: Sequence[ChatEvent], *, ended: bool) -> None:
        """Store what has arrived. Nothing happens when the chat was deleted meanwhile."""
        answer = fold_answer(events)
        with self.sm.begin() as s:
            s.execute(
                update(ChatMessageRow)
                .where(ChatMessageRow.id == asked.answer_id, ChatMessageRow.chat_id == asked.chat_id)
                .values(
                    text=answer.text,
                    tools_json=json.dumps([t.model_dump() for t in answer.tools]),
                    error=answer.error,
                    model=answer.model,
                    notice=answer.notice,
                )
            )
            values: dict[str, object] = {}
            if (session := session_of(events)) is not None:
                values["session_id"] = session
            if ended:
                values["updated_at"] = self.clock.now()
            if values:
                s.execute(update(ChatRow).where(ChatRow.id == asked.chat_id).values(**values))
            self._trim(s, asked.chat_id)
        if ended:
            self._changed(asked.chat_id)

    def add_from_browser(
        self,
        chat_id: str,
        messages: Sequence[ChatMessage],
        model: str,
        project_id: str | None,
        session_id: str | None,
        updated_at: datetime,
    ) -> bool:
        """Take over a chat that lived in a browser. False when it is already here: it is only added once."""
        first = next((m.text for m in messages if isinstance(m, Question)), "")
        with self.sm.begin() as s:
            added = s.scalar(
                insert(ChatRow)
                .values(
                    id=chat_id,
                    title=chat_title(first) or "Chat",
                    project_id=project_id,
                    model=model,
                    session_id=as_session(session_id),
                    updated_at=min(updated_at, self.clock.now()),
                )
                .on_conflict_do_nothing(index_elements=[ChatRow.id])
                .returning(ChatRow.id)
            )
            if added is None:
                return False
            for m in messages:
                s.add(_row(chat_id, m))
                s.flush()  # ids give the order
            self._trim(s, chat_id)
            self._forget_oldest(s)
        log.info("chat.imported", chat=chat_id, messages=len(messages))
        self._changed(chat_id)
        return True

    def delete(self, chat_id: str) -> None:
        with self.sm.begin() as s:
            s.execute(delete(ChatRow).where(ChatRow.id == chat_id))
        log.info("chat.deleted", chat=chat_id)
        self._changed(chat_id)

    def _changed(self, chat_id: str) -> None:
        self.bus.publish(Event("chat.changed", {"id": chat_id}))

    @staticmethod
    def _trim(s: Session, chat_id: str) -> None:
        size = func.length(ChatMessageRow.text) + func.length(ChatMessageRow.tools_json)
        rows = s.execute(
            select(ChatMessageRow.id, ChatMessageRow.role, size)
            .where(ChatMessageRow.chat_id == chat_id)
            .order_by(ChatMessageRow.id)
        ).all()
        if drop := messages_to_drop([(role, n) for _, role, n in rows]):
            s.execute(delete(ChatMessageRow).where(ChatMessageRow.id.in_([r[0] for r in rows[:drop]])))
            log.info("chat.trimmed", chat=chat_id, dropped=drop)

    @staticmethod
    def _forget_oldest(s: Session, keep: str | None = None) -> None:
        ids = list(s.scalars(select(ChatRow.id).order_by(ChatRow.updated_at.desc(), ChatRow.id)))
        if keep in ids:  # the chat being asked in stays, whatever the clock says
            ids.remove(keep)
            ids.insert(0, keep)
        if old := ids[MAX_CHATS:]:
            s.execute(delete(ChatRow).where(ChatRow.id.in_(old)))
            log.info("chat.forgotten", chats=len(old), kept=MAX_CHATS)

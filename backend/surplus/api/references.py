"""Reference files of a project or task (ADR 0057): list, add, view, note and delete."""

from __future__ import annotations

import errno
from datetime import datetime
from typing import Annotated

import structlog
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field

from surplus.files import MissingError, RefusedError
from surplus.projects import references
from surplus.projects.service import InvalidDocumentError, NotFoundError, ProjectService

log = structlog.get_logger(__name__)
router = APIRouter(prefix="/api/projects/{project_id}/references", tags=["references"])

BUFFER = 1024 * 1024
BINARY = {"schema": {"type": "string", "format": "binary"}}
VIEWED = sorted({t.media_type.split(";")[0] for t in references.TYPES.values()})


class ErrorOut(BaseModel):
    detail: str


class ReferenceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    name: str
    task_id: str | None = Field(description="None: for the whole project")
    media_type: str
    size: int
    modified_at: datetime
    note: str | None = Field(description="What to use the file for")


class UnusableOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    path: str = Field(description="Below .surplus/references/")
    reason: str


class LimitsOut(BaseModel):
    project_bytes: int
    file_bytes: dict[str, int] = Field(description="Per allowed file name extension, such as `.png`")


def limits() -> LimitsOut:
    return LimitsOut(
        project_bytes=references.MAX_PROJECT_BYTES,
        file_bytes={suffix: t.max_bytes for suffix, t in references.TYPES.items()},
    )


class ReferencesOut(BaseModel):
    files: list[ReferenceOut]
    unusable: list[UnusableOut] = Field(description="Copied in by hand, but not usable as a reference file")
    used_bytes: int
    limits: LimitsOut


class NoteIn(BaseModel):
    note: str = Field(max_length=references.MAX_NOTE, description="Empty removes the note")


TaskId = Annotated[
    str | None, Query(pattern=r"^T-[0-9]{3,9}$", description="Leave out for the whole project's own files")
]
ERRORS: dict[int | str, dict[str, object]] = {400: {"model": ErrorOut}, 404: {"model": ErrorOut}}
UPLOAD_ERRORS: dict[int | str, dict[str, object]] = {
    **ERRORS,
    413: {"model": ErrorOut},
    415: {"model": ErrorOut},
    507: {"model": ErrorOut},
}


def _svc(request: Request) -> ProjectService:
    svc: ProjectService = request.app.state.projects
    return svc


def _http(exc: Exception) -> HTTPException:
    match exc:
        case NotFoundError():
            return HTTPException(404, f"unknown project {exc.args[0]!r}")
        case MissingError():
            return HTTPException(404, str(exc))
        case references.TooLargeError():
            return HTTPException(413, str(exc))
        case references.NotAllowedTypeError():
            return HTTPException(415, str(exc))
        case OSError(errno=errno.ENOSPC | errno.EDQUOT):
            return HTTPException(507, "the disk is full")
        case OSError():
            return HTTPException(500, f"the file system refused this: {exc.strerror}")
    return HTTPException(400, str(exc))


HANDLED = (NotFoundError, RefusedError, InvalidDocumentError, OSError)


@router.get("", responses=ERRORS)
def list_references(project_id: str, request: Request) -> ReferencesOut:
    """All reference files of a project, those of its tasks included, read from disk each time."""
    try:
        found = references.listing(_svc(request).folder(project_id))
    except HANDLED as exc:
        raise _http(exc) from None
    return ReferencesOut(
        files=[ReferenceOut.model_validate(f) for f in found.files],
        unusable=[UnusableOut.model_validate(u) for u in found.unusable],
        used_bytes=found.used_bytes,
        limits=limits(),
    )


@router.post(
    "",
    status_code=201,
    responses=UPLOAD_ERRORS,
    openapi_extra={
        "requestBody": {"required": True, "content": {"application/octet-stream": BINARY}},
    },
)
async def add_reference(
    project_id: str,
    request: Request,
    name: Annotated[str, Query(min_length=1, max_length=255)],
    task_id: TaskId = None,
    note: Annotated[str, Query(max_length=references.MAX_NOTE)] = "",
) -> ReferenceOut:
    """Store the request body, the file itself, under `name`. If that name is taken the file gets a number, so
    read the name in the answer. The body goes to disk while it arrives."""
    length = request.headers.get("content-length", "")
    size = int(length) if length.isascii() and length.isdigit() else None
    try:
        upload = await run_in_threadpool(_svc(request).begin_reference, project_id, name, task_id, size)
    except HANDLED as exc:
        raise _http(exc) from None
    try:
        buffer = bytearray()
        async for chunk in request.stream():
            buffer += chunk
            if len(buffer) >= BUFFER:
                await run_in_threadpool(upload.write, bytes(buffer))
                buffer.clear()
        await run_in_threadpool(upload.write, bytes(buffer))
        stored = await run_in_threadpool(upload.finish, note)
    except HANDLED as exc:
        raise _http(exc) from None
    finally:
        upload.close()
    log.info("reference.added", project=project_id, task=task_id, name=stored.name, size=stored.size)
    return ReferenceOut.model_validate(stored)


@router.get(
    "/{name}",
    response_class=FileResponse,
    responses={**ERRORS, 415: {"model": ErrorOut}, 200: {"content": dict.fromkeys(VIEWED, BINARY)}},
)
def view_reference(project_id: str, name: str, request: Request, task_id: TaskId = None) -> FileResponse:
    """The file itself. Markdown comes as plain text. Supports Range requests (video on an iPhone)."""
    try:
        path, kind = references.stored_file(_svc(request).folder(project_id), name, task_id)
    except HANDLED as exc:
        raise _http(exc) from None
    return FileResponse(
        path,
        media_type=kind.media_type,
        filename=name,
        content_disposition_type="inline",
        headers=references.response_headers(kind.media_type),
    )


@router.put("/{name}/note", responses=ERRORS)
def set_reference_note(
    project_id: str, name: str, body: NoteIn, request: Request, task_id: TaskId = None
) -> ReferenceOut:
    try:
        stored = references.set_note(_svc(request).folder(project_id), name, task_id, body.note)
    except HANDLED as exc:
        raise _http(exc) from None
    return ReferenceOut.model_validate(stored)


@router.delete("/{name}", status_code=204, responses=ERRORS)
def delete_reference(project_id: str, name: str, request: Request, task_id: TaskId = None) -> None:
    """Delete a file and its note, also a copied file that is not usable."""
    try:
        references.delete(_svc(request).folder(project_id), name, task_id)
    except HANDLED as exc:
        raise _http(exc) from None
    log.info("reference.deleted", project=project_id, task=task_id, name=name)

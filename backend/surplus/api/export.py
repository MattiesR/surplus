"""Data export (ADR 0042): the same files as `surplus export`, as a zip download."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse

from surplus.collector.service import Collector
from surplus.domain.models import ExportFormat
from surplus.export import Exporter, export_name

router = APIRouter(prefix="/api", tags=["export"])


@router.get(
    "/export",
    response_class=StreamingResponse,
    responses={200: {"content": {"application/zip": {}}, "description": "A zip with one file per table"}},
)
def export_zip(
    request: Request,
    fmt: Annotated[ExportFormat, Query(alias="format", description="File format")] = ExportFormat.CSV,
) -> StreamingResponse:
    """Limit readings, the hourly manual/agent/invisible split and runs. No tokens, prompts or secrets."""
    collector: Collector = request.app.state.collector
    now = collector.clock.now()
    name = export_name(now)
    return StreamingResponse(
        Exporter(collector.sm, collector.split_history).stream_zip(name, fmt, now),
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{name}.zip"',
            "Cache-Control": "no-store",
        },
    )

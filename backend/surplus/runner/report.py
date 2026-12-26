"""Run report: schema, extraction from the agent's final message, fallback, Markdown rendering — pure."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError, field_validator

from surplus.projects.backlog import MAX_AFTER

MAX_TEXT = 2000


def _one_line(text: str, limit: int = 300) -> str:
    return " ".join(text.split())[:limit]


class Media(BaseModel):
    """A file handed over with the run (ADR 0056). In a finished run's report, `file` is its stored name."""

    model_config = ConfigDict(extra="ignore")
    file: str
    caption: str = ""
    option: str | None = Field(default=None, description="The option of the question it belongs to, if one")


def _lenient_media(value: object) -> list[object]:
    """A malformed entry must not cost the run its report: it becomes one that is refused and logged later."""
    items = value if isinstance(value, list) else [] if value is None else [value]
    out: list[object] = []
    for item in items:
        if isinstance(item, Media):
            out.append(item)
            continue
        data = item if isinstance(item, dict) else {"file": item}
        file, caption, option = (data.get(k) for k in ("file", "caption", "option"))
        out.append(
            {
                "file": file if isinstance(file, str) else "",
                "caption": _one_line(caption) if isinstance(caption, str) else "",
                "option": option if isinstance(option, str) else None,
            }
        )
    return out


MediaList = Annotated[list[Media], BeforeValidator(_lenient_media)]


class Question(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str = Field(pattern=r"^Q\d{1,3}$")
    text: str = Field(min_length=1, max_length=MAX_TEXT)
    options: list[str] = Field(default_factory=list, max_length=6)
    recommended: str | None = None
    media: MediaList = Field(default_factory=list)


def _lenient_refs(value: object) -> list[str]:
    """Which tasks a suggestion waits for, as written; a strange entry must not cost the run its report."""
    items = value if isinstance(value, list) else [value]
    refs = [_one_line(str(i), 40) for i in items if isinstance(i, str | int) and not isinstance(i, bool)]
    return list(dict.fromkeys(r for r in refs if r))[:MAX_AFTER]


class Suggestion(BaseModel):
    model_config = ConfigDict(extra="ignore")
    title: str = Field(min_length=1, max_length=200)
    why: str = Field(default="", max_length=MAX_TEXT)
    size: Literal["S", "M", "L"] = "M"
    after: Annotated[list[str], BeforeValidator(_lenient_refs)] = Field(
        default_factory=list, description='Tasks it waits for: "T-012", or "#1" for the first suggestion'
    )

    @field_validator("title")
    @classmethod
    def _clean_title(cls, v: str) -> str:
        # Backlog lines are single-line and use " — acceptance: " as a separator.
        v = _one_line(v, 200).replace(" — acceptance:", " - acceptance:")
        if not v:
            raise ValueError("empty title")
        return v


class RunReport(BaseModel):
    """The JSON block every run must end with (plan §8.5). `tests` is the agent's own claim."""

    model_config = ConfigDict(extra="ignore")
    summary: str = Field(min_length=1, max_length=4000)
    done: list[str] = Field(default_factory=list, max_length=50)
    not_done: list[str] = Field(default_factory=list, max_length=50)
    tests: Literal["pass", "fail", "none"] = "none"
    questions: list[Question] = Field(default_factory=list, max_length=10)
    next_suggestions: list[Suggestion] = Field(default_factory=list, max_length=10)
    media: MediaList = Field(default_factory=list)


class CheckPoint(BaseModel):
    model_config = ConfigDict(extra="ignore")
    point: str = Field(min_length=1, max_length=MAX_TEXT)
    result: Literal["met", "not_met", "not_checked"]
    proof: str = Field(default="", max_length=MAX_TEXT)


class CheckReport(BaseModel):
    """The JSON block a checker ends with (ADR 0064)."""

    model_config = ConfigDict(extra="ignore")
    summary: str = Field(min_length=1, max_length=MAX_TEXT)
    points: list[CheckPoint] = Field(min_length=1, max_length=30)
    fixed: list[str] = Field(default_factory=list, max_length=20)
    problems: list[str] = Field(default_factory=list, max_length=20)
    media: MediaList = Field(default_factory=list)


class Check(BaseModel):
    """What the user sees of a check. Surplus sets `status` from the findings: a checker cannot claim it."""

    status: Literal["ready", "needs_user", "not_checked"]
    summary: str
    points: list[CheckPoint] = Field(default_factory=list)
    fixed: list[str] = Field(default_factory=list)
    problems: list[str] = Field(default_factory=list)
    spent_pct: float | None = Field(default=None, description="Its share of the run's estimated spend, in pp")


def judge(found: CheckReport, tests: str) -> Check:
    """Ready only when every point was tried and met, nothing is left to say and the tests do not fail."""
    ready = all(p.result == "met" for p in found.points) and not found.problems and tests != "fail"
    return Check(
        status="ready" if ready else "needs_user",
        **found.model_dump(include={"summary", "points", "fixed", "problems"}),
    )


def report_json_schema() -> dict[str, object]:
    return RunReport.model_json_schema()


_FENCE = re.compile(r"```(?:json)?\s*\n(.*?)\n```", re.DOTALL)


def _candidates(text: str) -> list[str]:
    """JSON-looking chunks, last first: fenced blocks, then balanced {...} objects containing "summary"."""
    found = [m.group(1) for m in _FENCE.finditer(text)]
    depth = 0
    start = -1
    in_str = False
    esc = False
    for i, ch in enumerate(text):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"' and depth > 0:
            in_str = True
        elif ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}" and depth > 0:
            depth -= 1
            if depth == 0 and '"summary"' in text[start : i + 1]:
                found.append(text[start : i + 1])
    return list(reversed(found))


@dataclass(frozen=True)
class Extraction:
    report: RunReport | None
    error: str | None


def extract_report(text: str) -> Extraction:
    """Find the last valid report JSON in the agent's final message."""
    return Extraction(*_extract(text, RunReport))


def extract_check(text: str) -> tuple[CheckReport | None, str | None]:
    """The checker's findings, or why there are none."""
    return _extract(text, CheckReport)


def _extract[T: BaseModel](text: str, model: type[T]) -> tuple[T | None, str | None]:
    if not text.strip():
        return None, "the final message is empty"
    last_error = 'no JSON block with a "summary" field found'
    for chunk in _candidates(text):
        try:
            data = json.loads(chunk)
        except json.JSONDecodeError as exc:
            last_error = f"invalid JSON: {exc.msg} (line {exc.lineno})"
            continue
        try:
            return model.model_validate(data), None
        except ValidationError as exc:
            first = exc.errors()[0]
            loc = ".".join(str(p) for p in first["loc"])
            last_error = f"report does not match the schema: {loc}: {first['msg']}"
    return None, last_error


def repair_prompt(error: str) -> str:
    return (
        "Your final message did not contain a valid report: "
        f"{error}. Reply with ONLY the report as one ```json fenced block that matches the schema "
        "from the run rules (summary, done, not_done, tests, questions, next_suggestions, and `media` if you "
        "handed over files). "
        "Do not run any tools."
    )


def fallback_report(commits: list[str], files_changed: list[str], verified_tests: str) -> RunReport:
    """Used when the agent's report is missing and the repair turn failed too."""
    n = len(commits)
    files = ", ".join(files_changed[:10]) + (" …" if len(files_changed) > 10 else "")
    summary = "The agent did not return a valid report; this one was generated from the branch. " + (
        f"{n} commit(s); files changed: {files or 'none'}." if n else "No commits were made."
    )
    tests: Literal["pass", "fail", "none"] = verified_tests if verified_tests in ("pass", "fail") else "none"  # type: ignore[assignment]
    return RunReport(summary=summary, done=[_one_line(c, 200) for c in commits[:20]], tests=tests)


ReportSource = Literal["agent", "repaired", "fallback"]


@dataclass(frozen=True)
class RunFacts:
    """What Surplus itself observed about a run (as opposed to what the agent claims)."""

    run_id: str
    project_id: str
    task_id: str | None
    task_title: str | None
    model: str
    branch: str | None
    started_at: datetime | None
    ended_at: datetime | None
    state: str
    exit_reason: str | None
    verified_tests: str  # pass | fail | none | error
    spent_pct_est: float | None
    commits: int
    report_source: ReportSource


def _list(items: list[str]) -> str:
    return "\n".join(f"- {_one_line(i, 500)}" for i in items) if items else "_none_"


def _media_lines(run_id: str, items: list[Media], indent: str = "") -> list[str]:
    return [
        f"{indent}- [{m.file}](media/{run_id}/{m.file})"
        + (f" — {m.caption}" if m.caption else "")
        + (f" (option: {_one_line(m.option)})" if m.option else "")
        for m in items
    ]


CHECK_LABELS = {
    "ready": "ready",
    "needs_user": "needs you",
    "not_checked": "not checked",
    "met": "met",
    "not_met": "not met",
}


def _check_lines(check: Check) -> list[str]:
    points = [
        f"{CHECK_LABELS[p.result]}: {p.point}" + (f" — {p.proof}" if p.proof else "") for p in check.points
    ]
    lines = ["## Check", "", f"**{CHECK_LABELS[check.status]}** — {_one_line(check.summary, MAX_TEXT)}", ""]
    for title, items in (("", points), ("Fixed by the checker:", check.fixed), ("Problems:", check.problems)):
        if items:
            lines += [*([title, ""] if title else []), _list(items), ""]
    return lines


def render_run_md(
    facts: RunFacts, report: RunReport, test_output: str = "", check: Check | None = None
) -> str:
    """Human-readable `.surplus/runs/<stamp>-<id>.md`."""

    def fmt(dt: datetime | None) -> str:
        return dt.strftime("%Y-%m-%d %H:%M UTC") if dt else "—"

    lines = [
        f"# Run {facts.run_id}"
        + (f" · {facts.task_id} {_one_line(facts.task_title or '', 120)}" if facts.task_id else ""),
        "",
        f"- Project: `{facts.project_id}` · model: {facts.model} · branch: `{facts.branch or '—'}`",
        f"- Started: {fmt(facts.started_at)} · ended: {fmt(facts.ended_at)}",
        f"- Outcome: {facts.state}" + (f" ({facts.exit_reason})" if facts.exit_reason else ""),
        f"- Tests (run by Surplus): **{facts.verified_tests}** · agent says: {report.tests}",
        f"- Commits: {facts.commits}"
        + (
            f" · est. spend: {facts.spent_pct_est:.1f} pp of the 5-hour window"
            if facts.spent_pct_est is not None
            else ""
        ),
        f"- Report source: {facts.report_source}",
        "",
        "## Summary",
        "",
        report.summary.strip(),
        "",
        *([*_media_lines(facts.run_id, report.media), ""] if report.media else []),
        *(_check_lines(check) if check else []),
        "## Done",
        "",
        _list(report.done),
        "",
        "## Not done",
        "",
        _list(report.not_done),
        "",
        "## Questions",
        "",
    ]
    if report.questions:
        for q in report.questions:
            lines.append(f"- **{q.id}** {_one_line(q.text, 1000)}")
            lines.extend(f"  - {_one_line(o, 300)}" for o in q.options)
            if q.recommended:
                lines.append(f"  - recommended: {_one_line(q.recommended, 300)}")
            lines.extend(_media_lines(facts.run_id, q.media, "  "))
    else:
        lines.append("_none_")
    lines += ["", "## Suggestions", ""]
    if report.next_suggestions:
        lines.extend(
            f"- (~{s.size}{', after ' + ', '.join(s.after) if s.after else ''}) {s.title}"
            + (f" — {_one_line(s.why, 500)}" if s.why else "")
            for s in report.next_suggestions
        )
    else:
        lines.append("_none_")
    if test_output.strip():
        tail = test_output.strip()[-4000:]
        fence = "````" if "```" in tail else "```"
        lines += ["", "## Test output (tail)", "", fence, tail, fence]
    return "\n".join(lines) + "\n"

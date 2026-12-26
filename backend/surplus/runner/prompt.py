"""Prompt composition for one run (plan §8.2) — pure: snapshot + task in, two strings out."""

from __future__ import annotations

import json
import re
import textwrap
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from jinja2 import DictLoader, Environment, StrictUndefined

from surplus.projects.backlog import BacklogItem
from surplus.projects.documents import Decision, Goal
from surplus.projects.references import Reference
from surplus.projects.repo import FeedbackFormat
from surplus.runner import media
from surplus.runner.container import MEDIA, REFERENCES

PROMPTS_DIR = Path(__file__).parent / "prompts"
MAX_DECISIONS = 15
MAX_SUGGESTIONS = 2  # new ideas per run: more than the user can read is noise (ADR 0068)
MAX_KNOWN_TASKS = 120
MAX_RECENT_RUNS = 3
MAX_REFERENCES = 30
MAX_REFERENCE_NOTE = 300
# Where agents save the visuals of a question (ADR 0051): the folder whose listed files the dashboard shows
# (ADR 0056). None switches visuals off: agents then ask in text whatever the project's setting.
MEDIA_DIR: str | None = MEDIA

# Read once, at import: a merge into Surplus's own source changes the files under a running server, and its
# older code in memory cannot render newer templates. Includes resolve from here too.
_TEMPLATES = {f.name: f.read_text(encoding="utf-8") for f in PROMPTS_DIR.glob("*.j2")}

_env = Environment(
    loader=DictLoader(_TEMPLATES),
    undefined=StrictUndefined,
    keep_trailing_newline=True,
    autoescape=False,  # noqa: S701 - renders Markdown for the CLI, never HTML
)

REPORT_EXAMPLE = {
    "summary": "One paragraph: what changed and why.",
    "done": ["Implemented …", "Added tests for …"],
    "not_done": ["What is still missing"],
    "tests": "pass",
    "questions": [
        {"id": "Q1", "text": "Should …?", "options": ["A …", "B …"], "recommended": "A"},
    ],
    "next_suggestions": [{"title": "Follow-up task", "why": "Because …", "size": "S", "after": []}],
}


CHECK_EXAMPLE = {
    "summary": "The page shows the birds, but not the date.",
    "points": [
        {
            "point": "The page lists every bird",
            "result": "met",
            "proof": "Opened it with 3 birds; all 3 are there.",
        },
        {"point": "Each bird has a date", "result": "not_met", "proof": "The date column stays empty."},
    ],
    "fixed": ["…"],
    "problems": ["…"],
    "media": [{"file": "check-page.png", "caption": "The page with 3 birds"}],
}


# A file name, not a bare extension or a pattern: "docs/demo.mp4" counts; ".mp4", "*.mp4" and "demo.mp4.py"
# do not.
_VIDEO_RE = re.compile(
    r"""[^\s./*(,`"']\.(?:mp4|m4v|mov|webm|mkv|avi|mpe?g|ogv|wmv)(?![\w/]|\.\w)""", re.IGNORECASE
)


@dataclass(frozen=True)
class RunPrompt:
    prompt: str
    system_append: str


@dataclass(frozen=True)
class CheckInput:
    """What a checker is told about the finished work (ADR 0064): facts, not the first agent's claims."""

    base_sha: str
    tests: str  # pass | fail | none
    test_output: str
    max_turns: int


def decision_lines(decisions: list[Decision], task_id: str) -> list[str]:
    """Decisions that mention the task first, then the most recent ones, as single lines."""

    def line(d: Decision) -> str:
        if d.question and d.answer:
            return f"{d.heading}: Q: {d.question} → A: {d.answer}"
        return f"{d.heading}: {' '.join(d.body.split())[:400]}"

    related = [d for d in decisions if task_id in d.heading or task_id in d.body]
    rest = [d for d in reversed(decisions) if d not in related]
    return [line(d) for d in [*related, *rest][:MAX_DECISIONS]]


def names_video(task: BacklogItem) -> bool:
    """Whether the task's own text names a video file (ADR 0052)."""
    return any(_VIDEO_RE.search(text) for text in (task.title, task.acceptance or "", *task.notes))


def references_for(files: Sequence[Reference], task_id: str) -> list[Reference]:
    """What a run on this task is told about: its own files, then the project's, never another task's."""
    return [f for f in files if f.task_id == task_id] + [f for f in files if f.task_id is None]


def _code(text: str) -> str:
    """As Markdown code, also when the text has backticks: a file may have any visible name."""
    fence = "`" * (max((len(m) for m in re.findall("`+", text)), default=0) + 1)
    pad = " " if "`" in text else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def _references_section(files: list[Reference], task_id: str) -> str:
    listed = files[:MAX_REFERENCES]
    left_out = files[MAX_REFERENCES:]
    folders = [f"{REFERENCES}/{task_id}"] if any(f.task_id for f in left_out) else []
    if any(f.task_id is None for f in left_out):
        folders.append(REFERENCES)

    def clip(note: str) -> str:
        return note if len(note) <= MAX_REFERENCE_NOTE else note[: MAX_REFERENCE_NOTE - 1].rstrip() + "…"

    return _env.get_template("references.md.j2").render(
        dir=REFERENCES,
        files=[
            {
                "path": _code("/".join(p for p in (REFERENCES, f.task_id, f.name) if p)),
                "type": f.media_type.partition(";")[0],
                "own": f.task_id is not None,
                "note": clip(f.note or ""),
            }
            for f in listed
        ],
        left_out=len(left_out),
        folders=" ".join(folders),
        clipped=any(len(f.note or "") > MAX_REFERENCE_NOTE for f in listed),
    )


def _extra_sections(files: Sequence[Reference], task_id: str, video: bool = False) -> str:
    """The reference files of this run (ADR 0059) and how to look at video; empty when there is neither."""
    own = references_for(files, task_id)
    sections = [_references_section(own, task_id)] if own else []
    if video or any(f.media_type.startswith("video/") for f in own):
        sections.append(_env.get_template("video.md.j2").render())
    return "\n".join(sections).rstrip()


_SUMMARY_RE = re.compile(r"^## Summary\s*\n(.*?)(?=^## |\Z)", re.MULTILINE | re.DOTALL)


def run_summary(name: str, text: str) -> str:
    m = _SUMMARY_RE.search(text)
    body = " ".join((m.group(1) if m else "").split())[:500]
    return f"{name.removesuffix('.md')}: {body or '(no summary)'}"


def compose(
    *,
    name: str,
    description: str,
    goals: list[Goal],
    task: BacklogItem,
    decisions: list[Decision],
    recent_runs: list[tuple[str, str]],
    branch: str,
    test_command: str | None,
    max_turns: int,
    split: bool = False,
    feedback_format: FeedbackFormat = "automatic",
    media_dir: str | None = None,
    references: Sequence[Reference] = (),
    check: CheckInput | None = None,
    backlog: Sequence[BacklogItem] = (),
) -> RunPrompt:
    """`recent_runs` is [(filename, markdown)] newest first; `references` may hold files of other tasks."""
    others = [i.title for i in backlog if not i.done and i.id != task.id]
    prompt = _env.get_template("run.md.j2").render(
        known_tasks=[" ".join(t.split())[:120] for t in others[-MAX_KNOWN_TASKS:]],
        name=name,
        description=description.strip() or "(no description)",
        goals=goals,
        task=task,
        notes="\n".join(task.notes),
        decisions=decision_lines(decisions, task.id),
        recent_runs=[run_summary(n, t) for n, t in recent_runs[:MAX_RECENT_RUNS]],
        split=split,
        check=_env.get_template("check.md.j2").render(
            branch=branch,
            base_sha=check.base_sha,
            tests=check.tests,
            test_command=test_command,
            test_output=textwrap.indent(check.test_output.strip()[-3000:], "    "),
            max_turns=check.max_turns,
            media_dir=MEDIA,
            example=json.dumps(CHECK_EXAMPLE, indent=2, ensure_ascii=False),
        )
        if check
        else None,
        extra=_extra_sections(references, task.id, names_video(task)),
    )
    rules = _env.get_template("rules.md.j2").render(
        branch=branch,
        task_id=task.id,
        test_command=test_command,
        suggest_tests=not any("test command" in t.lower() for t in [task.title, *others]),
        max_suggestions=None if split else MAX_SUGGESTIONS,
        max_turns=max_turns,
        feedback_format=feedback_format,
        media_dir=media_dir,
        handover_dir=MEDIA,
        handover_types=", ".join(t[1:] for t in media.MEDIA_TYPES),
        handover_files=media.MAX_FILES,
        handover_mb=media.MAX_FILE_BYTES // 1024**2,
        handover_html_mb=media.MAX_HTML_BYTES // 1024**2,
        handover_total_mb=media.MAX_TOTAL_BYTES // 1024**2,
        report_example=json.dumps(REPORT_EXAMPLE, indent=2, ensure_ascii=False),
    )
    return RunPrompt(prompt=prompt, system_append=rules)


def branch_name(task: BacklogItem) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", task.title.lower()).strip("-")[:40].rstrip("-")
    return f"surplus/{task.id}-{slug}" if slug else f"surplus/{task.id}"


def merge_prompt(
    task: BacklogItem,
    target: str,
    branch: str,
    files: list[str],
    summary: str,
    references: Sequence[Reference] = (),
) -> str:
    """The user message of a run that solves a merge conflict (ADR 0037)."""
    listed = "\n".join(f"- {f}" for f in files) or "- see `git status`"
    extra = _extra_sections(references, task.id)
    return (
        f"The user approved the finished work on {task.id} ({task.title}), but it conflicts with newer work "
        f"on `{target}`. A merge of that work (branch `{branch}`) into the newer code is already started in "
        f"/workspace, with conflict markers in:\n{listed}\n\n"
        f"What the approved work does: {summary or '(no summary)'}\n\n"
        "Finish this merge:\n"
        "1. Read both sides (`git log`, `git diff`, `git show`) until you know what each one is for.\n"
        "2. Resolve every conflict so that both keep working. Never drop one side to make it go away.\n"
        "3. Change only the files with conflicts, unless the combined code needs a small fix elsewhere. Add "
        "no features and no clean-ups.\n"
        "4. Run the tests, `git add` the files, and conclude the merge with `git commit --no-edit`. Do "
        "not abort the merge, rebase or squash.\n\n"
        "If both sides truly cannot be combined, stop and explain it in `questions`. End with the report "
        "JSON block as the rules describe: `summary` says in plain words how you combined them; leave "
        "`next_suggestions` empty." + (f"\n\n{extra}" if extra else "")
    )


STOP_EXPLANATIONS = {
    "budget_exhausted": "it reached the 5-hour hard stop",
    "max_turns": "it used all its turns",
    "timeout": "it reached the wall-clock limit",
    "user_active": "the user started working and has priority",
    "paused": "the user paused Surplus",
}


def continuation_prompt(
    task: BacklogItem,
    exit_reason: str,
    cap_five_hour_pct: float,
    max_turns: int,
    references: Sequence[Reference] = (),
) -> str:
    """The user message that resumes a stopped run's session after the user allowed it to continue."""
    extra = _extra_sections(references, task.id)
    why = STOP_EXPLANATIONS.get(exit_reason, "it was stopped")
    return (
        f"Your previous run on {task.id} was stopped because {why}. Surplus committed and tested what you "
        "had (any uncommitted files were committed for you), and the user has now allowed you to continue: "
        f"the 5-hour hard stop for this continuation is {cap_five_hour_pct:.0f}%, and you have {max_turns} "
        "more turns. Check `git log` and `git status`, continue the task from where you stopped, commit your "
        "work, and end with the report JSON block exactly as the rules describe. The report covers the whole "
        "task, including what the previous run did." + (f"\n\n{extra}" if extra else "")
    )

"""Project operations used by the API. Every write goes to the Markdown files first, then re-indexes."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from surplus import review
from surplus.files import MissingError
from surplus.projects import backlog as bl
from surplus.projects import documents, frontmatter, references, repo
from surplus.projects.registry import ProjectRegistry


class NotFoundError(KeyError):
    pass


@dataclass(frozen=True)
class ProposedTask:
    project_id: str
    project_name: str
    task_id: str
    title: str
    size: str | None


@dataclass(frozen=True)
class NewTask:
    title: str
    priority: int = 2
    size: bl.Size | None = None
    acceptance: str | None = None
    after: tuple[str, ...] = ()  # tasks it waits for: "T-012", or "#2" for the second task added with it


class InvalidDocumentError(ValueError):
    def __init__(self, message: str, line: int | None = None) -> None:
        self.line = line
        super().__init__(message)


@dataclass
class ProjectService:
    registry: ProjectRegistry
    home: Path
    protected: tuple[Path, ...]
    on_new_watch_dir: Callable[[], None] = lambda: None

    # ------------------------------------------------------------------ lookup

    def folder(self, project_id: str) -> Path:
        path = self.registry.path_of(project_id)
        if path is None:
            raise NotFoundError(project_id)
        return path

    def snapshot(self, project_id: str) -> repo.ProjectSnapshot:
        return repo.load(self.folder(project_id))

    def proposed(self) -> list[ProposedTask]:
        """Open tasks an agent proposed that the user has not accepted, in active projects (backlog order)."""
        out: list[ProposedTask] = []
        for row in self.registry.rows(include_missing=False):
            if row.status != repo.ProjectStatus.ACTIVE.value:
                continue
            try:
                snap = self.snapshot(row.id)
            except Exception:  # noqa: S112 - an unreadable project offers nothing; the dashboard shows why
                continue
            if snap.backlog is None:
                continue
            name = snap.meta.name if snap.meta else row.id
            out.extend(
                ProposedTask(row.id, name, item.id, item.title, item.size.value if item.size else None)
                for item in snap.backlog.items
                if item.proposed and not item.done
            )
        return out

    # ------------------------------------------------------------------ reference files (ADR 0057)

    def begin_reference(
        self, project_id: str, name: str, task_id: str | None, size: int | None
    ) -> references.Upload:
        """Start storing a reference file; `size` is what the sender announced. The task must exist."""
        folder = self.folder(project_id)
        if task_id is not None:
            backlog = repo.load(folder).backlog
            if backlog is None:
                raise InvalidDocumentError("fix backlog.md first: its tasks cannot be read")
            if all(i.id != task_id for i in backlog.items):
                raise MissingError(f"there is no task {task_id}")
        return references.Upload(folder, name, task_id, size)

    # ------------------------------------------------------------------ create

    def create(
        self, spec: repo.NewProject, existing_path: Path | None, git_init: bool
    ) -> repo.ProjectSnapshot:
        pid = repo.slugify(spec.name)
        if self.registry.path_of(pid) is not None:
            raise FileExistsError(f"a project with id {pid!r} already exists")
        if existing_path is None:
            folder = self.registry.root / pid
            if folder.exists() and any(folder.iterdir()):
                raise FileExistsError(f"{folder} already exists and is not empty")
            git_init = True
        else:
            folder = repo.check_path_safe(existing_path, self.home, self.protected)
            if not folder.is_dir():
                raise FileNotFoundError(f"{folder} is not an existing folder")
        repo.check_path_safe(folder, self.home, self.protected)
        snap = repo.create(folder, spec, git_init_if_needed=git_init, project_id=pid)
        references.keep_out_of_git(folder, create=True)
        outside_root = folder.parent != self.registry.root.resolve()
        self.registry.index(folder, registered=outside_root)
        self.on_new_watch_dir()
        return snap

    # ------------------------------------------------------------------ whole-file edits

    def write_doc(self, project_id: str, doc: repo.DocName, text: str, base_hash: str) -> str:
        folder = self.folder(project_id)
        validate_doc(doc, text, project_id)
        if doc is repo.DocName.DECISIONS:
            current, _ = repo.ProjectFiles(folder).read(doc)
            if not text.startswith(current):
                raise InvalidDocumentError("decisions.md is append-only: existing entries cannot be changed")
        new_hash = repo.ProjectFiles(folder).write(doc, text, base_hash)
        self.registry.index(folder)
        return new_hash

    def write_description(self, project_id: str, body: str, base_hash: str) -> str:
        """Replace the prose of project.md and keep its front matter (the settings) byte for byte.

        Used for drafts from the help chat (ADR 0023): a description proposal can never change a setting.
        """
        folder = self.folder(project_id)
        files = repo.ProjectFiles(folder)
        text, current = files.read(repo.DocName.PROJECT)
        if current != base_hash:
            raise repo.ConflictError(current)
        try:
            fm = frontmatter.parse(text)
        except frontmatter.FrontMatterError as exc:
            raise InvalidDocumentError(f"project.md cannot be read: {exc}", exc.line) from exc
        prose = body.strip()
        if prose.startswith("---"):
            raise InvalidDocumentError("a description cannot contain front matter; settings stay as they are")
        if not prose:
            raise InvalidDocumentError("the description is empty")
        fm.body = "\n" + prose + "\n"
        fm.closing_newline = True
        new_text = fm.render()
        validate_doc(repo.DocName.PROJECT, new_text, project_id)
        new_hash = files.write(repo.DocName.PROJECT, new_text, base_hash)
        self.registry.index(folder)
        return new_hash

    # ------------------------------------------------------------------ settings (front matter)

    def update_settings(self, project_id: str, changes: dict[str, frontmatter.Scalar], base_hash: str) -> str:
        folder = self.folder(project_id)
        files = repo.ProjectFiles(folder)
        text, current = files.read(repo.DocName.PROJECT)
        if current != base_hash:
            raise repo.ConflictError(current)
        fm = frontmatter.parse(text)
        for key, value in changes.items():
            if key == "id":
                raise InvalidDocumentError("the project id cannot be changed")
            fm.set(key, value)
        new_text = fm.render()
        validate_doc(repo.DocName.PROJECT, new_text, project_id)
        new_hash = files.write(repo.DocName.PROJECT, new_text, base_hash)
        self.registry.index(folder)
        return new_hash

    # ------------------------------------------------------------------ backlog operations

    def _edit_backlog(self, project_id: str, base_hash: str, fn: Callable[[bl.Backlog], None]) -> str:
        folder = self.folder(project_id)
        files = repo.ProjectFiles(folder)
        text, current = files.read(repo.DocName.BACKLOG)
        if current != base_hash:
            raise repo.ConflictError(current)
        try:
            doc = bl.parse(text)
        except bl.BacklogError as exc:
            raise InvalidDocumentError(f"fix backlog.md first: {exc.message}", exc.line) from exc
        doc.used_number = references.highest_task(folder)  # a new task never gets a deleted task's files
        try:
            fn(doc)
            doc.check_dependencies()
        except (KeyError, ValueError) as exc:
            raise InvalidDocumentError(str(exc)) from exc
        new_hash = files.write(repo.DocName.BACKLOG, doc.render(), base_hash)
        self.registry.index(folder)
        return new_hash

    def edit_backlog_latest(self, project_id: str, fn: Callable[[bl.Backlog], None], retries: int = 3) -> str:
        """Apply `fn` to the current backlog.md, re-reading and re-applying on a concurrent edit.

        For Surplus's own edits (run results), where there is no editor-held base hash to protect.
        """
        files = repo.ProjectFiles(self.folder(project_id))
        for _ in range(retries):
            _, current = files.read(repo.DocName.BACKLOG)
            try:
                return self._edit_backlog(project_id, current, fn)
            except repo.ConflictError:
                continue
        raise repo.ConflictError(files.read(repo.DocName.BACKLOG)[1])

    def add_task(
        self,
        project_id: str,
        base_hash: str,
        title: str,
        priority: int,
        size: bl.Size | None,
        acceptance: str | None,
        proposed: bool = False,
        after: tuple[str, ...] = (),
    ) -> str:
        task = NewTask(title, priority, size, acceptance, after)

        def fn(doc: bl.Backlog) -> None:
            _append(doc, [task], proposed)

        return self._edit_backlog(project_id, base_hash, fn)

    def add_decisions(
        self, project_id: str, decided: Sequence[tuple[str, str]], ref: str, retries: int = 3
    ) -> None:
        """Append (question, answer) pairs to the newest decisions.md. `ref` ends their headings."""
        files = repo.ProjectFiles(self.folder(project_id))
        for _ in range(retries):  # the file may change between read and write (an editor, another answer)
            text, current = files.read(repo.DocName.DECISIONS)
            updated = text or documents.NEW_DECISIONS
            for question, answer in decided:
                updated = documents.append_decision(updated, self.registry.clock.now(), question, answer, ref)
            try:
                self.write_doc(project_id, repo.DocName.DECISIONS, updated, current)
                return
            except repo.ConflictError:
                continue
        raise repo.ConflictError(files.read(repo.DocName.DECISIONS)[1])

    def add_tasks(
        self, project_id: str, tasks: list[NewTask], decided: Sequence[tuple[str, str]] = ()
    ) -> list[str]:
        """Add several tasks in one edit, all or none, and return their ids (help-chat drafts, ADR 0039).

        Adding overwrites nothing, so it goes on top of the newest backlog.md instead of needing a base hash.
        What the user decided goes to decisions.md under their ids, so every run on them gets it (ADR 0065).
        """
        ids: list[str] = []

        def fn(doc: bl.Backlog) -> None:
            ids[:] = [i.id for i in _append(doc, tasks)]

        self.edit_backlog_latest(project_id, fn)
        if decided:
            self.add_decisions(project_id, decided, ", ".join(ids))
        return ids

    def add_links(self, project_id: str, links: Sequence[tuple[str, str]]) -> str:
        """Let tasks wait for others, all or none: (task, the task it waits for)."""

        def fn(doc: bl.Backlog) -> None:
            for task_id, first in links:
                item = doc.get(task_id)
                if first not in item.after:
                    item.after.append(first)
                item.validate()

        return self.edit_backlog_latest(project_id, fn)

    def update_task(self, project_id: str, task_id: str, base_hash: str, **fields: object) -> str:
        def fn(doc: bl.Backlog) -> None:
            item = doc.get(task_id)
            if "title" in fields:
                item.title = " ".join(str(fields["title"]).split())
            if "priority" in fields:
                item.priority = int(str(fields["priority"]))
            if "size" in fields:
                item.size = bl.Size(str(fields["size"])) if fields["size"] else None
            if "done" in fields:
                item.done = bool(fields["done"])
            if "acceptance" in fields:
                acc = fields["acceptance"]
                item.acceptance = " ".join(str(acc).split()) if acc and str(acc).strip() else None
            if "proposed" in fields:
                flags = [f for f in item.flags if f != "proposed"]
                item.flags = [*flags, "proposed"] if fields["proposed"] else flags
            if "blocked" in fields:
                flags = [f for f in item.flags if f != "blocked"]
                item.flags = [*flags, "blocked"] if fields["blocked"] else flags
            if "after" in fields:
                refs = fields["after"] or []
                item.after = [str(r) for r in refs] if isinstance(refs, (list, tuple)) else []
            item.validate()

        return self._edit_backlog(project_id, base_hash, fn)

    def delete_task(self, project_id: str, task_id: str, base_hash: str) -> str:
        def fn(doc: bl.Backlog) -> None:
            doc.remove(task_id)

        return self._edit_backlog(project_id, base_hash, fn)

    def reorder_tasks(self, project_id: str, ids: list[str], base_hash: str) -> str:
        return self._edit_backlog(project_id, base_hash, lambda doc: doc.reorder(ids))

    def decide_proposals(
        self, project_id: str, ids: list[str], action: Literal["accept", "delete"], base_hash: str
    ) -> str:
        """Accept or delete several proposals in one edit. Any other id stops all of it."""

        def fn(doc: bl.Backlog) -> None:
            open_proposals = {i.id for i in doc.items if i.proposed and not i.done}
            wanted = list(dict.fromkeys(ids))
            if other := [i for i in wanted if i not in open_proposals]:
                raise ValueError(f"nothing was changed: not an open proposal: {', '.join(other)}")
            for task_id in wanted:
                if action == "accept":
                    review.accept(doc, task_id)
            if action == "delete":
                doc.remove(*wanted)  # together: they may wait for each other

        return self._edit_backlog(project_id, base_hash, fn)


def _append(doc: bl.Backlog, tasks: list[NewTask], proposed: bool = False) -> list[bl.BacklogItem]:
    items = [
        doc.add(
            bl.BacklogItem(
                id=doc.next_id(),
                title=" ".join(task.title.split()),
                priority=task.priority,
                size=task.size,
                acceptance=" ".join((task.acceptance or "").split()) or None,
                flags=["proposed"] if proposed else [],
            )
        )
        for task in tasks
    ]
    ids = [i.id for i in items]
    for item, task in zip(items, tasks, strict=True):  # now that every new task has its id
        item.after = list(dict.fromkeys(bl.resolve_ref(ref, ids) for ref in task.after))
        item.validate()
    return items


def validate_doc(doc: repo.DocName, text: str, project_id: str) -> None:
    """Reject a whole-file edit that the parsers would not accept, with the offending line when known."""
    if doc is repo.DocName.PROJECT:
        try:
            fm = frontmatter.parse(text)
        except frontmatter.FrontMatterError as exc:
            raise InvalidDocumentError(str(exc), exc.line) from exc
        try:
            meta = repo.ProjectMeta.model_validate(fm.values)
        except ValueError as exc:
            raise InvalidDocumentError(f"invalid settings: {exc}") from exc
        if meta.id != project_id:
            raise InvalidDocumentError("the project id cannot be changed")
    elif doc is repo.DocName.BACKLOG:
        try:
            bl.parse(text)
        except bl.BacklogError as exc:
            raise InvalidDocumentError(exc.message, exc.line) from exc

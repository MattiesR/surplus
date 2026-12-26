"""Host-side git operations for runs (ADR 0006).

Trust boundary: these functions run git on the host **only** in the user's project repository (trusted
config) or in a run clone *before* the agent has touched it. Once the agent has run, its clone is
untrusted: a planted `core.fsmonitor`, hook or alias could execute code, so every command that reads the
agent's clone runs inside the run container (see `service.py`). Bringing the agent's branch back uses
`git fetch` from the clone, which runs `upload-pack` there; git ignores repository-level
`uploadpack.packObjectsHook` precisely so that fetching from an untrusted local repo is safe.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

GIT_TIMEOUT = 120
# Fixed identity and no prompts for commands Surplus runs itself.
_BASE = [
    "git",
    "-c",
    "core.hooksPath=/dev/null",
    "-c",
    "credential.helper=",
    "-c",
    "protocol.file.allow=always",
]


class GitError(RuntimeError):
    pass


def _names(files: list[str]) -> str:
    return ", ".join(files[:5]) + (f" and {len(files) - 5} more" if len(files) > 5 else "")


class MergeConflictError(GitError):
    """The run and newer commits changed the same lines."""

    def __init__(self, target: str, files: list[str]) -> None:
        super().__init__(f"it conflicts with newer work on {target} in {_names(files)}")
        self.files = files


class LocalChangesError(GitError):
    """The merge needs files that hold uncommitted work of the user, and the two do not simply combine."""

    def __init__(self, files: list[str]) -> None:
        super().__init__(f"you have uncommitted changes in files this work also changes: {_names(files)}")
        self.files = files


def _env() -> dict[str, str]:
    """A minimal environment: the user's global git config applies (it is trusted), nothing else leaks in."""
    env = {"GIT_TERMINAL_PROMPT": "0", "PATH": "/usr/bin:/bin:/usr/local/bin", "HOME": str(Path.home())}
    if "GIT_CONFIG_GLOBAL" in os.environ:
        env["GIT_CONFIG_GLOBAL"] = os.environ["GIT_CONFIG_GLOBAL"]
    return env


def git(repo: Path, *args: str, timeout: float = GIT_TIMEOUT, check: bool = True) -> str:
    proc = subprocess.run(
        [*_BASE, "-C", str(repo), *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        env=_env(),
    )
    if check and proc.returncode != 0:
        raise GitError(f"git {' '.join(args[:3])}: {(proc.stderr or proc.stdout).strip()[-400:]}")
    return proc.stdout


@dataclass(frozen=True)
class RepoState:
    head_sha: str | None  # None = no commits yet
    branch: str | None  # None = detached HEAD
    dirty_files: list[str]


def repo_state(repo: Path) -> RepoState:
    """HEAD, current branch, and tracked files with uncommitted changes (`.surplus/` is ignored)."""
    head = git(repo, "rev-parse", "--verify", "--quiet", "HEAD", check=False).strip() or None
    branch = git(repo, "symbolic-ref", "--quiet", "--short", "HEAD", check=False).strip() or None
    status = (
        git(repo, "status", "--porcelain=v1", "--untracked-files=no", "--no-renames", "-z") if head else ""
    )
    dirty = [e[3:] for e in status.split("\0") if len(e) > 3]
    dirty = [p for p in dirty if not p.startswith(".surplus/")]
    return RepoState(head, branch, dirty)


_SHA = re.compile(r"[0-9a-f]{40}")


def branch_exists(repo: Path, branch: str) -> bool:
    return bool(git(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", check=False).strip())


def unique_branch(repo: Path, base_name: str) -> str:
    name = base_name
    n = 2
    while branch_exists(repo, name):
        name = f"{base_name}-{n}"
        n += 1
    return name


def snapshot_bundle(repo: Path, dest: Path) -> None:
    """`git bundle` of every ref: lets the user restore the repo even after the worst case (plan §9.2)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    git(repo, "bundle", "create", str(dest), "--all", timeout=600)


def clone_problem(repo: Path) -> str | None:
    """Why a run could not clone `repo`, or None. `git ls-remote` runs the same server side as `git clone`,
    including git's ownership check of the `.git` directory (run r1 failed on exactly that)."""
    proc = subprocess.run(
        [*_BASE, "ls-remote", "--quiet", str(repo), "HEAD"],
        capture_output=True,
        text=True,
        timeout=60,
        env=_env(),
        check=False,
    )
    if proc.returncode == 0:
        return None
    err = proc.stderr.strip()
    if "dubious ownership" in err:
        git_dir = repo / ".git"
        return (
            f"git refuses to read {git_dir} (owned by another user, e.g. on an NTFS mount); run: "
            f"git config --global --add safe.directory {git_dir}"
        )
    return f"the repository cannot be cloned: {err.splitlines()[-1] if err else proc.returncode}"


def prepare_clone(
    repo: Path, dest: Path, branch: str, existing: bool = False, start: str | None = None
) -> str:
    """Clone `repo` into `dest` (copied objects, no hardlinks, no remote) on a new `branch` from `start`
    (default: the project's HEAD), or, with `existing`, on the project's existing `branch` (a continuation
    picks up where its parent stopped).

    Returns the commit sha the clone starts from.
    """
    if dest.exists():
        raise GitError(f"{dest} already exists")
    dest.parent.mkdir(parents=True, exist_ok=True)
    for wait in (2, 0):  # once more: it broke off halfway before, for no lasting reason (run r222)
        proc = subprocess.run(
            [*_BASE, "clone", "--quiet", "--no-local", "--no-hardlinks", str(repo), str(dest)],
            capture_output=True,
            text=True,
            timeout=600,
            env=_env(),
        )
        if proc.returncode == 0:
            break
        shutil.rmtree(dest, ignore_errors=True)
        time.sleep(wait)
    if proc.returncode != 0:
        raise GitError(f"git clone: {proc.stderr.strip()[-1500:]}")
    if existing:
        git(dest, "checkout", "--quiet", "-B", branch, f"refs/remotes/origin/{branch}")
    git(dest, "remote", "remove", "origin")
    if not existing:
        git(dest, "checkout", "--quiet", "-b", branch, *([start] if start else []))
    return git(dest, "rev-parse", "HEAD").strip()


def fetch_branch(repo: Path, clone: Path, branch: str, update: bool = False) -> str | None:
    """Copy `branch` from the run clone into the project repo. Returns its sha, or None if it is missing.

    Never overwrites an existing branch in the project (the name was made unique before the run). With
    `update` (a continuation), an existing branch may only move forward: git refuses non-fast-forward updates
    because the refspec has no `+`.
    """
    if not update and branch_exists(repo, branch):
        raise GitError(f"branch {branch} already exists in the project")
    out = git(repo, "ls-remote", "--heads", str(clone), f"refs/heads/{branch}")
    if not out.strip():
        return None
    git(
        repo,
        "fetch",
        "--quiet",
        "--no-tags",
        "--no-write-fetch-head",
        str(clone),
        f"refs/heads/{branch}:refs/heads/{branch}",
    )
    return git(repo, "rev-parse", f"refs/heads/{branch}").strip()


def commits_between(repo: Path, base: str, branch: str) -> list[str]:
    out = git(repo, "log", "--format=%s", f"{base}..refs/heads/{branch}")
    return [line for line in out.splitlines() if line.strip()]


def files_between(repo: Path, base: str, branch: str) -> list[str]:
    ref = branch if branch.startswith("refs/") or _SHA.fullmatch(branch) else f"refs/heads/{branch}"
    out = git(repo, "diff", "--name-only", "-z", "--no-ext-diff", "--no-textconv", f"{base}...{ref}")
    return [f for f in out.split("\0") if f]


def diff(repo: Path, base: str, branch: str, max_bytes: int = 400_000) -> tuple[str, bool]:
    """Unified diff of the run's branch against its base. (text, truncated)."""
    out = git(
        repo,
        "diff",
        "--no-color",
        "--no-ext-diff",
        "--no-textconv",
        "--stat",
        "--patch",
        f"{base}...refs/heads/{branch}",
    )
    data = out.encode("utf-8", "replace")
    if len(data) <= max_bytes:
        return out, False
    return data[:max_bytes].decode("utf-8", "ignore"), True


def is_ancestor(repo: Path, older: str, newer: str) -> bool:
    proc = subprocess.run(
        [*_BASE, "-C", str(repo), "merge-base", "--is-ancestor", older, newer],
        capture_output=True,
        timeout=GIT_TIMEOUT,
        env=_env(),
    )
    return proc.returncode == 0


def merge_tree(repo: Path, ours: str, theirs: str, base: str | None = None) -> tuple[str, list[str]]:
    """Merge two commits without touching the working tree: (tree, files with conflicts)."""
    args = ["merge-tree", "--write-tree", "-z", "--name-only", "--no-messages"]
    proc = subprocess.run(
        [*_BASE, "-C", str(repo), *args, *([f"--merge-base={base}"] if base else []), ours, theirs],
        capture_output=True,
        text=True,
        timeout=GIT_TIMEOUT,
        env=_env(),
    )
    if proc.returncode not in (0, 1):
        raise GitError(f"git merge-tree: {proc.stderr.strip()[-400:]}")
    tree, *files = [x for x in proc.stdout.split("\0") if x]
    return tree, files


def merges_cleanly(repo: Path, target: str, branch: str) -> bool:
    """Whether `branch` still goes into `target` without conflicts; False when either is gone."""
    if not branch_exists(repo, target) or not branch_exists(repo, branch):
        return False
    return not merge_tree(repo, f"refs/heads/{target}", f"refs/heads/{branch}")[1]


def _operation_in_progress(repo: Path) -> bool:
    marks = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply")
    return any((repo / git(repo, "rev-parse", "--git-path", m).strip()).exists() for m in marks)


def _local_overlap(repo: Path, branch: str, dirty: list[str]) -> list[str]:
    """Files the branch changes that also hold work of the user which is in no commit."""
    changed = files_between(repo, "HEAD", branch)
    on_disk = [f for f in changed if os.path.lexists(repo / f)]
    # Without --exclude-standard, ignored files count too: git merge would overwrite those silently.
    loose = git(repo, "ls-files", "--others", "-z", "--", *on_disk).split("\0") if on_disk else []
    return sorted((set(dirty) | {f for f in loose if f}) & set(changed))


def save_local(repo: Path, branch: str, message: str) -> None:
    """Commit the user's own changes in the files `branch` also changes, and nothing else."""
    if _operation_in_progress(repo):
        raise GitError("the project is in the middle of a merge or rebase; finish or abort that first")
    if files := _local_overlap(repo, branch, repo_state(repo).dirty_files):
        git(repo, "add", "--force", "--", *files)
        git(repo, "commit", "--quiet", "--only", "-m", message, "--", *files)


def merge(repo: Path, branch: str, expected_branch: str | None, message: str) -> str:
    """Merge the run branch into the branch the run started from.

    Uncommitted work never blocks a merge that leaves it alone, and it stays uncommitted. Everything that can
    go wrong is found before a file changes: `MergeConflictError` when the commits conflict,
    `LocalChangesError` when the user's uncommitted work does.
    """
    state = repo_state(repo)
    target = expected_branch or state.branch
    if target is None:
        raise GitError("the project is on a detached HEAD; check out a branch first")
    if _operation_in_progress(repo):
        raise GitError("the project is in the middle of a merge or rebase; finish or abort that first")
    if not branch_exists(repo, target) or not branch_exists(repo, branch):
        raise GitError(f"branch {branch if branch_exists(repo, target) else target} no longer exists")
    ours, theirs = f"refs/heads/{target}", f"refs/heads/{branch}"
    old = git(repo, "rev-parse", ours).strip()
    if is_ancestor(repo, theirs, ours):  # merged by hand before
        return old
    checked_out = state.branch == target
    overlap = _local_overlap(repo, theirs, state.dirty_files) if checked_out else []
    tree, conflicts = merge_tree(repo, ours, theirs)
    if overlap:
        mine = git(repo, "stash", "create").strip()  # a commit object only; the files are not touched
        untracked = set(overlap) - set(state.dirty_files)
        merged = git(repo, "commit-tree", tree, "-p", old, "-m", "check").strip()
        if conflicts or untracked or merge_tree(repo, merged, mine, base=old)[1]:
            raise LocalChangesError(overlap)
    if conflicts:
        raise MergeConflictError(target, conflicts)
    if not checked_out:
        # Another branch is checked out: move the target branch only, the user's files stay as they are.
        if f"branch {ours}\n" in git(repo, "worktree", "list", "--porcelain"):
            raise GitError(f"{target} is checked out in another worktree; merge it there")
        sha = git(repo, "commit-tree", tree, "-p", old, "-p", theirs, "-m", message).strip()
        git(repo, "update-ref", "-m", message, ours, sha, old)
        return sha
    # Staged changes make git refuse any merge, so those are set aside and put back as well.
    staged = bool(git(repo, "diff", "--cached", "--name-only"))
    aside = ["--autostash"] if overlap or staged else []
    proc = subprocess.run(
        [*_BASE, "-C", str(repo), "merge", "--no-ff", "--no-edit", *aside, "-m", message, theirs],
        capture_output=True,
        text=True,
        timeout=GIT_TIMEOUT,
        env=_env(),
    )
    if proc.returncode != 0:
        if _operation_in_progress(repo):  # ours: there was none when we started
            git(repo, "merge", "--abort", check=False)
        raise GitError(f"merge failed and was undone: {(proc.stdout + proc.stderr).strip()[-400:]}")
    return git(repo, "rev-parse", "HEAD").strip()


def merged_commit(repo: Path, merge_sha: str) -> str | None:
    """The commit that `merge_sha` brought in; None when it is not a merge of two."""
    _, *parents = git(repo, "rev-list", "--parents", "--max-count=1", merge_sha).split()
    return parents[1] if len(parents) == 2 else None


def undo_merge(repo: Path, merge_sha: str, target: str, message: str) -> str:
    """Take a merge out of `target` again with a new commit. History stays, and so does all newer work: when
    that touches the same lines, nothing changes. Uncommitted work is left alone, as in `merge`."""
    state = repo_state(repo)
    if _operation_in_progress(repo):
        raise GitError("the project is in the middle of a merge or rebase; finish or abort that first")
    ours = f"refs/heads/{target}"
    if not branch_exists(repo, target) or not is_ancestor(repo, merge_sha, ours):
        raise GitError(f"that merge is not in {target}")
    old = git(repo, "rev-parse", ours).strip()
    tree, conflicts = merge_tree(repo, old, f"{merge_sha}^1", base=merge_sha)
    if conflicts:
        raise GitError(f"newer work on {target} builds on it, in {_names(conflicts)}")
    if tree == git(repo, "rev-parse", f"{old}^{{tree}}").strip():
        raise GitError(f"nothing of it is left in {target}")
    new = git(repo, "commit-tree", tree, "-p", old, "-m", message).strip()
    if state.branch != target:
        if f"branch {ours}\n" in git(repo, "worktree", "list", "--porcelain"):
            raise GitError(f"{target} is checked out in another worktree; undo it there")
        git(repo, "update-ref", "-m", message, ours, new, old)
        return new
    if overlap := _local_overlap(repo, new, state.dirty_files):
        raise LocalChangesError(overlap)
    aside = ["--autostash"] if git(repo, "diff", "--cached", "--name-only") else []
    git(repo, "merge", "--ff-only", "--quiet", *aside, new)
    return new


def begin_merge(clone: Path, sha: str, message: str) -> None:
    """Start merging `sha` in a fresh run clone and leave the conflicts for the agent. Only before the agent
    has touched the clone (ADR 0006)."""
    git(clone, "merge", "--no-ff", "--no-commit", "-m", message, sha, check=False)
    if not _operation_in_progress(clone):
        raise GitError("could not start the merge in the run clone")


def merge_leftovers(repo: Path, base: str, theirs: str, result: str) -> tuple[list[str], list[str]]:
    """Check an agent's merge of `theirs` into `base`: (files with conflict markers, files it changed beyond
    those with conflicts)."""
    tree, conflicts = merge_tree(repo, base, theirs)
    marked = git(repo, "grep", "-l", "-z", "-E", "^(<{7}|>{7}) ", result, "--", *conflicts, check=False)
    touched = git(repo, "diff", "--name-only", "--no-ext-diff", "--no-textconv", "-z", tree, result)
    extra = [f for f in touched.split("\0") if f and f not in conflicts]
    return [f.split(":", 1)[1] for f in marked.split("\0") if f], extra


def delete_branch(repo: Path, branch: str) -> None:
    if branch_exists(repo, branch):
        git(repo, "branch", "-D", branch)

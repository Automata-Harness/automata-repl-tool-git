"""Safe local Git REPL-Tool, including generic managed worktrees.

All Git calls are fixed argv templates executed without a shell. User input is
validated and passed as positional arguments after option terminators; no raw
command runner is exposed. Destructive or network-carrying operations are not
part of the surface.
"""

from __future__ import annotations

import os
import re
import signal
import subprocess
from pathlib import Path
from typing import Any, NoReturn

GIT = "git"
MARKER = ".automata"
WORKTREES = "worktrees"
DEFAULT_TIMEOUT = 10.0
MAX_OUTPUT_CHARS = 12000
NAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
REFUSED = frozenset(
    {
        "--force",
        "--force-with-lease",
        "--force-if-includes",
        "-f",
        "--mirror",
        "--hard",
        "--amend",
        "--no-verify",
        "rebase",
        "filter-branch",
        "reflog",
        "--prune",
        "reset",
        "clean",
        "stash",
        "push",
        "fetch",
        "pull",
        "clone",
        "filter-repo",
    }
)
_ENV_KEEP = (
    "PATH",
    "HOME",
    "XDG_CONFIG_HOME",
    "XDG_STATE_HOME",
    "USER",
    "LOGNAME",
    "TMPDIR",
    "GIT_AUTHOR_NAME",
    "GIT_AUTHOR_EMAIL",
    "GIT_AUTHOR_DATE",
    "GIT_COMMITTER_NAME",
    "GIT_COMMITTER_EMAIL",
    "GIT_COMMITTER_DATE",
    "GIT_CONFIG_GLOBAL",
    "GIT_CONFIG_SYSTEM",
)


def _fail(message: str) -> NoReturn:
    """Raise one refusal."""
    raise ValueError(message)


def _workspace() -> Path:
    """Return the canonical workspace root."""
    return Path.cwd().resolve()


def _inside(root: Path, path: Path) -> bool:
    """Whether path is root or below it."""
    return path == root or root in path.parents


def _safe_path(raw: str, *, label: str, must_exist: bool = False) -> Path:
    """Resolve one workspace-relative path and refuse escapes."""
    if not isinstance(raw, str) or not raw.strip() or "\x00" in raw:
        _fail(f"{label} must be a non-empty workspace-relative path")
    candidate_path = Path(raw)
    if candidate_path.is_absolute():
        _fail(f"{label} `{raw}` must be workspace-relative")
    root = _workspace()
    resolved = (root / candidate_path).resolve(strict=False)
    if not _inside(root, resolved):
        _fail(f"{label} `{raw}` is outside the workspace")
    if must_exist and not resolved.is_dir():
        _fail(f"{label} `{raw}` is not a directory inside the workspace")
    return resolved


def _relative(path: Path) -> str:
    """Render a path workspace-relative when possible."""
    root = _workspace()
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def _check_argv(argv: list[str]) -> None:
    """Refuse dangerous git tokens before spawning."""
    for token in argv:
        if token in REFUSED:
            _fail(f"git operation refused by name: `{token}`")


def _env(repo: Path, *, read_only: bool) -> dict[str, str]:
    """Build a stable, minimal environment for one git child."""
    env = {name: os.environ[name] for name in _ENV_KEEP if name in os.environ}
    env.update(
        {
            "LC_ALL": "C",
            "LANG": "C",
            "GIT_PAGER": "cat",
            "PAGER": "cat",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_LITERAL_PATHSPECS": "1",
            "GIT_OPTIONAL_LOCKS": "1" if read_only is False else "0",
        }
    )
    ceiling = _workspace().parent
    if str(ceiling) != str(repo):
        env["GIT_CEILING_DIRECTORIES"] = str(ceiling)
    return env


def _run(
    cwd: Path,
    args: list[str],
    *,
    read_only: bool = False,
    timeout: float = DEFAULT_TIMEOUT,
) -> subprocess.CompletedProcess[str]:
    """Run one fixed git argv in a child process group."""
    _check_argv(args)
    full = [GIT, "--no-pager", "-C", str(cwd), *args]
    process = subprocess.Popen(  # noqa: S603
        full,
        cwd=str(cwd),
        env=_env(cwd, read_only=read_only),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
        start_new_session=True,
    )
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except OSError:
            process.kill()
        stdout, stderr = process.communicate()
        _fail(f"git command timed out after {timeout:g}s: {' '.join(args)}")
    return subprocess.CompletedProcess(full, process.returncode, stdout, stderr)


def _must(
    cwd: Path,
    args: list[str],
    *,
    read_only: bool = False,
    timeout: float = DEFAULT_TIMEOUT,
) -> str:
    """Run git and return stdout or raise with its diagnostic."""
    completed = _run(cwd, args, read_only=read_only, timeout=timeout)
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip()
        _fail(f"git {' '.join(args)} failed ({completed.returncode}): {detail}")
    return completed.stdout


def _validate_rev(rev: object, *, label: str = "revision") -> str:
    """Validate a revision string, refusing option-looking values."""
    if not isinstance(rev, str) or not rev.strip() or any(ch.isspace() for ch in rev):
        _fail(f"{label} must be a non-empty revision without whitespace")
    if rev.startswith("-") or "\x00" in rev or "\n" in rev:
        _fail(f"{label} `{rev}` is not a safe revision")
    return rev


def _resolve_commit(repo: Path, rev: str, *, label: str = "revision") -> str:
    """Resolve one revision to a commit id."""
    rev = _validate_rev(rev, label=label)
    out = _must(
        repo,
        ["rev-parse", "--verify", "--end-of-options", f"{rev}^{{commit}}"],
        read_only=True,
    )
    return out.strip()


def _validate_branch(name: object) -> str:
    """Validate a local branch name."""
    if not isinstance(name, str) or not name.strip():
        _fail("branch name must be a non-empty string")
    if name.startswith("-") or any(ch.isspace() for ch in name) or "\x00" in name:
        _fail(f"branch name `{name}` is not safe")
    return name


def _validate_name(name: object) -> str:
    """Validate a managed worktree name."""
    if not isinstance(name, str) or not name or len(name) > 48:
        _fail("worktree name must be a non-empty string of at most 48 characters")
    if (
        not NAME_PATTERN.fullmatch(name)
        or ".." in name
        or name.endswith((".", ".lock"))
    ):
        _fail(
            f"worktree name `{name}` must be a lowercase slug using letters, digits, "
            "'.', '_' and '-', with no leading dot or dash and no '..'"
        )
    return name


def _discover_repo(path: str = ".") -> Path:
    """Resolve the workspace path to a repository/worktree top level."""
    target = _safe_path(path, label="path", must_exist=True)
    completed = _run(target, ["rev-parse", "--show-toplevel"], read_only=True)
    if completed.returncode != 0:
        _fail(f"path `{path}` is not a git repository inside the workspace")
    top = Path(completed.stdout.strip()).resolve()
    root = _workspace()
    if not _inside(root, top):
        _fail(f"repository `{path}` resolves outside the workspace")
    return top


def _repo_relative(repo: Path, raw: str, *, label: str = "path") -> str:
    """Resolve a workspace-relative filter path into a repo-relative literal path."""
    resolved = _safe_path(raw, label=label)
    if resolved != repo and repo not in resolved.parents:
        _fail(f"{label} `{raw}` is outside repository {_relative(repo)}")
    rel = os.path.relpath(resolved, repo).replace(os.sep, "/")
    return rel


def _path_list(repo: Path, paths: object, *, label: str = "paths") -> list[str]:
    """Validate an optional list of workspace-relative path filters."""
    if paths is None:
        return []
    if not isinstance(paths, list) or not all(isinstance(item, str) for item in paths):
        _fail(f"{label} must be a list of workspace-relative paths")
    return [_repo_relative(repo, item, label=label) for item in paths]


def _worktrees(repo: Path) -> list[dict[str, Any]]:
    """Parse git worktree list --porcelain -z."""
    out = _must(repo, ["worktree", "list", "--porcelain", "-z"], read_only=True)
    stanzas = [part for part in out.split("\0") if part]
    entries: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for raw in stanzas:
        # A blank field is a stanza separator in porcelain output.
        if not raw.strip():
            if current is not None:
                entries.append(current)
                current = None
            continue
        key, _, value = raw.partition(" ")
        if key == "worktree":
            if current is not None:
                entries.append(current)
            path = Path(value).resolve()
            current = {
                "path": path,
                "head": None,
                "branch": None,
                "detached": False,
                "bare": False,
                "locked": None,
                "prunable": None,
            }
        elif current is None:
            continue
        elif key == "HEAD":
            current["head"] = value
        elif key == "branch":
            current["branch"] = value.removeprefix("refs/heads/")
        elif key == "detached":
            current["detached"] = True
        elif key == "bare":
            current["bare"] = True
        elif key == "locked":
            current["locked"] = value or ""
        elif key == "prunable":
            current["prunable"] = value or ""
    if current is not None:
        entries.append(current)
    managed_root = (_workspace() / MARKER / WORKTREES).resolve()
    current_top = _must(repo, ["rev-parse", "--show-toplevel"], read_only=True).strip()
    current_path = Path(current_top).resolve()
    for index, entry in enumerate(entries):
        path = Path(str(entry["path"]))
        entry["is_main"] = index == 0
        entry["is_current"] = path == current_path
        entry["managed"] = managed_root in path.parents
        entry["outside_workspace"] = not _inside(_workspace(), path)
        entry["path"] = _relative(path)
    return entries


def repo_info(path: str = ".") -> dict[str, Any]:
    """Report repository top level, branch, HEAD, upstream and in-progress operation."""
    top = _discover_repo(path)
    branch_out = _run(top, ["rev-parse", "--abbrev-ref", "HEAD"], read_only=True)
    branch = branch_out.stdout.strip() if branch_out.returncode == 0 else None
    if branch == "HEAD":
        branch = None
    head_out = _run(top, ["rev-parse", "--verify", "HEAD"], read_only=True)
    head = head_out.stdout.strip() if head_out.returncode == 0 else None
    git_dir = Path(
        _must(top, ["rev-parse", "--absolute-git-dir"], read_only=True).strip()
    ).resolve()
    common = Path(
        _must(
            top,
            ["rev-parse", "--path-format=absolute", "--git-common-dir"],
            read_only=True,
        ).strip()
    ).resolve()
    upstream_out = _run(
        top,
        ["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"],
        read_only=True,
    )
    upstream = upstream_out.stdout.strip() if upstream_out.returncode == 0 else None
    ahead = behind = None
    if upstream is not None and upstream != "":
        counts = _must(
            top,
            ["rev-list", "--left-right", "--count", f"HEAD...{upstream}"],
            read_only=True,
        )
        parts = counts.strip().split()
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            ahead, behind = int(parts[0]), int(parts[1])
    operation = None
    for marker, name in (
        ("MERGE_HEAD", "merge"),
        ("REBASE_HEAD", "rebase"),
        ("CHERRY_PICK_HEAD", "cherry-pick"),
        ("REVERT_HEAD", "revert"),
        ("BISECT_LOG", "bisect"),
    ):
        if (git_dir / marker).exists():
            operation = name
            break
    if operation is None and (
        (git_dir / "rebase-merge").exists() or (git_dir / "rebase-apply").exists()
    ):
        operation = "rebase"
    status = _run(top, ["status", "--porcelain=v1", "-z"], read_only=True)
    dirty = bool(status.stdout) if status.returncode == 0 else None
    return {
        "path": path,
        "toplevel": _relative(top),
        "git_dir": str(git_dir),
        "common_dir": str(common),
        "is_linked_worktree": git_dir != common,
        "branch": branch,
        "head": head,
        "detached": branch is None and head is not None,
        "upstream": upstream,
        "ahead": ahead,
        "behind": behind,
        "operation": operation,
        "dirty": dirty,
    }


def status(path: str = ".", limit: int = 200) -> dict[str, Any]:
    """Report structured staged, unstaged, untracked and conflicted paths."""
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
        _fail("limit must be an integer between 1 and 1000")
    repo = _discover_repo(path)
    out = _must(
        repo,
        ["status", "--porcelain=v2", "--branch", "-z", "--untracked-files=all"],
        read_only=True,
    )
    tokens = out.split("\0")
    entries: list[dict[str, Any]] = []
    branch = head = upstream = None
    ahead = behind = None
    index = 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if not token:
            continue
        if token.startswith("# "):
            fields = token[2:].split(" ", 2)
            if fields[0] == "branch.oid" and len(fields) > 1:
                head = None if fields[1] == "(initial)" else fields[1]
            elif fields[0] == "branch.head" and len(fields) > 1:
                branch = None if fields[1] == "(detached)" else fields[1]
            elif fields[0] == "branch.upstream" and len(fields) > 1:
                upstream = fields[1]
            elif fields[0] == "branch.ab" and len(fields) > 1:
                pieces = fields[1].split()
                if len(pieces) == 2:
                    ahead = (
                        int(pieces[0].lstrip("+"))
                        if pieces[0].lstrip("+-").isdigit()
                        else None
                    )
                    behind = (
                        int(pieces[1].lstrip("-"))
                        if pieces[1].lstrip("+-").isdigit()
                        else None
                    )
            continue
        kind = token[0]
        if kind == "?":
            entries.append(
                {
                    "path": token[2:],
                    "kind": "untracked",
                    "index": None,
                    "worktree": None,
                }
            )
        elif kind == "!":
            entries.append(
                {"path": token[2:], "kind": "ignored", "index": None, "worktree": None}
            )
        elif kind == "1":
            parts = token.split(" ", 8)
            if len(parts) == 9:
                entries.append(
                    {
                        "path": parts[8],
                        "kind": "changed",
                        "index": parts[1][0],
                        "worktree": parts[1][1],
                    }
                )
        elif kind == "2":
            parts = token.split(" ", 9)
            original = tokens[index] if index < len(tokens) else None
            index += 1
            if len(parts) == 10:
                entries.append(
                    {
                        "path": parts[9],
                        "original_path": original,
                        "kind": "renamed",
                        "index": parts[1][0],
                        "worktree": parts[1][1],
                    }
                )
        elif kind == "u":
            parts = token.split(" ", 9)
            if len(parts) == 10:
                entries.append(
                    {
                        "path": parts[9],
                        "kind": "conflicted",
                        "index": parts[1][0],
                        "worktree": parts[1][1],
                    }
                )
    total = len(entries)
    kept = entries[:limit]
    return {
        "path": path,
        "branch": branch,
        "head": head,
        "upstream": upstream,
        "ahead": ahead,
        "behind": behind,
        "entries": kept,
        "clean": total == 0,
        "truncated": total > len(kept),
        "dropped": max(0, total - len(kept)),
    }


def log(
    path: str = ".",
    rev: str = "HEAD",
    limit: int = 20,
    paths: list[str] | None = None,
) -> dict[str, Any]:
    """List commits newest first with author, time and parents."""
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
        _fail("limit must be an integer between 1 and 200")
    repo = _discover_repo(path)
    resolved = _resolve_commit(repo, rev)
    filters = _path_list(repo, paths)
    args = [
        "log",
        f"--max-count={limit + 1}",
        "--format=%H%x00%h%x00%s%x00%an%x00%ae%x00%ct%x00%P%x1e",
        resolved,
    ]
    if filters:
        args.extend(["--", *filters])
    out = _must(repo, args, read_only=True)
    commits: list[dict[str, Any]] = []
    for record in out.split("\x1e"):
        record = record.strip("\n")
        if not record:
            continue
        fields = record.split("\0")
        if len(fields) != 7:
            continue
        commits.append(
            {
                "id": fields[0],
                "short_id": fields[1],
                "summary": fields[2],
                "author": fields[3],
                "email": fields[4],
                "committed_at": int(fields[5]) if fields[5].isdigit() else None,
                "parents": fields[6].split(),
            }
        )
    truncated = len(commits) > limit
    kept = commits[:limit]
    return {
        "path": path,
        "rev": rev,
        "commits": kept,
        "truncated": truncated,
        "dropped": len(commits) - len(kept),
    }


def _numstat(repo: Path, base_args: list[str]) -> list[dict[str, Any]]:
    """Parse git --numstat -z into change entries."""
    args = [*base_args, "--numstat", "-z"]
    completed = _run(repo, args, read_only=True)
    if completed.returncode != 0:
        return []
    tokens = completed.stdout.split("\0")
    entries: list[dict[str, Any]] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if not token:
            continue
        parts = token.split("\t")
        if len(parts) != 3:
            continue
        added, deleted, path = parts
        entry: dict[str, Any] = {
            "path": path,
            "additions": None if added == "-" else int(added),
            "deletions": None if deleted == "-" else int(deleted),
            "binary": added == "-",
        }
        if path == "" and index < len(tokens):
            entry["old_path"] = tokens[index]
            index += 1
            if index < len(tokens):
                entry["path"] = tokens[index]
                index += 1
        entries.append(entry)
    return entries


HUNK_HEADER = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def _git_path(raw: str) -> str | None:
    """Read one patch path, returning None for /dev/null."""
    value = raw.split("\t", 1)[0].strip()
    if value == "/dev/null":
        return None
    if value.startswith('"') and value.endswith('"') and len(value) >= 2:
        try:
            value = bytes(value[1:-1], "utf-8").decode("unicode_escape")
        except UnicodeDecodeError:
            value = value[1:-1]
    for prefix in ("a/", "b/"):
        if value.startswith(prefix):
            return value[len(prefix) :]
    return value


def _range(start: int, count: int) -> list[int] | None:
    """Return an inclusive changed range, or None when the hunk has no lines."""
    if count <= 0:
        return None
    return [start, start + count - 1]


def _parse_patch(patch: str, max_hunks: int) -> tuple[list[dict[str, Any]], bool]:
    """Read git -U0 patch text into per-file change records."""
    entries: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    total_hunks = 0
    hunk_lines = 0
    for raw in patch.splitlines():
        line = raw.rstrip("\r")
        if line.startswith("diff --git "):
            if current is not None:
                entries.append(current)
            rest = line[len("diff --git ") :]
            old_part, separator, new_part = rest.partition(" b/")
            old_path = old_part[2:] if old_part.startswith("a/") else old_part
            new_path = new_part if separator else old_path
            current = {
                "path": new_path,
                "old_path": old_path if old_path else None,
                "status": "modified",
                "binary": False,
                "old_ranges": [],
                "new_ranges": [],
            }
            hunk_lines = 0
            continue
        if current is None:
            continue
        if line.startswith("@@ "):
            match = HUNK_HEADER.match(line)
            if match is not None:
                total_hunks += 1
                old_start = int(match.group(1))
                old_count = int(match.group(2)) if match.group(2) is not None else 1
                new_start = int(match.group(3))
                new_count = int(match.group(4)) if match.group(4) is not None else 1
                hunk_lines = old_count + new_count
                if total_hunks <= max_hunks:
                    old_range = _range(old_start, old_count)
                    new_range = _range(new_start, new_count)
                    if old_range is not None:
                        current["old_ranges"].append(old_range)
                    if new_range is not None:
                        current["new_ranges"].append(new_range)
            continue
        if hunk_lines > 0:
            if line.startswith(("-", "+", " ")):
                hunk_lines -= 1
            continue
        if line.startswith("new file mode "):
            current["status"] = "added"
        elif line.startswith("deleted file mode "):
            current["status"] = "deleted"
        elif line.startswith("rename from "):
            current["status"] = "renamed"
            current["old_path"] = _git_path(line[len("rename from ") :])
        elif line.startswith("rename to "):
            current["status"] = "renamed"
            current["path"] = _git_path(line[len("rename to ") :]) or ""
        elif line.startswith("copy from "):
            current["status"] = "copied"
            current["old_path"] = _git_path(line[len("copy from ") :])
        elif line.startswith("copy to "):
            current["status"] = "copied"
            current["path"] = _git_path(line[len("copy to ") :]) or ""
        elif line.startswith("--- "):
            old = _git_path(line[4:])
            if old is None:
                current["status"] = "added"
            elif not current.get("old_path"):
                current["old_path"] = old
        elif line.startswith("+++ "):
            new = _git_path(line[4:])
            if new is None:
                current["status"] = "deleted"
            else:
                current["path"] = new
        elif line.startswith("Binary files ") or line == "GIT binary patch":
            current["binary"] = True
    if current is not None:
        entries.append(current)
    for entry in entries:
        if not entry["path"]:
            entry["path"] = entry["old_path"] or ""
        if entry["old_path"] == "":
            entry["old_path"] = None
        if entry["old_path"] == entry["path"]:
            entry["old_path"] = None
    entries = [entry for entry in entries if entry["path"]]
    return entries, total_hunks > max_hunks


def changes(
    path: str = ".",
    from_rev: str | None = None,
    to_rev: str | None = None,
    staged: bool = False,
    paths: list[str] | None = None,
    merge_base: bool = True,
    max_hunks: int = 2000,
) -> dict[str, Any]:
    """Return structured zero-context hunks for a branch or working-tree diff."""
    if not isinstance(staged, bool):
        _fail("staged must be a boolean")
    if not isinstance(merge_base, bool):
        _fail("merge_base must be a boolean")
    if (
        isinstance(max_hunks, bool)
        or not isinstance(max_hunks, int)
        or not 1 <= max_hunks <= 10000
    ):
        _fail("max_hunks must be an integer between 1 and 10000")
    if to_rev is not None and from_rev is None:
        _fail("to_rev requires from_rev")
    if staged and (from_rev is not None or to_rev is not None):
        _fail("staged cannot be combined with from_rev or to_rev")
    repo = _discover_repo(path)
    filters = _path_list(repo, paths)
    from_sha = (
        _resolve_commit(repo, from_rev, label="from_rev")
        if from_rev is not None
        else None
    )
    to_sha = (
        _resolve_commit(repo, to_rev, label="to_rev") if to_rev is not None else None
    )
    base_args = [
        "-c",
        "core.quotePath=false",
        "diff",
        "--find-renames",
        "--no-color",
        "--no-ext-diff",
        "--no-textconv",
        "-U0",
    ]
    merge_sha: str | None = None
    if from_sha is not None and to_sha is not None:
        if merge_base:
            merge_sha = _must(
                repo, ["merge-base", from_sha, to_sha], read_only=True
            ).strip()
            base_args.extend([merge_sha, to_sha])
        else:
            base_args.extend([from_sha, to_sha])
        effective_base = merge_sha or from_sha
    elif from_sha is not None:
        base_args.append(from_sha)
        effective_base = from_sha
    elif staged:
        base_args.append("--staged")
        effective_base = None
    else:
        effective_base = None
    if filters:
        base_args.extend(["--", *filters])
    patch = _must(repo, base_args, read_only=True)
    parsed, truncated = _parse_patch(patch, max_hunks)
    return {
        "path": path,
        "from_rev": from_rev,
        "to_rev": to_rev,
        "staged": staged,
        "from_sha": from_sha,
        "to_sha": to_sha,
        "base_sha": effective_base,
        "merge_base": merge_sha,
        "changes": parsed,
        "truncated": truncated,
    }


def diff(
    path: str = ".",
    from_rev: str | None = None,
    to_rev: str | None = None,
    staged: bool = False,
    paths: list[str] | None = None,
    context: int = 3,
    max_chars: int = 12000,
) -> dict[str, Any]:
    """Show bounded patch text and per-file changes for commits or the working tree."""
    if (
        isinstance(context, bool)
        or not isinstance(context, int)
        or not 0 <= context <= 100
    ):
        _fail("context must be an integer between 0 and 100")
    if (
        isinstance(max_chars, bool)
        or not isinstance(max_chars, int)
        or not 100 <= max_chars <= 50000
    ):
        _fail("max_chars must be an integer between 100 and 50000")
    repo = _discover_repo(path)
    filters = _path_list(repo, paths)
    base = [
        "diff",
        "--no-color",
        "--no-ext-diff",
        "--no-textconv",
        f"--unified={context}",
    ]
    if from_rev is not None and to_rev is not None:
        from_sha = _resolve_commit(repo, from_rev, label="from_rev")
        to_sha = _resolve_commit(repo, to_rev, label="to_rev")
        base.extend([from_sha, to_sha])
    elif from_rev is not None:
        base.append(_resolve_commit(repo, from_rev, label="from_rev"))
    elif staged:
        base.append("--staged")
    if filters:
        base.extend(["--", *filters])
    patch = _must(repo, base, read_only=True)
    entries = _numstat(repo, base)
    total = len(patch)
    truncated = total > max_chars
    return {
        "path": path,
        "from_rev": from_rev,
        "to_rev": to_rev,
        "staged": staged,
        "entries": entries,
        "patch": patch[:max_chars],
        "truncated": truncated,
        "total_chars": total,
    }


def show(path: str = ".", rev: str = "HEAD", max_chars: int = 12000) -> dict[str, Any]:
    """Show one commit's metadata and bounded patch."""
    if (
        isinstance(max_chars, bool)
        or not isinstance(max_chars, int)
        or not 100 <= max_chars <= 50000
    ):
        _fail("max_chars must be an integer between 100 and 50000")
    repo = _discover_repo(path)
    sha = _resolve_commit(repo, rev)
    meta = _must(
        repo,
        ["show", "-s", "--format=%H%x00%h%x00%s%x00%an%x00%ae%x00%ct%x00%P%x00%B", sha],
        read_only=True,
    )
    fields = meta.split("\0", 7)
    while len(fields) < 8:
        fields.append("")
    patch = _must(
        repo,
        [
            "show",
            "--no-color",
            "--no-ext-diff",
            "--no-textconv",
            "--format=",
            "--patch",
            sha,
        ],
        read_only=True,
    )
    total = len(patch)
    return {
        "path": path,
        "id": fields[0],
        "short_id": fields[1],
        "summary": fields[2],
        "author": fields[3],
        "email": fields[4],
        "committed_at": int(fields[5]) if fields[5].isdigit() else None,
        "parents": fields[6].split(),
        "message": fields[7].rstrip("\n"),
        "changes": _numstat(repo, ["show", "--format=", sha]),
        "patch": patch[:max_chars],
        "truncated": total > max_chars,
        "total_chars": total,
    }


def branch_list(path: str = ".") -> dict[str, Any]:
    """List local branches with head, upstream and checked-out worktree."""
    repo = _discover_repo(path)
    out = _must(
        repo,
        [
            "for-each-ref",
            "--format=%(refname:short)%00%(objectname)%00%(objectname:short)%00%(upstream:short)%00%(HEAD)%00%(subject)",
            "refs/heads",
        ],
        read_only=True,
    )
    worktrees = {
        entry["branch"]: entry["path"] for entry in _worktrees(repo) if entry["branch"]
    }
    branches: list[dict[str, Any]] = []
    for line in out.splitlines():
        parts = line.split("\0")
        if len(parts) < 6:
            continue
        branches.append(
            {
                "name": parts[0],
                "head": parts[1],
                "short_id": parts[2],
                "upstream": parts[3] or None,
                "current": parts[4].strip() == "*",
                "subject": parts[5],
                "worktree": worktrees.get(parts[0]),
            }
        )
    return {"path": path, "branches": branches}


def worktree_list(path: str = ".") -> dict[str, Any]:
    """List registered worktrees with branch, detach, lock and managed flags."""
    repo = _discover_repo(path)
    return {"path": path, "worktrees": _worktrees(repo)}


def _branch_exists(repo: Path, branch: str) -> bool:
    """Whether a local branch exists."""
    completed = _run(
        repo,
        ["show-ref", "--verify", "--quiet", f"refs/heads/{branch}"],
        read_only=True,
    )
    return completed.returncode == 0


def _check_branch(repo: Path, branch: str) -> str:
    """Validate a branch name with git check-ref-format."""
    branch = _validate_branch(branch)
    completed = _run(repo, ["check-ref-format", "--branch", branch], read_only=True)
    if completed.returncode != 0:
        _fail(f"invalid branch name `{branch}`")
    return branch


def _main_worktree(repo: Path) -> Path:
    """Return the main worktree path for a repository."""
    for entry in _worktrees(repo):
        if entry["is_main"]:
            return Path(_workspace() / entry["path"]).resolve()
    return repo


def stage(path: str = ".", paths: list[str] | None = None) -> dict[str, Any]:
    """Stage explicit workspace-relative paths with literal pathspecs."""
    if not isinstance(paths, list) or not paths:
        _fail("paths must be a non-empty list of workspace-relative paths")
    repo = _discover_repo(path)
    relative = [_repo_relative(repo, raw, label="paths") for raw in paths]
    _must(repo, ["add", "--", *relative])
    return {"path": path, "staged": relative}


def commit(path: str = ".", message: str = "") -> dict[str, Any]:
    """Create a normal commit so project hooks and signing apply."""
    if not isinstance(message, str) or not message.strip():
        _fail("message must be a non-empty string")
    repo = _discover_repo(path)
    if message.strip() in REFUSED:
        _fail(f"commit message token `{message.strip()}` is refused")
    _must(repo, ["commit", "-m", message])
    head = _must(repo, ["rev-parse", "HEAD"], read_only=True).strip()
    summary = _must(repo, ["log", "-1", "--format=%s"], read_only=True).strip()
    info = repo_info(path)
    return {
        "path": path,
        "commit": head,
        "branch": info["branch"],
        "summary": summary,
    }


def branch_create(
    path: str = ".", name: str = "", start: str = "HEAD"
) -> dict[str, Any]:
    """Create a local branch from a validated commit without switching."""
    repo = _discover_repo(path)
    branch = _check_branch(repo, name)
    if _branch_exists(repo, branch):
        _fail(f"branch `{branch}` already exists")
    start_sha = _resolve_commit(repo, start, label="start")
    _must(repo, ["branch", branch, start_sha])
    return {"path": path, "branch": branch, "head": start_sha}


def branch_delete(path: str = ".", name: str = "") -> dict[str, Any]:
    """Delete a fully merged, unchecked-out local branch."""
    repo = _discover_repo(path)
    branch = _check_branch(repo, name)
    info = repo_info(path)
    if info["branch"] == branch:
        _fail(f"branch `{branch}` is currently checked out")
    for entry in _worktrees(repo):
        if entry["branch"] == branch:
            _fail(f"branch `{branch}` is checked out in worktree {entry['path']}")
    main = _main_worktree(repo)
    completed = _run(main, ["branch", "-d", branch], read_only=False)
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip()
        _fail(f"branch `{branch}` was not deleted: {detail}")
    return {"path": path, "branch": branch, "deleted": True}


def merge(
    path: str = ".",
    branch: str = "",
    message: str | None = None,
    no_ff: bool = False,
) -> dict[str, Any]:
    """Merge a branch into a clean worktree, leaving conflicts in place."""
    if not isinstance(no_ff, bool):
        _fail("no_ff must be a boolean")
    repo = _discover_repo(path)
    target = _resolve_commit(repo, branch, label="branch")
    if message is None:
        message = f"Merge branch '{branch}'"
    if not isinstance(message, str) or not message.strip():
        _fail("merge message must be a non-empty string")
    status_out = _must(repo, ["status", "--porcelain=v1", "-z"], read_only=True)
    if status_out:
        _fail(
            f"worktree `{_relative(repo)}` is not clean; commit or remove changes before merging"
        )
    args = ["merge"]
    if no_ff:
        args.append("--no-ff")
    args.extend(["-m", message, target])
    completed = _run(repo, args, read_only=False)
    if completed.returncode != 0:
        conflicts = _run(
            repo, ["diff", "--name-only", "--diff-filter=U", "-z"], read_only=True
        )
        paths = [item for item in conflicts.stdout.split("\0") if item]
        if paths:
            raise RuntimeError(
                "merge conflict in "
                + ", ".join(paths[:20])
                + "; conflict state left in place"
            )
        detail = (completed.stderr or completed.stdout).strip()
        raise RuntimeError(f"git merge failed ({completed.returncode}): {detail}")
    head = _must(repo, ["rev-parse", "HEAD"], read_only=True).strip()
    parents = (
        _must(repo, ["show", "-s", "--format=%P", head], read_only=True).strip().split()
    )
    return {
        "path": path,
        "merged": True,
        "branch": branch,
        "commit": head,
        "fast_forward": len(parents) < 2,
    }


def _managed_destination(name: str) -> Path:
    """Resolve and check the managed destination for one worktree name."""
    root = _workspace()
    base = (root / MARKER / WORKTREES).resolve(strict=False)
    if not _inside(root, base):
        _fail(f"{MARKER}/{WORKTREES} resolves outside the workspace")
    destination = (base / name).resolve(strict=False)
    if destination.parent != base:
        _fail(f"worktree name `{name}` escapes {MARKER}/{WORKTREES}")
    return destination


def worktree_create(
    name: str = "",
    path: str = ".",
    base: str = "HEAD",
    branch: str | None = None,
    detach: bool = False,
) -> dict[str, Any]:
    """Create a linked worktree under .automata/worktrees with a branch or detached HEAD."""
    name = _validate_name(name)
    if not isinstance(detach, bool):
        _fail("detach must be a boolean")
    repo = _discover_repo(path)
    destination = _managed_destination(name)
    if destination.exists():
        _fail(f"worktree destination `{_relative(destination)}` already exists")
    for entry in _worktrees(repo):
        if Path(_workspace() / entry["path"]).resolve() == destination:
            _fail(
                f"worktree destination `{_relative(destination)}` is already registered"
            )
    base_sha = _resolve_commit(repo, base, label="base")
    if detach:
        if branch is not None:
            _fail("detach=True cannot be combined with an explicit branch")
        destination.parent.mkdir(parents=True, exist_ok=True)
        _must(repo, ["worktree", "add", "--detach", str(destination), base_sha])
        return {
            "name": name,
            "path": _relative(destination),
            "branch": None,
            "head": base_sha,
            "detached": True,
        }
    branch_name = branch if branch is not None else f"worktree-{name}"
    branch_name = _check_branch(repo, branch_name)
    exists = _branch_exists(repo, branch_name)
    if exists:
        for entry in _worktrees(repo):
            if entry["branch"] == branch_name:
                _fail(
                    f"branch `{branch_name}` is already checked out in worktree {entry['path']}"
                )
    destination.parent.mkdir(parents=True, exist_ok=True)
    if exists:
        _must(repo, ["worktree", "add", str(destination), branch_name])
        head = _must(destination, ["rev-parse", "HEAD"], read_only=True).strip()
    else:
        _must(repo, ["worktree", "add", "-b", branch_name, str(destination), base_sha])
        head = base_sha
    return {
        "name": name,
        "path": _relative(destination),
        "branch": branch_name,
        "head": head,
        "detached": False,
    }


def worktree_remove(
    name: str = "",
    path: str = ".",
    delete_branch: bool = False,
) -> dict[str, Any]:
    """Remove a clean managed worktree, optionally deleting its merged branch."""
    name = _validate_name(name)
    if not isinstance(delete_branch, bool):
        _fail("delete_branch must be a boolean")
    repo = _discover_repo(path)
    destination = _managed_destination(name)
    entries = _worktrees(repo)
    entry = next(
        (
            item
            for item in entries
            if item["managed"]
            and Path(_workspace() / item["path"]).resolve() == destination
        ),
        None,
    )
    if entry is None:
        _fail(f"no managed worktree named `{name}` is registered")
    if entry["is_main"]:
        _fail("the main worktree cannot be removed by this tool")
    if entry["locked"] is not None:
        _fail(f"worktree `{name}` is locked; unlock it before removal")
    dirty = _must(destination, ["status", "--porcelain=v1", "-z"], read_only=True)
    if dirty:
        _fail(f"worktree `{name}` has uncommitted or untracked files; refusing removal")
    branch = entry["branch"]
    main = _main_worktree(repo)
    if delete_branch:
        if branch is None:
            _fail(f"worktree `{name}` is detached and has no branch to delete")
        main_head = _must(main, ["rev-parse", "HEAD"], read_only=True).strip()
        ancestor = _run(
            main, ["merge-base", "--is-ancestor", branch, main_head], read_only=True
        )
        if ancestor.returncode != 0:
            _fail(
                f"branch `{branch}` is not merged into the main worktree HEAD; refusing removal"
            )
    _must(main, ["worktree", "remove", str(destination)], read_only=False)
    branch_deleted = False
    if delete_branch and branch is not None:
        deleted = _run(main, ["branch", "-d", branch], read_only=False)
        if deleted.returncode != 0:
            detail = (deleted.stderr or deleted.stdout).strip()
            raise RuntimeError(
                f"worktree `{name}` removed but branch `{branch}` could not be deleted: {detail}"
            )
        branch_deleted = True
    return {
        "name": name,
        "removed": _relative(destination),
        "branch": branch,
        "branch_deleted": branch_deleted,
    }

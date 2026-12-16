"""The deployed build and source identity for status responses."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from . import site_build

ROOT = Path(__file__).resolve().parents[2]
_COMMIT_RE = re.compile(r"^[0-9a-fA-F]{40}$")
_REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_GITHUB_URL_RE = re.compile(
    r"^(?:https?://github\.com/|git@github\.com:)(?P<repo>[^/\s]+/[^/\s]+?)(?:\.git)?/?$"
)


def _environment(name: str) -> str | None:
    value = (os.environ.get(name) or "").strip()
    return value or None


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _version(root: Path) -> str | None:
    for path in (root / "package.json", root / "data" / "bot_stats.json"):
        value = _read_json(path).get("version")
        if value:
            return str(value)
    return None


def _valid_commit(value) -> str | None:
    text = str(value or "").strip()
    return text if _COMMIT_RE.fullmatch(text) else None


def _repository_name(value) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    if _REPOSITORY_RE.fullmatch(text):
        return text[:-4] if text.lower().endswith(".git") else text
    match = _GITHUB_URL_RE.fullmatch(text)
    if match:
        name = match.group("repo")
        return name[:-4] if name.lower().endswith(".git") else name
    return None


def _git_directory(root: Path) -> Path | None:
    dot_git = root / ".git"
    if dot_git.is_dir():
        return dot_git
    if dot_git.is_file():
        try:
            text = dot_git.read_text(encoding="utf-8").strip()
        except OSError:
            return None
        if text.startswith("gitdir:"):
            target = Path(text.split(":", 1)[1].strip())
            if not target.is_absolute():
                target = (root / target).resolve()
            if target.is_dir():
                return target
    return None


def _git_common_directory(git_dir: Path) -> Path:
    commondir = git_dir / "commondir"
    try:
        target = Path(commondir.read_text(encoding="utf-8").strip())
    except OSError:
        return git_dir
    if not target.is_absolute():
        target = (git_dir / target).resolve()
    return target if target.is_dir() else git_dir


def _resolve_ref(git_dir: Path, common_dir: Path, ref: str) -> str | None:
    for base in (git_dir, common_dir):
        path = base / ref
        try:
            value = path.read_text(encoding="utf-8").strip()
        except OSError:
            value = ""
        if _COMMIT_RE.fullmatch(value):
            return value
    for base in (git_dir, common_dir):
        try:
            lines = (base / "packed-refs").read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            parts = line.split()
            if len(parts) == 2 and parts[1] == ref and _COMMIT_RE.fullmatch(parts[0]):
                return parts[0]
    return None


def _remote_from_config(git_dir: Path, common_dir: Path) -> str | None:
    for base in (git_dir, common_dir):
        try:
            text = (base / "config").read_text(encoding="utf-8")
        except OSError:
            continue
        section = ""
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("[") and stripped.endswith("]"):
                section = stripped[1:-1].strip().lower()
                continue
            if section != 'remote "origin"':
                continue
            if stripped.lower().startswith("url") and "=" in stripped:
                return _repository_name(stripped.split("=", 1)[1].strip())
    return None


def _git_state(root: Path) -> dict:
    state = {"commit": None, "branch": None, "remote": None}
    git_dir = _git_directory(root)
    if git_dir is None:
        return state
    common_dir = _git_common_directory(git_dir)
    try:
        head = (git_dir / "HEAD").read_text(encoding="utf-8").strip()
    except OSError:
        return state
    if head.startswith("ref:"):
        ref = head.split(":", 1)[1].strip()
        if ref.startswith("refs/heads/"):
            state["branch"] = ref[len("refs/heads/"):]
        state["commit"] = _resolve_ref(git_dir, common_dir, ref)
    else:
        state["commit"] = _valid_commit(head)
    state["remote"] = _remote_from_config(git_dir, common_dir)
    return state


def _default_repository() -> str | None:
    try:
        from config import links

        return _repository_name(getattr(links, "GITHUB", ""))
    except Exception:
        return None


def build_info(root: Path | None = None) -> dict:
    """The version, site bundle, repository, commit and deploy source in use."""
    base = Path(root) if root is not None else ROOT
    try:
        from . import updates

        last = updates.last_run() or {}
    except Exception:
        last = {}
    if not isinstance(last, dict):
        last = {}
    git = _git_state(base)

    commit = (
        _valid_commit(last.get("commit"))
        or _valid_commit(_environment("NIKO_BUILD_COMMIT"))
        or _valid_commit(_environment("RENDER_GIT_COMMIT"))
        or _valid_commit(_environment("GIT_COMMIT"))
        or _valid_commit(_environment("SOURCE_VERSION"))
        or git["commit"]
    )
    branch = (
        _environment("NIKO_BUILD_BRANCH")
        or _environment("RENDER_GIT_BRANCH")
        or _environment("GIT_BRANCH")
        or git["branch"]
    )
    repository = (
        _repository_name(_environment("GITHUB_REPOSITORY"))
        or _repository_name(last.get("repository"))
        or git["remote"]
        or _default_repository()
    )
    source = str(last.get("source") or "").strip() or ("git" if git["commit"] else None)
    deployed_at = last.get("finished_at") or last.get("started_at")
    try:
        deployed_at = int(deployed_at) if deployed_at is not None else None
    except (TypeError, ValueError):
        deployed_at = None

    try:
        site = site_build.build_id() or None
    except Exception:
        site = None

    return {
        "version": _version(base),
        "site_build": site,
        "repository": repository,
        "commit": commit,
        "branch": branch,
        "source": source,
        "deployed_at": deployed_at,
    }

#!/usr/bin/env python3
"""Deterministic planner for safe OpenCode /cleanup worktree and branch cleanup.

The planner separates evidence collection (Git, authoritative remote refs and
caller-supplied GitHub PR/stack/policy/session evidence) from eligibility
decisions. Worktree removal and local branch deletion are evaluated
independently, and every mutation requires explicit confirmation of the exact
plan plus fresh revalidation immediately before the Git operation.

Only Python's standard library is required. The script never uses force flags,
never deletes directories directly, and never mutates remote refs.
"""
from __future__ import annotations

import argparse
import datetime
import errno
import fnmatch
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

SCHEMA_VERSION = 1
SHA_RE = re.compile(r"^[0-9a-f]{40}(?:[0-9a-f]{24})?$")
OWNER_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
GITHUB_SCP_RE = re.compile(r"^(?:[^@/]+@)?([^:/]+):(.+)$")
REMOTE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")
REF_HEADS = "refs/heads/"
REF_REMOTES = "refs/remotes/"
SAFE_FILENAME_CHARS = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-"
SAFE_FILENAME_INDEX = {char: index for index, char in enumerate(SAFE_FILENAME_CHARS)}
VERIFIED_REPO_PLACEHOLDER = "verified GitHub owner/repo"
INVALID_LABEL_MESSAGE = "invalid %s"
INVALID_BRANCH_NAME_MESSAGE = "invalid branch name"
INVALID_REMOTE_NAME_MESSAGE = "invalid remote name"
FRESHNESS_MAX_AGE_SECONDS = 300
FRESHNESS_FUTURE_SKEW_SECONDS = 60
HIDDEN_INDEX_DETAIL_KEYS = (
    "assume_unchanged", "skip_worktree", "sparse_entries",
)
IN_PROGRESS_MARKERS = {
    "rebase-merge": "rebase",
    "rebase-apply": "rebase",
    "MERGE_HEAD": "merge",
    "CHERRY_PICK_HEAD": "cherry-pick",
    "REVERT_HEAD": "revert",
    "BISECT_LOG": "bisect",
    "BISECT_START": "bisect",
    "sequencer": "sequencer",
    "AM_HEAD": "am",
}
ALLOWED_GIT_OPTIONS = {
    "--heads", "--porcelain", "--porcelain=v1", "-z", "--ignored=matching",
    "--untracked-files=all", "--recursive", "--sparse", "--stage", "-v", "-e",
    "--bool", "--get", "--verify", "--absolute-git-dir",
    "--path-format=absolute", "--git-common-dir", "--show-toplevel",
    "--is-ancestor", "--get-url", "-d", "--force", "--",
}
SAFE_FILE_CATEGORIES = ("identical", "disposable_generated")
REVIEW_FILE_CATEGORIES = ("unique", "modified", "deleted", "unknown")
SOURCE_REASON = (
    ("conflicted", "conflicted-changes"),
    ("staged", "staged-changes"),
    ("unstaged", "unstaged-changes"),
    ("untracked", "untracked-files"),
    ("ignored", "ignored-files"),
)
PRESERVATION_ACTIONS = {
    "unique": (
        "copy-or-backup",
        "copy this unique file to the main worktree or back it up elsewhere",
    ),
    "modified": (
        "merge-or-backup",
        "review and merge this difference into the main worktree or back it up elsewhere",
    ),
    "deleted": (
        "review-deletion",
        "review the uncommitted deletion (the main worktree copy is not changed) before discarding",
    ),
    "unknown": (
        "backup-or-review",
        "inspect and back up any needed data before discarding; the planner could not verify safely",
    ),
}
GENERATED_PATH_FORBIDDEN = set("*?[]{}")
PYC_HEADER_MARKER = b"\r\n"
DIRTY_REMOVAL_REFUSAL_RE = re.compile(
    r"(contains modified or untracked files|working tree.*dirty|is dirty|use --force)",
    re.IGNORECASE,
)
EMPTY_PR_ANALYSIS = {
    "block_reasons": [],
    "details": {},
    "open_heads": [],
    "open_bases": [],
    "merged_records": [],
    "closed_records": [],
    "head_repositories": [],
}


class EvidenceError(ValueError):
    """Raised when required evidence is missing, malformed or contradictory."""


def full_sha(value):
    if not isinstance(value, str):
        return None
    value = value.strip().lower()
    return value if SHA_RE.fullmatch(value) else None


def is_full_sha(value):
    return full_sha(value) is not None


def _normalize_repo_name(value):
    value = value.strip()
    if value.lower().endswith(".git"):
        value = value[:-4]
    return value.lower() if OWNER_REPO_RE.fullmatch(value) else None


def parse_remote_repository(url):
    """Return owner/repo for GitHub remotes, otherwise None."""
    if not isinstance(url, str):
        return None
    url = url.strip()
    host = None
    path = None
    if "://" in url:
        rest = url.split("://", 1)[1]
        if "/" not in rest:
            return None
        authority, path = rest.split("/", 1)
        host = authority.rsplit("@", 1)[-1].split(":", 1)[0]
    else:
        match = GITHUB_SCP_RE.match(url)
        if match:
            host, path = match.groups()
    if not host or not path:
        return None
    if host.lower() != "github.com":
        return None
    return _normalize_repo_name(path.strip("/"))


def normalize_repository(value):
    if isinstance(value, dict):
        value = value.get("identity") or value.get("repository")
    if not isinstance(value, str):
        return None
    value = value.strip()
    if "://" in value or "@" in value or ":" in value:
        parsed = parse_remote_repository(value)
        if parsed:
            return parsed
    if value.lower().endswith(".git"):
        value = value[:-4]
    if value.startswith("github.com/"):
        value = value[len("github.com/"):]
    return _normalize_repo_name(value)


def canonical_json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def digest(value):
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _utcnow():
    return datetime.datetime.now(datetime.timezone.utc)


def _parse_iso_utc(value):
    if not isinstance(value, str):
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(datetime.timezone.utc)


def _validate_control_free(value, label, allow_tab=False):
    if not isinstance(value, str) or not value:
        raise EvidenceError(INVALID_LABEL_MESSAGE % label)
    for char in value:
        code = ord(char)
        if code == 0 or code == 13 or code == 10 or code == 127:
            raise EvidenceError(INVALID_LABEL_MESSAGE % label)
        if code < 32 and not (allow_tab and char == "\t"):
            raise EvidenceError(INVALID_LABEL_MESSAGE % label)
    return value


def _validate_git_arg(value):
    _validate_control_free(value, "git argument", allow_tab=True)
    if value.startswith("-") and value not in ALLOWED_GIT_OPTIONS and not value.startswith("--format="):
        raise EvidenceError("unsupported or unsafe git option")
    return value


def _validate_branch_name(name):
    _validate_control_free(name, "branch name")
    if any(char in name for char in " ~^:?*[\\"):
        raise EvidenceError(INVALID_BRANCH_NAME_MESSAGE)
    if name.startswith(("-", "/")) or name.endswith(("/", ".", ".lock")):
        raise EvidenceError(INVALID_BRANCH_NAME_MESSAGE)
    if ".." in name or "@{" in name or "//" in name:
        raise EvidenceError(INVALID_BRANCH_NAME_MESSAGE)
    return name


def _validate_remote_name(name):
    if not isinstance(name, str) or not REMOTE_NAME_RE.fullmatch(name):
        raise EvidenceError(INVALID_REMOTE_NAME_MESSAGE)
    return name


def _validate_worktree_path_operand(path):
    _validate_control_free(path, "worktree path")
    if not os.path.isabs(path):
        raise EvidenceError("worktree path must be absolute")
    return path


def _run_git(repo, *args, timeout=30, text=True, literal_pathspecs=False):
    repo_path = os.path.realpath(os.fspath(repo))
    if not os.path.isdir(repo_path):
        raise EvidenceError("repository path is not an accessible directory")
    for arg in args:
        _validate_git_arg(arg)
    env = os.environ.copy()
    env.setdefault("GIT_TERMINAL_PROMPT", "0")
    env.setdefault("LC_ALL", "C")
    if literal_pathspecs:
        env["GIT_LITERAL_PATHSPECS"] = "1"
    return subprocess.run(
        ["git", *args],
        cwd=repo_path,
        capture_output=True,
        text=text,
        timeout=timeout,
        env=env,
    )


def _git_ok(repo, *args, timeout=30):
    result = _run_git(repo, *args, timeout=timeout)
    if result.returncode != 0:
        raise EvidenceError(
            "git %s failed: %s" % (
                " ".join(args), (result.stderr or result.stdout).strip()
            )
        )
    return result.stdout


def _real(path):
    return os.path.realpath(os.path.abspath(str(path)))


def _allowed_roots():
    return [
        Path(os.getcwd()).resolve(),
        Path(tempfile.gettempdir()).resolve(),
    ]


def _valid_path_component(part):
    return bool(part) and part not in (".", "..") and "/" not in part and "\\" not in part


def _scandir_match(directory, part):
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                if entry.name == part:
                    return entry.path
    except OSError as exc:
        raise EvidenceError("unable to inspect path") from exc
    return None


def _walk_confined_entries(root, parts):
    current = root
    for part in parts:
        if not _valid_path_component(part):
            raise EvidenceError("invalid path component")
        match = _scandir_match(current, part)
        if match is None:
            raise EvidenceError("path does not exist inside allowed root")
        current = Path(match)
    return current


def _confined_existing_path(raw_path, roots, expect_directory=False):
    _validate_control_free(raw_path, "file path")
    resolved = Path(raw_path).expanduser().resolve(strict=True)
    if expect_directory:
        if not resolved.is_dir():
            raise EvidenceError("path is not a directory")
    elif not resolved.is_file():
        raise EvidenceError("path is not a regular file")
    for root in roots:
        try:
            relative = resolved.relative_to(root)
        except ValueError:
            continue
        current = _walk_confined_entries(root, relative.parts)
        if current.resolve() == resolved:
            return current
    raise EvidenceError("path escapes allowed working and temporary directories")


def _open_confined_regular(raw_path, roots):
    confined = _confined_existing_path(raw_path, roots)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(str(confined), flags)
    except OSError as exc:
        raise EvidenceError("unable to open confined file") from exc
    if not stat.S_ISREG(os.fstat(descriptor).st_mode):
        os.close(descriptor)
        raise EvidenceError("path is not a regular file")
    return descriptor


def _safe_filename(name):
    if not name or name in (".", ".."):
        raise EvidenceError("invalid output filename")
    if any(char not in SAFE_FILENAME_INDEX for char in name):
        raise EvidenceError("invalid output filename")
    return "".join(
        SAFE_FILENAME_CHARS[SAFE_FILENAME_INDEX[char]] for char in name
    )


def _write_new_confined_file(raw_path, roots, content):
    _validate_control_free(raw_path, "output path")
    target = Path(raw_path).expanduser()
    safe_name = _safe_filename(target.name)
    parent = _confined_existing_path(
        str(target.parent or "."), roots, expect_directory=True
    )
    directory_flags = (
        os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    try:
        parent_fd = os.open(str(parent), directory_flags)
    except OSError as exc:
        raise EvidenceError("unable to open output directory") from exc
    try:
        flags = (
            os.O_WRONLY | os.O_CREAT | os.O_EXCL
            | getattr(os, "O_NOFOLLOW", 0)
        )
        try:
            descriptor = os.open(safe_name, flags, 0o600, dir_fd=parent_fd)
        except FileExistsError as exc:
            raise EvidenceError(
                "output path already exists; refusing to overwrite"
            ) from exc
        except OSError as exc:
            raise EvidenceError("unable to create output file") from exc
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(content)
    finally:
        os.close(parent_fd)


def _load_json_file(raw_path, allowed_roots):
    if raw_path == "-":
        return json.load(sys.stdin)
    descriptor = _open_confined_regular(raw_path, allowed_roots)
    with os.fdopen(descriptor, "r", encoding="utf-8") as handle:
        return json.load(handle)


def _parse_remote_heads(output):
    heads = {}
    for line in output.splitlines():
        if not line.strip():
            continue
        if "\t" not in line:
            raise EvidenceError("malformed ls-remote output")
        sha, ref = line.split("\t", 1)
        sha = full_sha(sha)
        if not sha or not ref.startswith(REF_HEADS):
            raise EvidenceError("malformed ls-remote ref")
        branch = ref[len(REF_HEADS):]
        if not branch or branch in heads:
            raise EvidenceError("duplicate or empty remote branch")
        heads[branch] = sha
    return heads


def collect_remote_heads(repo, remote):
    if not isinstance(remote, str) or not REMOTE_NAME_RE.fullmatch(remote):
        return {"status": "stale", "reason": INVALID_REMOTE_NAME_MESSAGE, "heads": {}}
    try:
        result = _run_git(repo, "ls-remote", "--heads", remote, timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"status": "unavailable", "reason": str(exc), "heads": {}}
    if result.returncode != 0:
        reason = (result.stderr or result.stdout).strip() or "ls-remote failed"
        return {"status": "unavailable", "reason": reason, "heads": {}}
    try:
        heads = _parse_remote_heads(result.stdout)
    except EvidenceError as exc:
        return {"status": "stale", "reason": str(exc), "heads": {}}
    return {"status": "available", "reason": None, "heads": heads}


def _update_worktree_record(record, token):
    key, separator, value = token.partition(" ")
    value = value if separator else ""
    if key == "HEAD":
        record["head"] = value
    elif key == "branch":
        record["branch_ref"] = value
    elif key == "detached":
        record["detached"] = True
    elif key == "bare":
        record["bare"] = True
    elif key == "locked":
        record["locked"] = True
        record["lock_reason"] = value or None
    elif key == "prunable":
        record["prunable"] = True
        record["prunable_reason"] = value or None


def parse_worktree_porcelain(data):
    """Parse `git worktree list --porcelain -z` output."""
    text = data.decode("utf-8", "surrogateescape") if isinstance(data, bytes) else data
    records = []
    current = {}
    for token in text.split("\0"):
        if not token:
            if current:
                records.append(current)
                current = {}
            continue
        if token.startswith("worktree "):
            if current:
                records.append(current)
            current = {"path": token.split(" ", 1)[1]}
            continue
        _update_worktree_record(current, token)
    if current:
        records.append(current)
    return records


def _apply_status_entry(status, xy, path):
    conflicted = xy in ("UU", "AA", "DD") or "U" in xy
    if conflicted:
        status["conflicted"].append(path)
        return
    if xy[0] not in (" ", "?", "!"):
        status["staged"].append(path)
    if xy[1] not in (" ", "?", "!"):
        status["unstaged"].append(path)
    if xy == "??":
        status["untracked"].append(path)
    elif xy == "!!":
        status["ignored"].append(path)


def parse_status_porcelain(data):
    """Parse `git status --porcelain=v1 -z --ignored=matching` output."""
    if isinstance(data, bytes):
        tokens = [token.decode("utf-8", "replace") for token in data.split(b"\0")]
    else:
        tokens = data.split("\0")
    status = _empty_status()
    index = 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if not token:
            continue
        if len(token) < 3 or token[2] != " ":
            raise EvidenceError("malformed porcelain status entry")
        xy = token[:2]
        path = token[3:]
        if "R" in xy or "C" in xy:
            index += 1
        _apply_status_entry(status, xy, path)
    for key in status:
        status[key].sort()
    return status


def _empty_status():
    return {
        "staged": [], "unstaged": [], "conflicted": [],
        "untracked": [], "ignored": [],
    }


def _safe_relative_parts(rel_path):
    if not isinstance(rel_path, str) or not rel_path or "\x00" in rel_path:
        raise EvidenceError("invalid relative path")
    if rel_path.startswith("/") or rel_path.endswith("/"):
        raise EvidenceError("invalid relative path")
    parts = rel_path.split("/")
    if any(not _valid_path_component(part) for part in parts):
        raise EvidenceError("invalid relative path component")
    return parts


def _directory_flags():
    return (
        os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )


def _open_root_directory(root):
    try:
        return os.open(str(root), _directory_flags())
    except OSError as exc:
        raise EvidenceError("unable to inspect repository directory") from exc


def _open_relative_directory(root, rel_path):
    parts = _safe_relative_parts(rel_path)
    descriptor = _open_root_directory(root)
    try:
        for part in parts:
            try:
                child = os.open(part, _directory_flags(), dir_fd=descriptor)
            except OSError as exc:
                raise EvidenceError("unable to inspect relative directory") from exc
            os.close(descriptor)
            descriptor = child
        return descriptor
    except Exception:
        os.close(descriptor)
        raise


def _parent_component(descriptor, part):
    try:
        info = os.stat(part, dir_fd=descriptor, follow_symlinks=False)
    except OSError as exc:
        return None, "missing" if exc.errno == errno.ENOENT else "inaccessible"
    if stat.S_ISLNK(info.st_mode):
        return None, "symlink-parent"
    if not stat.S_ISDIR(info.st_mode):
        return None, "missing"
    try:
        return os.open(part, _directory_flags(), dir_fd=descriptor), None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            return None, "symlink-parent"
        if exc.errno in (errno.ENOENT, errno.ENOTDIR):
            return None, "missing"
        return None, "inaccessible"


def _open_relative_parent(root, parts):
    descriptor = _open_root_directory(root)
    try:
        for part in parts[:-1]:
            child, failure = _parent_component(descriptor, part)
            if failure:
                return descriptor, None, failure
            os.close(descriptor)
            descriptor = child
        return descriptor, parts[-1], None
    except Exception:
        os.close(descriptor)
        raise


def _read_regular_fd(descriptor):
    digest_hash = hashlib.sha256()
    prefix = bytearray()
    size = 0
    while True:
        chunk = os.read(descriptor, 65536)
        if not chunk:
            break
        size += len(chunk)
        if len(prefix) < 64:
            prefix.extend(chunk[:64 - len(prefix)])
        digest_hash.update(chunk)
    return digest_hash.hexdigest(), bytes(prefix), size


def _inspect_relative_entry(root, rel_path):
    try:
        parts = _safe_relative_parts(rel_path)
    except EvidenceError:
        return {"kind": "unsafe-path"}
    try:
        parent_fd, name, failure = _open_relative_parent(root, parts)
    except EvidenceError:
        return {"kind": "inaccessible"}
    try:
        if failure:
            return {"kind": failure}
        try:
            info = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        except OSError as exc:
            if exc.errno == errno.ENOENT:
                return {"kind": "missing"}
            return {"kind": "inaccessible"}
        if stat.S_ISLNK(info.st_mode):
            try:
                target = os.readlink(name, dir_fd=parent_fd)
            except OSError:
                return {"kind": "inaccessible"}
            return {
                "kind": "symlink",
                "link_digest": hashlib.sha256(os.fsencode(target)).hexdigest(),
                "mode": stat.S_IFMT(info.st_mode),
            }
        if stat.S_ISDIR(info.st_mode):
            return {"kind": "directory"}
        if not stat.S_ISREG(info.st_mode):
            return {
                "kind": "special",
                "mode": stat.S_IFMT(info.st_mode),
            }
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        try:
            descriptor = os.open(name, flags, dir_fd=parent_fd)
        except OSError:
            return {"kind": "inaccessible"}
        try:
            opened = os.fstat(descriptor)
            if not stat.S_ISREG(opened.st_mode):
                return {"kind": "special"}
            try:
                digest_value, prefix, size = _read_regular_fd(descriptor)
            except OSError:
                return {"kind": "inaccessible"}
        finally:
            os.close(descriptor)
        return {
            "kind": "regular",
            "executable": bool(opened.st_mode & 0o111),
            "digest": digest_value,
            "prefix": prefix,
            "size": size,
        }
    finally:
        os.close(parent_fd)


def _mark_unknown(unknown, rel_path, reason, source):
    existing = unknown.get(rel_path)
    if existing is None:
        unknown[rel_path] = {"reason": reason, "sources": {source}}
    else:
        existing["sources"].add(source)


def _scan_ignored_directory(root, rel_dir, candidates, unknown):
    try:
        descriptor = _open_relative_directory(root, rel_dir)
    except EvidenceError:
        _mark_unknown(unknown, rel_dir, "directory-inaccessible", "ignored")
        return
    try:
        _scan_directory_fd(descriptor, rel_dir, candidates, unknown)
    finally:
        os.close(descriptor)


def _scan_directory_fd(descriptor, rel_prefix, candidates, unknown):
    try:
        names = sorted(os.listdir(descriptor))
    except OSError:
        _mark_unknown(unknown, rel_prefix, "directory-inaccessible", "ignored")
        return
    for name in names:
        if not _valid_path_component(name):
            _mark_unknown(
                unknown, rel_prefix + "/" + str(name), "unsafe-path", "ignored"
            )
            continue
        rel_path = rel_prefix + "/" + name
        try:
            info = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
        except OSError:
            _mark_unknown(unknown, rel_path, "entry-inaccessible", "ignored")
            continue
        if stat.S_ISDIR(info.st_mode):
            try:
                child = os.open(name, _directory_flags(), dir_fd=descriptor)
            except OSError:
                _mark_unknown(unknown, rel_path, "directory-inaccessible", "ignored")
                continue
            try:
                _scan_directory_fd(child, rel_path, candidates, unknown)
            finally:
                os.close(child)
        else:
            candidates.setdefault(rel_path, set()).add("ignored")


def _add_source_path(root, source, raw_path, candidates, unknown):
    if raw_path.endswith("/") and source == "ignored":
        rel_path = raw_path.rstrip("/")
        try:
            _safe_relative_parts(rel_path)
        except EvidenceError:
            _mark_unknown(unknown, rel_path or raw_path, "unsafe-path", source)
            return
        entry = _inspect_relative_entry(root, rel_path)
        if entry["kind"] == "directory":
            _scan_ignored_directory(root, rel_path, candidates, unknown)
            return
        if entry["kind"] in ("regular", "symlink", "special"):
            candidates.setdefault(rel_path, set()).add(source)
            return
        if entry["kind"] == "missing":
            return
        _mark_unknown(unknown, rel_path, "%s-not-followed" % entry["kind"], source)
        return
    if raw_path.endswith("/"):
        rel_path = raw_path.rstrip("/")
        _mark_unknown(unknown, rel_path or raw_path, "directory-entry-not-expanded", source)
        return
    try:
        _safe_relative_parts(raw_path)
    except EvidenceError:
        _mark_unknown(unknown, raw_path, "unsafe-path", source)
        return
    candidates.setdefault(raw_path, set()).add(source)


def _is_python_bytecode_cache(rel_path, info):
    parts = rel_path.split("/")
    if len(parts) < 2 or parts[-2] != "__pycache__":
        return False
    filename = parts[-1]
    if not filename.endswith((".pyc", ".pyo")):
        return False
    stem = filename[:-4]
    if not stem or stem.startswith("."):
        return False
    if any(not (char.isalnum() or char in "._-") for char in stem):
        return False
    prefix = info.get("prefix", b"")
    if len(prefix) < 16 or prefix[2:4] != PYC_HEADER_MARKER:
        return False
    magic = int.from_bytes(prefix[0:2], "little")
    if not 3000 <= magic <= 9999:
        return False
    flags = int.from_bytes(prefix[4:8], "little")
    if flags > 3:
        return False
    header_size = 16 if flags in (0, 1) else 24
    return info.get("size", 0) >= header_size


def _comparison_summary(local, main):
    if local.get("kind") != "regular":
        return None
    if main is None:
        return None
    if main.get("kind") == "regular":
        return {
            "main_kind": "regular",
            "identical": (
                local.get("digest") == main.get("digest")
                and local.get("executable") == main.get("executable")
            ),
        }
    return {"main_kind": main.get("kind"), "identical": False}


def _same_regular_file(local, main):
    return (
        local.get("digest") == main.get("digest")
        and local.get("executable") == main.get("executable")
    )


def _parse_index_token(token):
    if "\t" not in token:
        return None
    meta, path = token.split("\t", 1)
    fields = meta.split()
    if len(fields) != 3:
        return None
    mode, oid, stage = fields
    if (
        not re.fullmatch(r"[0-7]{6}", mode)
        or not is_full_sha(oid)
        or stage not in ("0", "1", "2", "3")
    ):
        return None
    return mode, oid, stage, path


def _parse_index_entries(output, rel_path):
    entries = []
    for token in output.split("\0"):
        if not token:
            continue
        parsed = _parse_index_token(token)
        if parsed is None:
            return None
        mode, oid, stage, path = parsed
        if path == rel_path:
            entries.append((mode, oid, stage))
    return entries


def _read_index_blob(repo_path, oid):
    try:
        blob = _run_git(repo_path, "cat-file", "blob", oid, text=False)
    except (OSError, subprocess.SubprocessError, EvidenceError):
        return None
    if blob.returncode != 0:
        return None
    content = blob.stdout
    if not isinstance(content, bytes):
        content = content.encode("utf-8")
    return content


def _inspect_index_entry(repo_path, rel_path):
    try:
        result = _run_git(
            repo_path, "ls-files", "--stage", "-z", "--", rel_path,
            literal_pathspecs=True,
        )
    except (OSError, subprocess.SubprocessError, EvidenceError):
        return {"kind": "unavailable"}
    if result.returncode != 0:
        return {"kind": "unavailable"}
    entries = _parse_index_entries(result.stdout, rel_path)
    if entries is None:
        return {"kind": "unavailable"}
    if not entries:
        return {"kind": "missing"}
    if len(entries) > 1 or entries[0][2] != "0":
        return {"kind": "conflicted"}
    mode, oid, _stage = entries[0]
    if mode not in ("100644", "100755"):
        return {"kind": "special", "mode": mode, "oid": oid}
    content = _read_index_blob(repo_path, oid)
    if content is None:
        return {"kind": "unavailable"}
    return {
        "kind": "regular",
        "mode": mode,
        "oid": oid,
        "executable": mode == "100755",
        "digest": hashlib.sha256(content).hexdigest(),
        "size": len(content),
        "prefix": content[:64],
    }


def _classify_staged_local(repo_path, main_path, rel_path, sources):
    if not sources.intersection({"staged", "conflicted"}):
        return None, None, None
    index = _inspect_index_entry(repo_path, rel_path)
    if index["kind"] == "missing":
        return "deleted", "staged-deletion", index
    if index["kind"] == "conflicted":
        return "unknown", "conflicted-index-entry", index
    if index["kind"] != "regular":
        return "unknown", "staged-entry-%s" % index["kind"], index
    if main_path is None:
        return "unknown", "main-worktree-unavailable", index
    main = _inspect_relative_entry(main_path, rel_path)
    if main["kind"] == "missing":
        return "unique", "staged-content-absent-in-main-worktree", index
    if main["kind"] != "regular":
        return "unknown", "main-copy-%s" % main["kind"], index
    if not _same_regular_file(index, main):
        return "modified", "staged-content-differs-from-main-worktree", index
    return None, None, index


def _classify_regular_local(rel_path, local, main_path, generated, sources):
    untracked_or_ignored = (
        bool(sources) and sources.issubset({"untracked", "ignored"})
    )
    if untracked_or_ignored:
        if rel_path in generated:
            return "disposable_generated", "configured-generated-artifact", None
        if _is_python_bytecode_cache(rel_path, local):
            return "disposable_generated", "python-bytecode-cache", None
    if main_path is None:
        return "unknown", "main-worktree-unavailable", None
    main = _inspect_relative_entry(main_path, rel_path)
    if main["kind"] == "missing":
        return "unique", "absent-in-main-worktree", main
    if main["kind"] != "regular":
        return "unknown", "main-copy-%s" % main["kind"], main
    if _same_regular_file(local, main):
        return "identical", "matches-main-worktree", main
    return "modified", "differs-from-main-worktree", main


def _local_file_fingerprint(record, local, main, staged):
    return digest({
        "path": record["path"],
        "category": record["category"],
        "reason": record["reason"],
        "sources": record["sources"],
        "local": {
            key: local.get(key)
            for key in (
                "kind", "executable", "digest", "size", "link_digest", "mode"
            )
        },
        "main": {
            key: main.get(key)
            for key in (
                "kind", "executable", "digest", "size", "link_digest", "mode"
            )
        } if main is not None else None,
        "staged": {
            key: staged.get(key)
            for key in (
                "kind", "mode", "oid", "executable", "digest", "size"
            )
        } if staged is not None else None,
    })


def _classify_local_file(repo_path, main_path, rel_path, sources, generated):
    local = _inspect_relative_entry(repo_path, rel_path)
    main = None
    if local["kind"] == "regular":
        category, reason, main = _classify_regular_local(
            rel_path, local, main_path, generated, sources
        )
    elif local["kind"] == "missing":
        tracked = bool(sources.intersection({"conflicted", "staged", "unstaged"}))
        category = "deleted" if tracked else "unknown"
        reason = "missing-from-worktree" if tracked else "missing-after-status"
    else:
        category = "unknown"
        reason = (
            "inaccessible-local-file" if local["kind"] == "inaccessible"
            else "%s-not-followed" % local["kind"]
        )
    staged_category, staged_reason, staged = _classify_staged_local(
        repo_path, main_path, rel_path, sources
    )
    if staged_category is not None and category in SAFE_FILE_CATEGORIES:
        category, reason = staged_category, staged_reason
    record = {
        "path": rel_path,
        "category": category,
        "reason": reason,
        "sources": sorted(sources),
        "fingerprint": None,
    }
    if staged is not None:
        record["staged"] = {
            key: staged.get(key)
            for key in ("kind", "mode", "executable", "digest", "size")
            if staged.get(key) is not None
        }
    comparison = _comparison_summary(local, main)
    if comparison is not None:
        record["comparison"] = comparison
    record["fingerprint"] = _local_file_fingerprint(
        record, local, main, staged
    )
    return record


def _empty_local_files(status="unavailable", error=None):
    return {
        "status": status,
        "error": error,
        "files": [],
        "summary": dict.fromkeys(
            SAFE_FILE_CATEGORIES + REVIEW_FILE_CATEGORIES, 0
        ),
        "requires_review": False,
        "safe_files": [],
        "review_files": [],
        "inventory_digest": None,
    }


def _summarize_local_files(records):
    summary = dict.fromkeys(
        SAFE_FILE_CATEGORIES + REVIEW_FILE_CATEGORIES, 0
    )
    for record in records:
        summary[record["category"]] = summary.get(record["category"], 0) + 1
    safe_files = [
        record["path"] for record in records
        if record["category"] in SAFE_FILE_CATEGORIES
    ]
    review_files = [
        record["path"] for record in records
        if record["category"] not in SAFE_FILE_CATEGORIES
    ]
    return {
        "status": "available",
        "error": None,
        "files": records,
        "summary": summary,
        "requires_review": bool(review_files),
        "safe_files": safe_files,
        "review_files": review_files,
        "inventory_digest": digest(records),
    }


def _collect_local_file_inventory(worktree_path, main_path, status, generated):
    if not isinstance(status, dict):
        return _empty_local_files("unavailable", "worktree status unavailable")
    candidates = {}
    unknown = {}
    for source, _reason in SOURCE_REASON:
        for raw_path in status.get(source, []):
            _add_source_path(worktree_path, source, raw_path, candidates, unknown)
    records = []
    for rel_path in sorted(candidates):
        records.append(_classify_local_file(
            worktree_path, main_path, rel_path, candidates[rel_path], generated,
        ))
    for rel_path in sorted(unknown):
        info = unknown[rel_path]
        record = {
            "path": rel_path,
            "category": "unknown",
            "reason": info["reason"],
            "sources": sorted(info["sources"]),
            "fingerprint": digest({
                "path": rel_path,
                "category": "unknown",
                "reason": info["reason"],
                "sources": sorted(info["sources"]),
            }),
        }
        records.append(record)
    records.sort(key=lambda item: item["path"])
    return _summarize_local_files(records)


def _generated_artifacts_evidence(external):
    raw = external.get("generated_artifacts", [])
    if not isinstance(raw, list):
        return set(), False
    paths = set()
    valid = True
    for item in raw:
        if not isinstance(item, str) or not item:
            valid = False
            continue
        if item.endswith("/") or any(char in GENERATED_PATH_FORBIDDEN for char in item):
            valid = False
            continue
        try:
            _safe_relative_parts(item)
        except EvidenceError:
            valid = False
            continue
        paths.add(item)
    return paths, valid


def _parse_ls_files_verbose(output):
    assume_unchanged = set()
    skip_worktree = set()
    for token in output.split("\0"):
        if not token:
            continue
        if len(token) < 3 or token[1] != " ":
            raise EvidenceError("malformed ls-files verbose output")
        tag = token[0]
        path = token[2:]
        if tag.islower() and tag.isalpha():
            assume_unchanged.add(path)
        if tag.lower() == "s":
            skip_worktree.add(path)
    return sorted(assume_unchanged), sorted(skip_worktree)


def _parse_sparse_entries(output):
    entries = []
    for token in output.split("\0"):
        if not token:
            continue
        if "\t" not in token:
            raise EvidenceError("malformed sparse index output")
        meta, path = token.split("\t", 1)
        fields = meta.split()
        if fields and fields[0] == "040000":
            entries.append(path)
    return sorted(entries)


def _git_config_bool(path, key):
    result = _run_git(path, "config", "--bool", "--get", key)
    if result.returncode == 1:
        return False
    if result.returncode != 0:
        raise EvidenceError("unable to read git config")
    value = result.stdout.strip()
    if value not in ("true", "false"):
        raise EvidenceError("invalid git boolean config")
    return value == "true"


def _collect_hidden_index_state(path):
    record = {
        "hidden_index_status_ok": False,
        "assume_unchanged": [],
        "skip_worktree": [],
        "sparse_index": False,
        "sparse_checkout": False,
        "sparse_entries": [],
        "hidden_index_error": None,
    }
    try:
        verbose = _git_ok(path, "ls-files", "-v", "-z")
        assume, skip = _parse_ls_files_verbose(verbose)
        sparse_output = _git_ok(path, "ls-files", "--sparse", "--stage", "-z")
        sparse_entries = _parse_sparse_entries(sparse_output)
        sparse_checkout = _git_config_bool(path, "core.sparseCheckout")
        sparse_index = _git_config_bool(path, "index.sparse")
    except (OSError, subprocess.SubprocessError, EvidenceError) as exc:
        record["hidden_index_error"] = str(exc)
        return record
    record.update({
        "hidden_index_status_ok": True,
        "assume_unchanged": assume,
        "skip_worktree": skip,
        "sparse_index": sparse_index,
        "sparse_checkout": sparse_checkout,
        "sparse_entries": sparse_entries,
    })
    return record


def _empty_worktree_state():
    return {
        "accessible": False,
        "head": None,
        "branch": None,
        "detached": False,
        "bare": False,
        "locked": False,
        "lock_reason": None,
        "prunable": False,
        "prunable_reason": None,
        "status": _empty_status(),
        "status_ok": False,
        "status_error": None,
        "in_progress": [],
        "submodules": [],
        "submodule_status_ok": True,
        "submodule_error": None,
        "hidden_index_status_ok": False,
        "assume_unchanged": [],
        "skip_worktree": [],
        "sparse_index": False,
        "sparse_checkout": False,
        "sparse_entries": [],
        "hidden_index_error": None,
        "local_files": _empty_local_files(),
    }


def _collect_in_progress(git_dir):
    return sorted({
        label
        for marker, label in IN_PROGRESS_MARKERS.items()
        if (Path(git_dir) / marker).exists()
    })


def _update_status_state(state, path):
    try:
        result = _run_git(
            path, "status", "--porcelain=v1", "-z", "--ignored=matching",
            "--untracked-files=all",
        )
    except (OSError, subprocess.SubprocessError) as exc:
        state["status_error"] = str(exc)
        return
    if result.returncode != 0:
        state["status_error"] = (result.stderr or result.stdout).strip()
        return
    try:
        state["status"] = parse_status_porcelain(result.stdout)
        state["status_ok"] = True
    except EvidenceError as exc:
        state["status_error"] = str(exc)


def _update_submodule_state(state, path):
    try:
        result = _run_git(path, "submodule", "status", "--recursive")
    except (OSError, subprocess.SubprocessError) as exc:
        state["submodule_status_ok"] = False
        state["submodule_error"] = str(exc)
        return
    if result.returncode != 0:
        state["submodule_status_ok"] = False
        state["submodule_error"] = (result.stderr or result.stdout).strip()
        return
    state["submodules"] = [
        line for line in result.stdout.splitlines() if line.strip()
    ]


def _collect_worktree_state(path):
    state = _empty_worktree_state()
    try:
        head = _git_ok(path, "rev-parse", "--verify", "HEAD").strip()
        git_dir = _git_ok(path, "rev-parse", "--absolute-git-dir").strip()
    except (OSError, subprocess.SubprocessError, EvidenceError):
        return state
    state["accessible"] = True
    state["head"] = full_sha(head) or head
    state["in_progress"] = _collect_in_progress(git_dir)
    _update_status_state(state, path)
    _update_submodule_state(state, path)
    state.update(_collect_hidden_index_state(path))
    return state


def _inaccessible_worktree_state(entry, path):
    state = _empty_worktree_state()
    state["head"] = entry.get("head")
    state["branch"] = entry.get("branch")
    state["detached"] = entry.get("detached", False)
    state["bare"] = entry.get("bare", False)
    state["locked"] = entry.get("locked", False)
    state["lock_reason"] = entry.get("lock_reason")
    state["prunable"] = entry.get("prunable", False) or not os.path.isdir(path)
    state["prunable_reason"] = entry.get("prunable_reason")
    state["hidden_index_status_ok"] = False
    state["local_files"] = _empty_local_files(
        "unavailable", "worktree is inaccessible"
    )
    return state


def _coalesce(first, second):
    return first if first else second


def _any(*values):
    return any(values)


def _base_worktree_entry(raw, index, current_worktree, main_path):
    listed_path = raw.get("path")
    path = _real(listed_path) if listed_path else ""
    branch_ref = raw.get("branch_ref")
    branch = None
    if branch_ref and branch_ref.startswith(REF_HEADS):
        branch = branch_ref[len(REF_HEADS):]
    return {
        "path": path,
        "listed_path": listed_path,
        "is_main": index == 0 or path == main_path,
        "is_current": path == current_worktree,
        "branch": branch,
        "branch_ref": branch_ref,
        "detached": bool(raw.get("detached")) or not branch,
        "bare": bool(raw.get("bare")),
        "locked": bool(raw.get("locked")),
        "lock_reason": raw.get("lock_reason"),
        "prunable": bool(raw.get("prunable")),
        "prunable_reason": raw.get("prunable_reason"),
        "head": full_sha(raw.get("head")) or raw.get("head"),
        "head_mismatch": False,
    }


def _merge_worktree_state(entry, state):
    entry["accessible"] = state["accessible"]
    entry["head"] = _coalesce(state["head"], entry["head"])
    entry["branch"] = _coalesce(entry["branch"], state["branch"])
    entry["detached"] = _any(entry["detached"], state["detached"], not entry["branch"])
    entry["bare"] = _any(entry["bare"], state["bare"])
    entry["locked"] = _any(entry["locked"], state["locked"])
    entry["lock_reason"] = _coalesce(entry["lock_reason"], state["lock_reason"])
    entry["prunable"] = _any(entry["prunable"], state["prunable"])
    entry["prunable_reason"] = _coalesce(entry["prunable_reason"], state["prunable_reason"])
    for key in (
        "status", "status_ok", "status_error", "in_progress", "submodules",
        "submodule_status_ok", "submodule_error", "hidden_index_status_ok",
        "assume_unchanged", "skip_worktree", "sparse_index",
        "sparse_checkout", "sparse_entries", "hidden_index_error",
        "local_files",
    ):
        entry[key] = state[key]
    if state["accessible"] and state["head"] and entry["head"] and state["head"] != entry["head"]:
        entry["head_mismatch"] = True


def _build_worktree_entry(raw, index, current_worktree, main_path):
    entry = _base_worktree_entry(raw, index, current_worktree, main_path)
    path = entry["path"]
    if path and os.path.isdir(path) and not entry["bare"]:
        state = _collect_worktree_state(path)
    else:
        state = _inaccessible_worktree_state(entry, path)
    _merge_worktree_state(entry, state)
    return entry


def _parse_upstream_short_ref(upstream_ref):
    if upstream_ref.startswith(REF_HEADS):
        return upstream_ref[len(REF_HEADS):]
    if upstream_ref.startswith(REF_REMOTES) and upstream_ref.count("/") >= 3:
        return upstream_ref.split("/", 3)[3]
    return upstream_ref


def _parse_upstream_fields(upstream, upstream_remote):
    if not upstream.startswith(REF_REMOTES):
        return upstream_remote, None
    parts = upstream[len(REF_REMOTES):].split("/", 1)
    if len(parts) != 2:
        return upstream_remote, None
    return _coalesce(upstream_remote, parts[0]), parts[1]


def _parse_branch_line(line):
    fields = line.split("\t")
    while len(fields) < 6:
        fields.append("")
    name, tip, upstream, upstream_remote, upstream_ref, upstream_track = fields[:6]
    if not name:
        return None
    short_ref = _parse_upstream_short_ref(upstream_ref)
    upstream_remote, upstream_name = _parse_upstream_fields(upstream, upstream_remote)
    return {
        "name": name,
        "tip": _coalesce(full_sha(tip), tip),
        "upstream": upstream or None,
        "upstream_remote": upstream_remote or None,
        "upstream_ref": _coalesce(short_ref, upstream_name) or None,
        "upstream_gone": "gone" in (upstream_track or "").lower(),
        "upstream_track": upstream_track or "",
    }


def _collect_local_branches(repo_path):
    output = _git_ok(
        repo_path, "for-each-ref",
        "--format=%(refname:short)\t%(objectname)\t%(upstream)\t%(upstream:remotename)\t%(upstream:remoteref)\t%(upstream:track)",
        REF_HEADS,
    )
    branches = []
    for line in output.splitlines():
        if not line.strip():
            continue
        parsed = _parse_branch_line(line)
        if parsed:
            branches.append(parsed)
    return branches


def _collect_remotes(repo_path):
    remotes = {}
    names = [line.strip() for line in _git_ok(repo_path, "remote").splitlines() if line.strip()]
    for remote in names:
        remotes[remote] = _collect_remote_config(repo_path, remote)
    return remotes


def _collect_remote_config(repo_path, remote):
    if not REMOTE_NAME_RE.fullmatch(remote):
        return {"name": remote, "url": None, "url_error": INVALID_REMOTE_NAME_MESSAGE}
    try:
        url = _git_ok(repo_path, "remote", "get-url", remote).strip()
    except EvidenceError as exc:
        return {"name": remote, "url": None, "url_error": str(exc)}
    return {"name": remote, "url": url, "url_error": None}


def _collect_common_dir(repo_path, root):
    try:
        common = _git_ok(
            repo_path, "rev-parse", "--path-format=absolute", "--git-common-dir"
        ).strip()
    except EvidenceError:
        common = _git_ok(repo_path, "rev-parse", "--git-common-dir").strip()
        if not os.path.isabs(common):
            common = os.path.join(root, common)
    return _real(common)


def collect_local_git(repo_path, generated_artifacts=None):
    root = _real(_git_ok(repo_path, "rev-parse", "--show-toplevel").strip())
    common = _collect_common_dir(repo_path, root)
    current_worktree = _real(_git_ok(repo_path, "rev-parse", "--show-toplevel").strip())
    raw_worktrees = parse_worktree_porcelain(
        _git_ok(repo_path, "worktree", "list", "--porcelain", "-z")
    )
    main_path = _real(raw_worktrees[0]["path"]) if raw_worktrees else None
    worktrees = [
        _build_worktree_entry(raw, index, current_worktree, main_path)
        for index, raw in enumerate(raw_worktrees)
    ]
    generated = set(generated_artifacts or ())
    for entry in worktrees:
        if entry.get("is_main") or not entry.get("accessible"):
            continue
        if not entry.get("status_ok"):
            entry["local_files"] = _empty_local_files(
                "unavailable", entry.get("status_error")
            )
            continue
        entry["local_files"] = _collect_local_file_inventory(
            entry["path"], main_path, entry.get("status"), generated,
        )
    return {
        "root": root,
        "git_common_dir": common,
        "current_worktree": current_worktree,
        "main_worktree": main_path,
        "worktrees": worktrees,
        "branches": _collect_local_branches(repo_path),
        "remotes": _collect_remotes(repo_path),
    }


def _object_exists(repo, sha):
    if not is_full_sha(sha):
        return False
    result = _run_git(repo, "cat-file", "-e", "%s^{commit}" % sha)
    return result.returncode == 0


def _status_block(raw, label, repo_identity):
    if not isinstance(raw, dict):
        return {"status": "unavailable", "reason": "missing %s evidence" % label}
    status = raw.get("status")
    if status not in ("available", "stale", "unavailable"):
        return {"status": "unavailable", "reason": "invalid %s status" % label}
    if raw.get("stale") is True:
        return {
            "status": "stale",
            "reason": raw.get("reason") or "%s evidence stale" % label,
        }
    if status != "available":
        return {"status": status, "reason": raw.get("reason")}
    if raw.get("verified") is not True:
        return {
            "status": "unavailable",
            "reason": raw.get("reason") or "%s evidence unverified" % label,
        }
    if normalize_repository(raw.get("repository")) != repo_identity:
        return {"status": "contradiction", "reason": "%s repository identity mismatch" % label}
    return {"status": "available", "reason": None}


def _pr_state_errors(raw, state, merged):
    errors = []
    if state not in ("open", "closed", "merged"):
        errors.append("pr-state-invalid")
    if state == "open" and merged:
        errors.append("pr-state-contradictory")
    if state == "merged" and not merged:
        errors.append("pr-state-contradictory")
    if state == "closed" and not merged and raw.get("merged") is True:
        errors.append("pr-state-contradictory")
    return errors


def _normalize_pr_merged(raw):
    merged = raw.get("merged")
    if merged is None and "merged_at" in raw:
        return raw.get("merged_at") is not None
    return merged if isinstance(merged, bool) else None


def _normalize_pr_state(raw, errors):
    raw_state = raw.get("state")
    state = raw_state.strip().lower() if isinstance(raw_state, str) else None
    merged = _normalize_pr_merged(raw)
    if merged is None:
        errors.append("pr-merged-status-invalid")
        merged = False
    errors.extend(_pr_state_errors(raw, state, merged))
    return (
        state,
        merged,
        state == "open" and not merged,
        state in ("closed", "merged") and merged,
        state == "closed" and not merged,
    )


def _pr_flag_errors(raw):
    errors = []
    if raw.get("verified") is not True:
        errors.append("pr-evidence-unverified")
    if raw.get("stale") is True:
        errors.append("pr-evidence-stale")
    if raw.get("contradictory") is True:
        errors.append("pr-evidence-contradictory")
    return errors


def _pr_identity_errors(record):
    errors = []
    if not all((record["repository"], record["base_repository"], record["head_repository"])):
        errors.append("pr-repository-identity-invalid")
    if not record["head_ref"] or not record["base_ref"]:
        errors.append("pr-ref-invalid")
    if not record["head_sha"]:
        errors.append("pr-head-sha-invalid")
    return errors


def _normalize_pr_entry(raw):
    if not isinstance(raw, dict):
        return {"errors": ["pr-evidence-invalid"], "raw_valid": False}
    record = {
        "raw_valid": True,
        "number": raw.get("number"),
        "repository": normalize_repository(raw.get("repository")),
        "base_repository": normalize_repository(raw.get("base_repository")),
        "head_repository": normalize_repository(raw.get("head_repository")),
        "head_ref": raw.get("head_ref") if isinstance(raw.get("head_ref"), str) else None,
        "base_ref": raw.get("base_ref") if isinstance(raw.get("base_ref"), str) else None,
        "head_sha": full_sha(raw.get("head_sha")),
        "merge_commit_sha": full_sha(raw.get("merge_commit_sha")),
        "verified": raw.get("verified") is True,
        "stale": raw.get("stale") is True,
    }
    errors = _pr_identity_errors(record) + _pr_flag_errors(raw)
    state, merged, is_open, is_merged, is_closed = _normalize_pr_state(raw, errors)
    if is_merged and not record["merge_commit_sha"]:
        errors.append("pr-merge-commit-invalid")
    record.update({
        "state": state,
        "merged": merged,
        "is_open": is_open,
        "is_merged": is_merged,
        "is_closed_unmerged": is_closed,
        "errors": errors,
    })
    return record


def _normalize_stack_branches(raw):
    branches = []
    if not isinstance(raw, list):
        return branches, False
    valid = True
    for item in raw:
        if isinstance(item, dict):
            branch = item.get("branch") or item.get("name")
        else:
            branch = item
        if not isinstance(branch, str) or not branch.strip():
            valid = False
            continue
        branches.append(branch.strip())
    return sorted(set(branches)), valid


def _normalize_stack_entry(raw):
    if not isinstance(raw, dict):
        return {"errors": ["stack-evidence-invalid"], "active": False, "branches": []}
    errors = []
    repository = normalize_repository(raw.get("repository"))
    if not repository:
        errors.append("stack-repository-identity-invalid")
    if raw.get("verified") is not True:
        errors.append("stack-evidence-unverified")
    if raw.get("stale") is True:
        errors.append("stack-evidence-stale")
    if raw.get("contradictory") is True:
        errors.append("stack-evidence-contradictory")
    active = raw.get("active")
    if not isinstance(active, bool):
        errors.append("stack-active-status-invalid")
        active = False
    branches, branches_valid = _normalize_stack_branches(raw.get("branches"))
    if not branches_valid:
        errors.append("stack-branches-invalid")
    return {
        "repository": repository,
        "active": active,
        "verified": raw.get("verified") is True,
        "stale": raw.get("stale") is True,
        "branches": branches,
        "errors": sorted(set(errors)),
    }


def _freshness_record(external):
    raw = external.get("freshness") if isinstance(external, dict) else None
    if not isinstance(raw, dict):
        return {
            "status": "invalid",
            "reason": "freshness evidence missing",
            "captured_at": None,
            "nonce": None,
        }
    nonce = raw.get("nonce")
    if (
        not isinstance(nonce, str) or not 8 <= len(nonce) <= 256
        or any(ord(char) < 32 or ord(char) == 127 for char in nonce)
    ):
        return {
            "status": "invalid",
            "reason": "freshness nonce invalid",
            "captured_at": None,
            "nonce": None,
        }
    captured = _parse_iso_utc(raw.get("captured_at"))
    if captured is None:
        return {
            "status": "invalid",
            "reason": "freshness captured_at invalid or missing timezone",
            "captured_at": None,
            "nonce": nonce,
        }
    return {
        "status": "available",
        "reason": None,
        "captured_at": captured.isoformat().replace("+00:00", "Z"),
        "nonce": nonce,
    }


def _repository_evidence(external):
    raw = external.get("repository")
    identity = None
    status = "unavailable"
    reason = "missing repository evidence"
    if isinstance(raw, dict):
        identity = normalize_repository(raw.get("identity"))
        if not identity:
            reason = "invalid repository identity"
        elif raw.get("verified") is not True:
            reason = raw.get("reason") or "repository identity unverified"
        elif raw.get("stale") is True:
            status = "stale"
            reason = raw.get("reason") or "repository evidence stale"
        else:
            status = "available"
            reason = None
    return {
        "identity": identity,
        "status": status,
        "reason": reason,
    }


def _remote_identity(raw, url):
    if not isinstance(raw, dict):
        return None, "unavailable", "remote identity evidence missing"
    repository = normalize_repository(raw.get("repository"))
    if not repository:
        return None, "unavailable", "remote repository identity invalid"
    if raw.get("verified") is not True:
        status = "stale" if raw.get("stale") is True else "unavailable"
        return repository, status, raw.get("reason") or "remote identity unverified"
    if raw.get("stale") is True:
        return repository, "stale", raw.get("reason") or "remote identity evidence stale"
    parsed = parse_remote_repository(url)
    if parsed and parsed != repository:
        return repository, "unavailable", "remote URL identity mismatch"
    return repository, None, None


def _build_remote_record(name, local_remote, raw, repo_path):
    repository, status_override, reason = _remote_identity(raw, local_remote.get("url"))
    heads = collect_remote_heads(repo_path, name)
    if status_override:
        return {
            "name": name,
            "url": local_remote.get("url"),
            "repository": repository,
            "identity_verified": False,
            "status": status_override,
            "reason": reason,
            "heads": heads["heads"],
        }
    if heads["status"] != "available":
        return {
            "name": name,
            "url": local_remote.get("url"),
            "repository": repository,
            "identity_verified": True,
            "status": heads["status"],
            "reason": heads["reason"],
            "heads": heads["heads"],
        }
    return {
        "name": name,
        "url": local_remote.get("url"),
        "repository": repository,
        "identity_verified": True,
        "status": "available",
        "reason": None,
        "heads": heads["heads"],
    }


def _integration_remote_failure(local_branch, remote, repo_identity, branch):
    if not local_branch:
        return "unavailable", "integration local branch missing"
    if not remote:
        return "unavailable", "integration remote not configured"
    if remote["status"] != "available":
        return remote["status"], remote["reason"] or "integration remote unavailable"
    if remote["repository"] != repo_identity:
        return "contradiction", "integration remote repository mismatch"
    if branch not in remote["heads"]:
        return "unavailable", "integration remote branch missing"
    return None, None


def _apply_integration_tip(record, raw, repo, remote_tip):
    record["remote_tip"] = remote_tip
    expected = raw.get("remote_tip")
    if expected is not None and full_sha(expected) != remote_tip:
        record["status"] = "stale"
        record["reason"] = "integration remote tip mismatch"
    elif not _object_exists(repo, remote_tip):
        record["status"] = "unavailable"
        record["reason"] = "integration tip not available locally"
    else:
        record["status"] = "available"
        record["reason"] = None


def _integration_evidence(external, local, remotes, repo_identity, repo_status):
    raw = external.get("integration")
    record = {
        "branch": None,
        "remote": None,
        "repository": None,
        "local_tip": None,
        "remote_tip": None,
        "local_matches_remote": False,
        "status": "unavailable",
        "reason": "missing integration evidence",
    }
    if not isinstance(raw, dict):
        return record
    branch = raw.get("branch") if isinstance(raw.get("branch"), str) else None
    remote_name = raw.get("remote") if isinstance(raw.get("remote"), str) else None
    record["branch"] = branch or None
    record["remote"] = remote_name or None
    if not record["branch"] or not record["remote"]:
        record["reason"] = "integration branch or remote missing"
        return record
    if repo_status != "available":
        record["reason"] = "repository identity unavailable"
        return record
    local_branch = next(
        (item for item in local["branches"] if item["name"] == record["branch"]),
        None,
    )
    remote = remotes.get(record["remote"])
    failure_status, failure_reason = _integration_remote_failure(
        local_branch, remote, repo_identity, record["branch"]
    )
    if failure_status:
        record["status"] = failure_status
        record["reason"] = failure_reason
        return record
    remote_tip = remote["heads"][record["branch"]]
    record["repository"] = remote["repository"]
    record["local_tip"] = local_branch["tip"]
    record["local_matches_remote"] = local_branch["tip"] == remote_tip
    _apply_integration_tip(record, raw, local["root"], remote_tip)
    return record


def _pr_and_stack_evidence(external, key, item_key, repo_identity, normalizer):
    status = _status_block(external.get(key), key.rsplit("_", 1)[0], repo_identity)
    raw_items = external.get(item_key)
    if status["status"] == "available" and not isinstance(raw_items, list):
        status = {"status": "unavailable", "reason": "%s list missing or invalid" % item_key}
    items = [normalizer(item) for item in raw_items] if isinstance(raw_items, list) else []
    return status, items


def _in_use_evidence(external, field):
    raw = external.get(field, [])
    valid = isinstance(raw, list) and all(isinstance(item, str) and item for item in raw)
    return (raw, valid) if valid else ([], False)


def _policy_patterns(external, protected_branches):
    raw = external.get("protected_branches", [])
    valid = (
        isinstance(raw, list)
        and all(isinstance(item, str) and item for item in raw)
    )
    patterns = list(raw) if valid else []
    if protected_branches:
        patterns.extend(item for item in protected_branches if isinstance(item, str) and item)
    return sorted(set(patterns)), valid


def _prune_evidence(external):
    raw = external.get("prune")
    prune = {"worktree_metadata": [], "remote_tracking_refs": []}
    if not isinstance(raw, dict):
        return prune
    for key in prune:
        value = raw.get(key, [])
        if isinstance(value, list) and all(isinstance(item, dict) for item in value):
            prune[key] = value
    return prune


def build_evidence(repo_path, external, protected_branches=None):
    if not isinstance(external, dict):
        raise EvidenceError("external evidence must be a JSON object")
    generated_artifacts, generated_valid = _generated_artifacts_evidence(external)
    local = collect_local_git(repo_path, generated_artifacts)
    repository = _repository_evidence(external)
    repo_status = repository["status"]
    repo_identity = repository["identity"]
    repository.update({
        "root": local["root"],
        "git_common_dir": local["git_common_dir"],
        "current_worktree": local["current_worktree"],
        "main_worktree": local["main_worktree"],
    })
    external_remotes = external.get("remotes")
    if not isinstance(external_remotes, dict):
        external_remotes = {}
    remotes = {
        name: _build_remote_record(
            name, local_remote, external_remotes.get(name), repo_path
        )
        for name, local_remote in local["remotes"].items()
    }
    integration = _integration_evidence(
        external, local, remotes, repo_identity, repo_status
    )
    pr_evidence, prs = _pr_and_stack_evidence(
        external, "pr_status", "prs", repo_identity, _normalize_pr_entry
    )
    stack_evidence, stacks = _pr_and_stack_evidence(
        external, "stack_status", "stacks", repo_identity, _normalize_stack_entry
    )
    raw_worktrees, worktrees_valid = _in_use_evidence(external, "in_use_worktrees")
    raw_branches, branches_valid = _in_use_evidence(external, "in_use_branches")
    in_use_worktrees = sorted({_real(item) for item in raw_worktrees})
    in_use_branches = sorted(set(raw_branches))
    patterns, patterns_valid = _policy_patterns(external, protected_branches)
    return {
        "schema_version": SCHEMA_VERSION,
        "freshness": _freshness_record(external),
        "repository": repository,
        "remotes": remotes,
        "integration": integration,
        "pr_evidence": pr_evidence,
        "prs": prs,
        "stack_evidence": stack_evidence,
        "stacks": stacks,
        "in_use_worktrees": in_use_worktrees,
        "in_use_worktrees_valid": worktrees_valid,
        "in_use_branches": in_use_branches,
        "in_use_branches_valid": branches_valid,
        "protected_branches": patterns,
        "protected_branches_valid": patterns_valid,
        "generated_artifacts": sorted(generated_artifacts),
        "generated_artifacts_valid": generated_valid,
        "prune": _prune_evidence(external),
        "local": local,
    }


def _is_protected(branch, evidence, main_branch):
    integration_branch = evidence["integration"]["branch"]
    if branch == integration_branch:
        return "integration-branch"
    if main_branch and branch == main_branch:
        return "main-branch"
    for pattern in evidence.get("protected_branches", []):
        if fnmatch.fnmatchcase(branch, pattern):
            return "protected-branch"
    return None


def _new_pr_info():
    return {
        "block_reasons": [],
        "details": {},
        "open_heads": [],
        "open_bases": [],
        "merged_records": [],
        "closed_records": [],
        "head_repositories": set(),
    }


def _pr_record_errors(record, repository):
    errors = set(record.get("errors", []))
    if record.get("repository") != repository:
        errors.add("pr-repository-mismatch")
    if record.get("base_repository") != repository:
        errors.add("pr-repository-mismatch")
    return errors


def _record_open_pr(info, record, branch):
    if record.get("head_ref") == branch:
        info["open_heads"].append({
            "number": record.get("number"),
            "head_repository": record.get("head_repository"),
            "head_sha": record.get("head_sha"),
        })
    if record.get("base_ref") == branch:
        info["open_bases"].append({
            "number": record.get("number"),
            "head_ref": record.get("head_ref"),
            "head_repository": record.get("head_repository"),
        })


def _record_pr_for_branch(info, record, branch, errors):
    has_errors = bool(errors)
    if has_errors:
        info["block_reasons"].extend(sorted(errors))
        info["details"].setdefault("pr_errors", []).append({
            "number": record.get("number"),
            "errors": sorted(errors),
        })
    if record.get("head_ref") == branch and record.get("head_repository"):
        info["head_repositories"].add(record["head_repository"])
    if record.get("is_open") and not has_errors:
        _record_open_pr(info, record, branch)
    if record.get("is_merged") and record.get("head_ref") == branch and not has_errors:
        info["merged_records"].append(record)
    if record.get("is_closed_unmerged") and record.get("head_ref") == branch:
        info["closed_records"].append(record)


def _finalize_pr_info(info):
    info["block_reasons"] = sorted(set(info["block_reasons"]))
    open_heads = info["open_heads"]
    distinct_heads = {(item["head_repository"], item["head_sha"]) for item in open_heads}
    if len(open_heads) > 1 and len(distinct_heads) > 1:
        info["block_reasons"] = sorted(set(info["block_reasons"] + ["ambiguous-pr-evidence"]))
    info["head_repositories"] = sorted(info["head_repositories"])


def _analyze_prs(evidence):
    repository = evidence["repository"]["identity"]
    branches = {item["name"] for item in evidence["local"]["branches"]}
    analysis = {name: _new_pr_info() for name in branches}
    pr_status = evidence["pr_evidence"]["status"]
    if pr_status != "available":
        return analysis, ["pr-evidence-%s" % pr_status]
    global_reasons = []
    for record in evidence["prs"]:
        if not record.get("raw_valid", True):
            global_reasons.append("pr-evidence-invalid")
            continue
        errors = _pr_record_errors(record, repository)
        relevant = sorted({
            name for name in (record.get("head_ref"), record.get("base_ref"))
            if name in analysis
        })
        if not relevant:
            if errors:
                global_reasons.append("pr-evidence-invalid")
            continue
        for branch in relevant:
            _record_pr_for_branch(analysis[branch], record, branch, errors)
    for info in analysis.values():
        _finalize_pr_info(info)
    return analysis, sorted(set(global_reasons))


def _analyze_stacks(evidence):
    active = set()
    stack_status = evidence["stack_evidence"]["status"]
    if stack_status != "available":
        return active, ["stack-evidence-%s" % stack_status]
    repository = evidence["repository"]["identity"]
    global_reasons = []
    for record in evidence["stacks"]:
        errors = set(record.get("errors", []))
        if record.get("repository") != repository:
            errors.add("stack-repository-mismatch")
        if errors:
            global_reasons.append("stack-evidence-invalid")
            continue
        if record.get("active"):
            active.update(record["branches"])
    return active, sorted(set(global_reasons))


def _ancestry_checker(repo, cache):
    def check(ancestor, descendant):
        key = (ancestor, descendant)
        if key in cache:
            return cache[key]
        if not is_full_sha(ancestor) or not is_full_sha(descendant):
            cache[key] = None
            return None
        if ancestor == descendant:
            cache[key] = True
            return True
        try:
            result = _run_git(repo, "merge-base", "--is-ancestor", ancestor, descendant)
        except (OSError, subprocess.SubprocessError):
            cache[key] = None
            return None
        if result.returncode == 0:
            cache[key] = True
        elif result.returncode == 1:
            cache[key] = False
        else:
            cache[key] = None
        return cache[key]
    return check


def _published_expected(branch, branch_pr, remotes):
    expected_repositories = {
        repo for repo in branch_pr.get("head_repositories", []) if repo
    }
    expected_remotes = set()
    upstream_remote = branch.get("upstream_remote")
    if upstream_remote:
        expected_remotes.add(upstream_remote)
        remote = remotes.get(upstream_remote)
        if remote and remote.get("repository"):
            expected_repositories.add(remote["repository"])
    return expected_repositories, expected_remotes


def _new_published_context(expected_repositories, expected_remotes):
    return {
        "expected_repositories": expected_repositories,
        "expected_remotes": expected_remotes,
        "remote_failures": [],
        "reasons": [],
        "checked": [],
        "candidates": [],
        "possible_unpushed": False,
        "saw_remote_branch": False,
    }


def _remote_is_relevant(name, remote, context):
    if not context["expected_repositories"] and not context["expected_remotes"]:
        return True
    if name in context["expected_remotes"]:
        return True
    return remote.get("repository") in context["expected_repositories"]


def _remote_ref_names(branch, remote_name):
    names = [branch["name"]]
    if remote_name == branch.get("upstream_remote") and branch.get("upstream_ref"):
        names.append(branch["upstream_ref"])
    return list(dict.fromkeys(names))


def _inspect_published_ref(context, branch, remote_name, remote, ref_name, ancestry):
    if ref_name not in remote["heads"]:
        return
    context["saw_remote_branch"] = True
    remote_tip = full_sha(remote["heads"][ref_name])
    context["checked"].append({
        "remote": remote_name,
        "repository": remote.get("repository"),
        "ref": REF_HEADS + ref_name,
        "remote_tip": remote_tip,
    })
    if not remote_tip:
        return
    local_tip = branch["tip"]
    reachable = ancestry(local_tip, remote_tip)
    if reachable is True:
        context["candidates"].append({
            "kind": "published",
            "remote": remote_name,
            "repository": remote.get("repository"),
            "ref": REF_HEADS + ref_name,
            "remote_tip": remote_tip,
            "local_tip": local_tip,
            "exact_tip_match": remote_tip == local_tip,
        })
    elif reachable is None:
        context["reasons"].append("remote-tip-unavailable")
    elif ancestry(remote_tip, local_tip) is True:
        context["possible_unpushed"] = True


def _inspect_published_remote(context, branch, remote_name, remote, ancestry):
    if remote["status"] != "available":
        context["remote_failures"].append({
            "remote": remote_name,
            "status": remote["status"],
            "reason": remote.get("reason") or remote["status"],
        })
        context["reasons"].append("remote-evidence-%s" % remote["status"])
        return
    for ref_name in _remote_ref_names(branch, remote_name):
        _inspect_published_ref(
            context, branch, remote_name, remote, ref_name, ancestry
        )


def _check_expected_remote_failures(context, remotes):
    for name in sorted(context["expected_remotes"]):
        if name not in remotes:
            context["remote_failures"].append({
                "remote": name, "reason": "upstream remote not configured",
            })
    if context["expected_repositories"] and not any(
        remote.get("repository") in context["expected_repositories"]
        for remote in remotes.values()
    ):
        context["remote_failures"].append({
            "reason": "no configured remote matches verified repository identity",
        })


def _check_unscoped_remote_checks(context, branch, remotes):
    for name, remote in remotes.items():
        if remote["status"] != "available":
            context["remote_failures"].append({
                "remote": name,
                "status": remote["status"],
                "reason": remote.get("reason") or remote["status"],
            })
            context["reasons"].append("remote-evidence-%s" % remote["status"])
    matching_names = [
        name for name, remote in remotes.items()
        if branch["name"] in remote.get("heads", {})
    ]
    if len(matching_names) > 1:
        context["reasons"].append("ambiguous-remote-proof")


def _unique_published_candidates(candidates):
    unique = {}
    for candidate in candidates:
        key = (candidate["repository"], candidate["ref"], candidate["remote_tip"])
        unique.setdefault(key, candidate)
    return unique


def _published_result(context, branch):
    details = {
        "remote_failures": context["remote_failures"],
        "checked": context["checked"],
    }
    if branch.get("upstream") and branch.get("upstream_gone"):
        details["upstream_gone"] = True
    return {
        "proof": None,
        "reasons": sorted(set(context["reasons"])),
        "details": details,
        "unpushed": context["possible_unpushed"],
    }


def _no_candidate_published_reasons(context, branch):
    reasons = list(context["reasons"])
    possible_unpushed = context["possible_unpushed"]
    if possible_unpushed or (not context["saw_remote_branch"] and not branch.get("upstream_gone")):
        reasons.append("unpushed-commits")
    if branch.get("upstream_gone"):
        reasons.append("upstream-gone")
    elif not context["saw_remote_branch"]:
        reasons.append("not-pushed")
    return reasons


def _select_published_proof(unique):
    if len(unique) != 1:
        return None
    return min(
        unique.values(),
        key=lambda item: (
            item["repository"] or "", item["ref"], item["remote"], item["remote_tip"],
        ),
    )


def _published_with_problems(context, branch, unique):
    if unique:
        context["reasons"].append(
            "ambiguous-remote-proof" if len(unique) > 1 else "remote-evidence-unavailable"
        )
    reasons = list(context["reasons"])
    if context["remote_failures"] and not any(
        reason.startswith("remote-evidence-") for reason in reasons
    ):
        reasons.append("remote-evidence-unavailable")
    result = _published_result(context, branch)
    result["reasons"] = sorted(set(reasons))
    return result


def _analyze_published(branch, evidence, branch_pr, ancestry):
    remotes = evidence["remotes"]
    expected_repos, expected_remotes = _published_expected(branch, branch_pr, remotes)
    context = _new_published_context(expected_repos, expected_remotes)
    relevant = [
        (name, remote) for name, remote in sorted(remotes.items())
        if _remote_is_relevant(name, remote, context)
    ]
    for name, remote in relevant:
        _inspect_published_remote(context, branch, name, remote, ancestry)
    _check_expected_remote_failures(context, remotes)
    if not expected_repos and not expected_remotes:
        _check_unscoped_remote_checks(context, branch, remotes)
    unique = _unique_published_candidates(context["candidates"])
    if context["reasons"] or context["remote_failures"]:
        return _published_with_problems(context, branch, unique)
    if unique:
        return _published_selection_result(context, branch, unique)
    result = _published_result(context, branch)
    result["reasons"] = sorted(set(_no_candidate_published_reasons(context, branch)))
    return result


def _published_selection_result(context, branch, unique):
    if len(unique) > 1:
        result = _published_result(context, branch)
        result["reasons"] = ["ambiguous-remote-proof"]
        return result
    proof = _select_published_proof(unique)
    return {
        "proof": proof,
        "reasons": [],
        "details": {
            "remote_failures": context["remote_failures"],
            "checked": context["checked"],
        },
        "unpushed": False,
    }


def _merged_pr_proof(record, integration_tip, ancestry):
    merge_commit = record.get("merge_commit_sha")
    integrated = ancestry(merge_commit, integration_tip)
    if integrated is True:
        return {
            "kind": "merged-pr",
            "pr": record.get("number"),
            "repository": record.get("repository"),
            "head_repository": record.get("head_repository"),
            "head_ref": record.get("head_ref"),
            "head_sha": record.get("head_sha"),
            "base_ref": record.get("base_ref"),
            "merge_commit_sha": merge_commit,
            "integration_branch": None,
            "integration_tip": integration_tip,
        }, None
    if integrated is None:
        return None, "merge-commit-unavailable"
    return None, "merged-pr-not-integrated"


def _merged_pr_proofs(branch_pr, branch_tip, integration, ancestry):
    integration_tip = integration.get("remote_tip")
    proofs = []
    reasons = []
    hidden_head = False
    for record in branch_pr.get("merged_records", []):
        if record.get("head_sha") != branch_tip:
            hidden_head = True
            continue
        proof, reason = _merged_pr_proof(record, integration_tip, ancestry)
        if proof:
            proof["integration_branch"] = integration.get("branch")
            proofs.append(proof)
        else:
            reasons.append(reason)
    return proofs, reasons, hidden_head


def _analyze_merged(branch, evidence, branch_pr, ancestry):
    integration = evidence["integration"]
    integration_tip = integration.get("remote_tip")
    if integration.get("status") != "available" or not is_full_sha(integration_tip):
        return {
            "proof": None,
            "reasons": ["integration-evidence-unavailable"],
            "details": {},
        }
    exact = ancestry(branch["tip"], integration_tip)
    if exact is True:
        return {
            "proof": {
                "kind": "ancestry",
                "integration_branch": integration.get("branch"),
                "integration_tip": integration_tip,
                "local_tip": branch["tip"],
            },
            "reasons": [],
            "details": {},
        }
    reasons = []
    if exact is None:
        reasons.append("integration-ancestry-unavailable")
    proofs, proof_reasons, hidden_head = _merged_pr_proofs(
        branch_pr, branch["tip"], integration, ancestry
    )
    reasons.extend(proof_reasons)
    if proofs:
        proofs.sort(key=lambda item: (
            item["pr"] if isinstance(item["pr"], int) else 0,
            item["merge_commit_sha"],
        ))
        return {"proof": proofs[0], "reasons": [], "details": {}}
    if hidden_head:
        reasons.append("reused-branch-or-changed-pr-head")
    if exact is False:
        reasons.append("not-merged")
    return {"proof": None, "reasons": sorted(set(reasons)), "details": {}}


def _common_baseline(evidence):
    reasons = []
    if evidence["repository"]["status"] != "available":
        reasons.append("repository-evidence-%s" % evidence["repository"]["status"])
    if evidence["freshness"]["status"] != "available":
        reasons.append("evidence-freshness-invalid")
    if not evidence["in_use_worktrees_valid"] or not evidence["in_use_branches_valid"]:
        reasons.append("active-session-evidence-invalid")
    if not evidence["protected_branches_valid"]:
        reasons.append("policy-evidence-invalid")
    return sorted(set(reasons))


def _worktree_baseline(evidence):
    reasons = list(_common_baseline(evidence))
    if not evidence.get("generated_artifacts_valid", True):
        reasons.append("generated-artifacts-evidence-invalid")
    return sorted(set(reasons))


def _branch_baseline(evidence, pr_global, stack_global):
    reasons = list(_common_baseline(evidence))
    for key, label in (
        ("integration", "integration-evidence"),
        ("pr_evidence", "pr-evidence"),
        ("stack_evidence", "stack-evidence"),
    ):
        status = evidence[key]["status"]
        if status != "available":
            reasons.append("%s-%s" % (label, status))
    reasons.extend(pr_global)
    reasons.extend(stack_global)
    return sorted(set(reasons))


def _local_review_reasons(review_records):
    sources = set()
    for record in review_records:
        sources.update(record.get("sources", []))
    reasons = {
        reason for source, reason in SOURCE_REASON if source in sources
    }
    if review_records and not reasons:
        reasons.add("local-files-require-review")
    return reasons


def _add_local_review_details(details, status, local_files, review_records):
    if review_records:
        details["review_files"] = [
            {
                "path": record["path"],
                "category": record["category"],
                "reason": record["reason"],
            }
            for record in review_records
        ]
        details["local_file_preservation"] = _preservation_items(local_files)
    ignored = status["ignored"] or any(
        "ignored" in record.get("sources", [])
        for record in local_files.get("files", [])
    )
    if ignored:
        details["ignored_remediation"] = (
            "Remediation: review local files against the main worktree; "
            "identical files and recognized disposable generated artifacts "
            "may be removed normally, while unique/modified/deleted/unknown "
            "files require preservation (copy, merge or backup) or an "
            "explicit candidate-specific discard override."
        )


def _local_eligibility_reasons(local_files):
    categories = {
        record.get("category") for record in local_files.get("files", [])
    }
    reasons = []
    if "identical" in categories:
        reasons.append("verified-identical-local-files")
    if "disposable_generated" in categories:
        reasons.append("disposable-generated-artifacts")
    return reasons


def _preservation_items(local_files):
    items = []
    for record in local_files.get("files", []):
        category = record.get("category")
        action = PRESERVATION_ACTIONS.get(category)
        if not action:
            continue
        items.append({
            "path": record["path"],
            "category": category,
            "recommendation": action[0],
            "suggestion": action[1],
        })
    return items


def _discard_block(item, classification):
    if classification != "requires_review":
        return {
            "required": False,
            "eligible": False,
            "confirmation_digest": None,
            "files": [],
            "consequence": None,
        }
    review_records = [
        record for record in item["local_files"].get("files", [])
        if record.get("category") not in SAFE_FILE_CATEGORIES
    ]
    return {
        "required": True,
        "eligible": True,
        "confirmation_digest": digest({
            "kind": "discard-worktree",
            "path": item["path"],
            "worktree_fingerprint": item["fingerprint"],
            "files": review_records,
        }),
        "files": [record["path"] for record in review_records],
        "consequence": (
            "force-removing this exact unused worktree permanently discards "
            "the listed unique, modified, deleted or unknown local files"
        ),
    }


def _force_block(item, classification):
    local_files = item["local_files"]
    files = local_files.get("files", [])
    eligible = (
        local_files.get("status") == "available"
        and bool(files)
        and classification in ("safe_to_remove", "requires_review")
    )
    discard_digest = None
    if classification == "requires_review":
        discard_digest = item["discard"].get("confirmation_digest")
    return {
        "eligible": eligible,
        "confirmation_digest": digest({
            "kind": "force-remove-worktree",
            "path": item["path"],
            "worktree_fingerprint": item["fingerprint"],
            "files": files,
            "discard_digest": discard_digest,
        }) if eligible else None,
        "files": [record["path"] for record in files] if eligible else [],
        "consequence": (
            "force-removing this exact unused worktree permanently discards "
            "the listed reviewed local files"
        ) if eligible else None,
    }


class _Evaluation:
    def __init__(self, evidence, ancestry):
        self.evidence = evidence
        self.local = evidence["local"]
        self.ancestry = ancestry
        self.repository_identity = evidence["repository"]["identity"]
        self.pr_analysis, pr_global = _analyze_prs(evidence)
        self.active_stacks, stack_global = _analyze_stacks(evidence)
        self.worktree_baseline = _worktree_baseline(evidence)
        self.branch_baseline = _branch_baseline(evidence, pr_global, stack_global)
        self.branches_by_name = {item["name"]: item for item in self.local["branches"]}
        self.main_branch = next(
            (wt["branch"] for wt in self.local["worktrees"] if wt.get("is_main") and wt.get("branch")),
            None,
        )
        self.in_use_worktrees = set(evidence["in_use_worktrees"])
        self.in_use_branches = set(evidence["in_use_branches"])
        self.published_cache = {}
        self.merged_cache = {}
        self.worktree_items = {}
        self.worktrees_by_branch = {}
        for wt in self.local["worktrees"]:
            if wt.get("branch"):
                self.worktrees_by_branch.setdefault(wt["branch"], []).append(wt)

    def pr(self, name):
        return self.pr_analysis.get(name, EMPTY_PR_ANALYSIS)

    def published(self, branch):
        name = branch["name"]
        if name not in self.published_cache:
            self.published_cache[name] = _analyze_published(
                branch, self.evidence, self.pr(name), self.ancestry
            )
        return self.published_cache[name]

    def merged(self, branch):
        name = branch["name"]
        if name not in self.merged_cache:
            self.merged_cache[name] = _analyze_merged(
                branch, self.evidence, self.pr(name), self.ancestry
            )
        return self.merged_cache[name]

    def protection(self, branch_name):
        return _is_protected(branch_name, self.evidence, self.main_branch) if branch_name else None

    def build_worktree_item(self, wt):
        path = wt["path"]
        branch_name = wt.get("branch")
        branch = self.branches_by_name.get(branch_name) if branch_name else None
        reasons = list(self.worktree_baseline)
        details = {}
        protection = self.protection(branch_name)
        self._add_location_reasons(wt, reasons, details)
        self._add_git_state_reasons(wt, branch_name, protection, reasons, details)
        local_files = wt.get("local_files") or _empty_local_files()
        review_reasons = self._add_status_reasons(wt, reasons, details, local_files)
        self._add_hidden_reasons(wt, reasons, details)
        in_use = path in self.in_use_worktrees
        if in_use:
            reasons.append("active-session")
        if branch_name and branch_name in self.in_use_branches:
            reasons.append("active-session-branch")
        published, merged, eligible_reasons = self._worktree_proof(
            branch, branch_name, reasons, details
        )
        reasons = sorted(set(reasons))
        eligible = not reasons and branch is not None
        if eligible:
            eligible_reasons.extend(_local_eligibility_reasons(local_files))
        if eligible:
            classification = "safe_to_remove"
        elif (
            branch is not None
            and local_files.get("requires_review")
            and review_reasons
            and set(reasons) <= set(review_reasons)
        ):
            classification = "requires_review"
        else:
            classification = "in_use"
        item_reasons = self._worktree_item_reasons(eligible, eligible_reasons, reasons)
        pr_info = self.pr(branch_name) if branch_name else EMPTY_PR_ANALYSIS
        item = {
            "path": path,
            "listed_path": wt.get("listed_path"),
            "branch": branch_name,
            "head": wt.get("head"),
            "classification": classification,
            "eligible": eligible,
            "reasons": item_reasons,
            "details": details,
            "local_files": local_files,
            "preservation": _preservation_items(local_files),
            "evidence": {
                "published": published.get("proof") if published else None,
                "merged": merged.get("proof") if merged else None,
                "open_pr_heads": pr_info.get("open_heads", []),
                "open_pr_bases": pr_info.get("open_bases", []),
                "active_stack_dependency": bool(
                    branch_name and branch_name in self.active_stacks
                ),
            },
            "requires_unused_confirmation": classification != "in_use",
        }
        item["fingerprint"] = digest(self._worktree_fingerprint(
            wt, item, protection, in_use, branch_name
        ))
        item["discard"] = _discard_block(item, classification)
        item["force"] = _force_block(item, classification)
        return item

    def _worktree_proof(self, branch, branch_name, reasons, details):
        if self.worktree_baseline or branch is None:
            if branch is None and branch_name:
                reasons.append("not-published-or-merged")
            return None, None, []
        published = self.published(branch)
        merged = self.merged(branch)
        eligible_reasons = []
        self._add_worktree_proof_reasons(
            published, merged, reasons, details, eligible_reasons
        )
        return published, merged, eligible_reasons

    def _worktree_item_reasons(self, eligible, eligible_reasons, reasons):
        if not eligible:
            return reasons
        return sorted(set(
            eligible_reasons + ["clean-worktree", "unused-confirmation-required"]
        ))

    def _add_location_reasons(self, wt, reasons, details):
        for key, reason in (
            ("is_main", "main-worktree"),
            ("is_current", "current-worktree"),
            ("bare", "bare-worktree"),
            ("locked", "locked-worktree"),
            ("detached", "detached-worktree"),
        ):
            if wt.get(key):
                reasons.append(reason)
        if wt.get("prunable") and not wt.get("accessible"):
            reasons.append("prunable-worktree")
        if not wt.get("accessible"):
            reasons.append("inaccessible-worktree")
        if wt.get("lock_reason"):
            details["lock_reason"] = wt["lock_reason"]

    def _add_git_state_reasons(self, wt, branch_name, protection, reasons, details):
        if branch_name is None and wt.get("branch"):
            reasons.append("unknown-branch")
        if wt.get("head_mismatch"):
            reasons.append("worktree-head-mismatch")
        if protection:
            reasons.append(protection)
        if wt.get("in_progress"):
            reasons.append("git-operation-in-progress")
            details["in_progress"] = wt["in_progress"]
        if not wt.get("submodule_status_ok", True):
            reasons.append("submodule-status-unavailable")
            if wt.get("submodule_error"):
                details["submodule_error"] = wt["submodule_error"]
        elif wt.get("submodules"):
            reasons.append("submodules-present")
            details["submodules"] = wt["submodules"][:20]

    def _add_status_reasons(self, wt, reasons, details, local_files):
        if not wt.get("status_ok"):
            reasons.append("worktree-status-unavailable")
            if wt.get("status_error"):
                details["status_error"] = wt["status_error"]
            return set()
        status = wt["status"]
        for key in ("conflicted", "staged", "unstaged", "untracked", "ignored"):
            if status[key]:
                details[key] = status[key]
        if local_files.get("status") != "available":
            reasons.append("worktree-local-files-unavailable")
            if local_files.get("error"):
                details["local_files_error"] = local_files["error"]
            return set()
        review_records = [
            record for record in local_files.get("files", [])
            if record.get("category") not in SAFE_FILE_CATEGORIES
        ]
        review_reasons = _local_review_reasons(review_records)
        reasons.extend(sorted(review_reasons))
        _add_local_review_details(
            details, status, local_files, review_records
        )
        return review_reasons

    def _add_hidden_reasons(self, wt, reasons, details):
        if not wt.get("hidden_index_status_ok", True):
            reasons.append("hidden-index-status-unavailable")
            if wt.get("hidden_index_error"):
                details["hidden_index_error"] = wt["hidden_index_error"]
            return
        if wt.get("assume_unchanged"):
            reasons.append("assume-unchanged-files-present")
            details["assume_unchanged"] = wt["assume_unchanged"]
        if wt.get("skip_worktree"):
            reasons.append("skip-worktree-files-present")
            details["skip_worktree"] = wt["skip_worktree"]
        if wt.get("sparse_index") or wt.get("sparse_checkout") or wt.get("sparse_entries"):
            reasons.append("sparse-index-or-checkout-active")
            details["sparse_index"] = bool(wt.get("sparse_index"))
            details["sparse_checkout"] = bool(wt.get("sparse_checkout"))
            if wt.get("sparse_entries"):
                details["sparse_entries"] = wt["sparse_entries"]

    def _add_worktree_proof_reasons(
        self, published, merged, reasons, details, eligible_reasons
    ):
        published_ok = published.get("proof") is not None
        merged_ok = merged.get("proof") is not None
        if not published_ok and published.get("details"):
            details["published"] = published["details"]
        if not merged_ok and merged.get("details"):
            details["merged"] = merged["details"]
        if published_ok:
            eligible_reasons.append("verified-pushed")
            proof = published["proof"]
            exact = proof.get("remote_tip") == proof.get("local_tip")
            eligible_reasons.append("remote-exact-tip" if exact else "remote-contains-tip")
        if merged_ok:
            kind = merged["proof"]["kind"]
            eligible_reasons.append(
                "verified-merged" if kind == "ancestry" else "verified-merged-pr"
            )
        if not published_ok and not merged_ok:
            reasons.extend(published.get("reasons", []))
            reasons.extend(merged.get("reasons", []))
            reasons.append("not-published-or-merged")
            if published.get("unpushed") or "unpushed-commits" in published.get("reasons", []):
                reasons.append("unpushed-commits")

    def _worktree_fingerprint(self, wt, item, protection, in_use, branch_name):
        return {
            "kind": "worktree",
            "path": item["path"],
            "branch": branch_name,
            "head": item["head"],
            "repository": {
                "identity": self.repository_identity,
                "root": self.evidence["repository"]["root"],
                "git_common_dir": self.evidence["repository"]["git_common_dir"],
            },
            "accessible": wt.get("accessible"),
            "locked": wt.get("locked"),
            "detached": wt.get("detached"),
            "is_main": wt.get("is_main"),
            "is_current": wt.get("is_current"),
            "prunable": wt.get("prunable"),
            "in_progress": wt.get("in_progress"),
            "submodules": wt.get("submodules"),
            "status_ok": wt.get("status_ok"),
            "status": wt.get("status"),
            "local_files": wt.get("local_files"),
            "hidden_index": {
                "ok": wt.get("hidden_index_status_ok"),
                "assume_unchanged": wt.get("assume_unchanged"),
                "skip_worktree": wt.get("skip_worktree"),
                "sparse_index": wt.get("sparse_index"),
                "sparse_checkout": wt.get("sparse_checkout"),
                "sparse_entries": wt.get("sparse_entries"),
            },
            "in_use": in_use,
            "branch_session": bool(branch_name and branch_name in self.in_use_branches),
            "published": item["evidence"]["published"],
            "merged": item["evidence"]["merged"],
            "protected": protection,
        }

    def build_branch_item(self, branch):
        name = branch["name"]
        tip = branch["tip"]
        pr_info = self.pr(name)
        reasons = list(self.branch_baseline)
        details = {}
        eligibility_reasons = []
        protection = self.protection(name)
        if protection:
            reasons.append(protection)
        if not is_full_sha(tip):
            reasons.append("invalid-branch-tip")
        if name in self.in_use_branches:
            reasons.append("active-session")
        self._add_branch_activity_reasons(name, pr_info, reasons, details)
        required_worktrees = []
        self._add_branch_worktree_reasons(name, reasons, details, required_worktrees)
        published = {"proof": None, "reasons": []}
        merged = {"proof": None, "reasons": []}
        if not self.branch_baseline and is_full_sha(tip):
            published = self.published(branch)
            merged = self.merged(branch)
            self._add_branch_proof_reasons(
                published, merged, reasons, details, eligibility_reasons
            )
        reasons = sorted(set(reasons))
        eligible = not reasons and merged.get("proof") is not None
        if eligible:
            eligibility_reasons.extend(["not-protected", "no-active-session"])
            if required_worktrees:
                eligibility_reasons.append("requires-worktree-removal")
            item_reasons = sorted(set(eligibility_reasons))
        else:
            item_reasons = reasons
        item = {
            "branch": name,
            "tip": tip,
            "eligible": eligible,
            "reasons": item_reasons,
            "details": details,
            "evidence": {
                "published": published.get("proof"),
                "merged": merged.get("proof"),
                "upstream": branch.get("upstream"),
                "upstream_gone": branch.get("upstream_gone"),
                "open_pr_heads": pr_info.get("open_heads", []),
                "open_pr_bases": pr_info.get("open_bases", []),
                "active_stack_dependency": name in self.active_stacks,
            },
            "required_worktree_removals": sorted(required_worktrees),
            "fingerprint": digest(self._branch_fingerprint(
                branch, merged, protection, pr_info
            )),
        }
        return item

    def _add_branch_activity_reasons(self, name, pr_info, reasons, details):
        if pr_info.get("block_reasons"):
            reasons.extend(pr_info["block_reasons"])
            details["pr_errors"] = pr_info.get("details", {}).get("pr_errors", [])
        if pr_info.get("open_heads"):
            reasons.append("open-pr-head")
        if pr_info.get("open_bases"):
            reasons.append("open-pr-base")
        if name in self.active_stacks:
            reasons.append("active-stack-dependency")

    def _add_branch_worktree_reasons(self, name, reasons, details, required):
        for wt in self.worktrees_by_branch.get(name, []):
            wt_item = self.worktree_items.get(wt["path"])
            if wt.get("is_main") or wt.get("is_current"):
                reasons.append("checked-out-in-main-or-current-worktree")
                continue
            if wt_item is None or not wt_item["eligible"]:
                reasons.append("checked-out-in-retained-worktree")
                details.setdefault("retained_worktrees", []).append({
                    "path": wt["path"],
                    "reasons": wt_item["reasons"] if wt_item else ["unknown-worktree"],
                })
                continue
            required.append(wt["path"])

    def _add_branch_proof_reasons(
        self, published, merged, reasons, details, eligibility_reasons
    ):
        if merged.get("proof") is None:
            reasons.extend(merged.get("reasons", []))
            if merged.get("details"):
                details["merged"] = merged["details"]
            if published.get("proof") is not None:
                reasons.append("pushed-not-merged")
            elif published.get("unpushed") or "unpushed-commits" in published.get("reasons", []):
                reasons.append("unpushed-commits")
            return
        kind = merged["proof"]["kind"]
        eligibility_reasons.extend([
            "verified-merged" if kind == "ancestry" else "verified-merged-pr",
            "safe-delete-only",
        ])

    def _branch_fingerprint(self, branch, merged, protection, pr_info):
        name = branch["name"]
        return {
            "kind": "branch",
            "branch": name,
            "tip": branch["tip"],
            "repository": {
                "identity": self.repository_identity,
                "root": self.evidence["repository"]["root"],
                "git_common_dir": self.evidence["repository"]["git_common_dir"],
            },
            "merged": merged.get("proof"),
            "protected": protection,
            "branch_pr_block_reasons": pr_info.get("block_reasons"),
            "active": {
                "open_head": bool(pr_info.get("open_heads")),
                "open_base": bool(pr_info.get("open_bases")),
                "stack": name in self.active_stacks,
                "session": name in self.in_use_branches,
            },
        }


def evaluate(evidence, ancestry):
    context = _Evaluation(evidence, ancestry)
    worktree_items = [context.build_worktree_item(wt) for wt in context.local["worktrees"]]
    context.worktree_items = {item["path"]: item for item in worktree_items}
    branch_items = [
        context.build_branch_item(branch)
        for branch in sorted(context.local["branches"], key=lambda item: item["name"])
    ]
    worktrees_eligible = [item for item in worktree_items if item["eligible"]]
    worktrees_excluded = [item for item in worktree_items if not item["eligible"]]
    branches_eligible = [item for item in branch_items if item["eligible"]]
    branches_excluded = [item for item in branch_items if not item["eligible"]]
    integration = evidence["integration"]
    repository = evidence["repository"]
    plan = {
        "schema_version": SCHEMA_VERSION,
        "repository": {
            "identity": context.repository_identity,
            "root": context.local["root"],
            "git_common_dir": context.local["git_common_dir"],
            "current_worktree": context.local["current_worktree"],
            "main_worktree": context.local["main_worktree"],
            "integration_branch": integration.get("branch"),
            "integration_remote": integration.get("remote"),
            "integration_repository": integration.get("repository"),
            "integration_tip": integration.get("remote_tip"),
            "integration_local_tip": integration.get("local_tip"),
            "integration_local_matches_remote": integration.get("local_matches_remote"),
        },
        "evidence": {
            "freshness": evidence["freshness"],
            "repository": {
                "status": repository["status"],
                "reason": repository["reason"],
            },
            "integration": {
                "status": integration.get("status"),
                "reason": integration.get("reason"),
            },
            "pr": {
                "status": evidence["pr_evidence"]["status"],
                "reason": evidence["pr_evidence"].get("reason"),
            },
            "stack": {
                "status": evidence["stack_evidence"]["status"],
                "reason": evidence["stack_evidence"].get("reason"),
            },
            "global_block_reasons": context.worktree_baseline,
            "worktree_block_reasons": context.worktree_baseline,
            "branch_block_reasons": context.branch_baseline,
        },
        "worktrees": {
            "eligible": worktrees_eligible,
            "excluded": worktrees_excluded,
        },
        "branches": {
            "eligible": branches_eligible,
            "excluded": branches_excluded,
        },
        "prune": evidence.get("prune", {
            "worktree_metadata": [], "remote_tracking_refs": [],
        }),
        "confirmations_required": {
            "plan_digest": None,
            "unused_worktrees": sorted(
                item["path"] for item in worktrees_eligible
            ),
            "discard_worktrees": [
                {
                    "path": item["path"],
                    "confirmation_digest": item["discard"]["confirmation_digest"],
                }
                for item in worktrees_excluded
                if item.get("classification") == "requires_review"
                and item.get("discard", {}).get("eligible")
            ],
            "force_worktrees": [
                {
                    "path": item["path"],
                    "confirmation_digest": item["force"]["confirmation_digest"],
                }
                for item in worktrees_eligible
                if item.get("force", {}).get("eligible")
            ],
        },
    }
    plan_digest = digest(plan)
    plan["plan_digest"] = plan_digest
    plan["confirmations_required"]["plan_digest"] = plan_digest
    return plan


def plan_repository(repo_path, external, protected_branches=None):
    evidence = build_evidence(repo_path, external, protected_branches)
    cache = {}
    ancestry = _ancestry_checker(evidence["repository"]["root"], cache)
    return evaluate(evidence, ancestry)


def _format_item_reasons(item):
    reasons = ", ".join(item.get("reasons", []))
    details = item.get("details", {})
    extra = []
    for key in (
        "ignored", "untracked", "staged", "unstaged", "conflicted",
        "in_progress", "submodules", "assume_unchanged", "skip_worktree",
        "sparse_entries",
    ):
        if details.get(key):
            extra.append("%s: %s" % (key, ", ".join(str(value) for value in details[key])))
    if details.get("ignored_remediation"):
        extra.append("remediation: %s" % details["ignored_remediation"])
    return reasons + ((" [" + "; ".join(extra) + "]") if extra else "")


def _format_plan_header(plan):
    repo = plan["repository"]
    lines = [
        "Repository: %s" % (repo.get("identity") or "unverified"),
        "Integration: %s -> %s @ %s (local %s)" % (
            repo.get("integration_remote"),
            repo.get("integration_branch"),
            repo.get("integration_tip"),
            repo.get("integration_local_tip"),
        ),
        "Evidence: repository=%s integration=%s pr=%s stack=%s freshness=%s" % (
            plan["evidence"]["repository"]["status"],
            plan["evidence"]["integration"]["status"],
            plan["evidence"]["pr"]["status"],
            plan["evidence"]["stack"]["status"],
            plan["evidence"].get("freshness", {}).get("status", "unknown"),
        ),
    ]
    if plan["evidence"].get("worktree_block_reasons"):
        lines.append(
            "Worktree blockers: %s" % ", ".join(plan["evidence"]["worktree_block_reasons"])
        )
    if plan["evidence"].get("branch_block_reasons"):
        lines.append(
            "Branch blockers: %s" % ", ".join(plan["evidence"]["branch_block_reasons"])
        )
    return lines


def _proof_text(proof):
    if not proof:
        return "none"
    target = (
        proof.get("ref") or proof.get("merge_commit_sha")
        or proof.get("integration_tip")
    )
    return "%s:%s" % (proof.get("kind"), target)


def _format_local_file_records(local_files):
    summary = local_files.get("summary") or {}
    summary_text = ", ".join(
        "%s=%s" % (category, summary.get(category, 0))
        for category in SAFE_FILE_CATEGORIES + REVIEW_FILE_CATEGORIES
        if summary.get(category)
    ) or "none"
    files = local_files.get("files") or []
    details = ", ".join(
        "%s:%s" % (record["path"], record["category"])
        for record in files
    )
    if not details:
        return summary_text
    return "%s [%s]" % (summary_text, details)


def _append_review_lines(lines, item):
    local_files = item.get("local_files") or {}
    for record in local_files.get("files", []):
        if record.get("category") in SAFE_FILE_CATEGORIES:
            continue
        lines.append("        file %s: %s (%s)" % (
            record["path"], record["category"], record["reason"],
        ))
    for suggestion in item.get("preservation", []):
        lines.append("        preserve %s: %s - %s" % (
            suggestion["path"], suggestion["recommendation"],
            suggestion["suggestion"],
        ))
    discard = item.get("discard") or {}
    if discard.get("eligible"):
        lines.append("        discard confirmation: %s" % (
            discard["confirmation_digest"]
        ))
        lines.append("        discard consequence: %s" % discard["consequence"])
        force = item.get("force") or {}
        if force.get("eligible"):
            lines.append("        force confirmation: %s" % (
                force["confirmation_digest"]
            ))


def _format_safe_worktree_line(item):
    proof = item["evidence"].get("published") or item["evidence"].get("merged")
    force = item.get("force") or {}
    force_suffix = (
        " force=%s" % force["confirmation_digest"]
        if force.get("eligible") else ""
    )
    return (
        "    - %s [%s @ %s] classification=%s local_files=%s "
        "reasons=%s evidence=%s fingerprint=%s%s" % (
            item["path"], item.get("branch"), item.get("head"),
            item.get("classification"),
            _format_local_file_records(item.get("local_files") or {}),
            ", ".join(item["reasons"]), _proof_text(proof),
            item["fingerprint"][:12], force_suffix,
        )
    )


def _format_review_worktree_item(lines, item):
    lines.append(
        "    - %s [%s @ %s] classification=requires_review "
        "local_files=%s reasons=%s fingerprint=%s" % (
            item["path"], item.get("branch"), item.get("head"),
            _format_local_file_records(item.get("local_files") or {}),
            ", ".join(item["reasons"]), item["fingerprint"][:12],
        )
    )
    _append_review_lines(lines, item)


def _format_retained_worktree_line(item):
    return (
        "    - %s [%s @ %s] classification=%s local_files=%s: %s" % (
            item["path"], item.get("branch"), item.get("head"),
            item.get("classification"),
            _format_local_file_records(item.get("local_files") or {}),
            _format_item_reasons(item),
        )
    )


def _append_worktree_section(lines, items, heading, empty, formatter):
    if not items:
        lines.append("  " + empty)
        return
    lines.append("  " + heading)
    formatter(lines, items)


def _append_safe_worktrees(lines, items):
    lines.extend(_format_safe_worktree_line(item) for item in items)


def _append_review_worktrees(lines, items):
    for item in items:
        _format_review_worktree_item(lines, item)


def _append_retained_worktrees(lines, items):
    lines.extend(_format_retained_worktree_line(item) for item in items)


def _format_worktree_lines(plan):
    lines = ["", "Worktree removal plan (independent of branch deletion):"]
    eligible = plan["worktrees"]["eligible"]
    excluded = plan["worktrees"]["excluded"]
    review = [
        item for item in excluded
        if item.get("classification") == "requires_review"
    ]
    unsafe = [
        item for item in excluded
        if item.get("classification") != "requires_review"
    ]
    _append_worktree_section(
        lines, eligible,
        "Eligible / safe to remove (requires explicit unused confirmation):",
        "Eligible: none", _append_safe_worktrees,
    )
    _append_worktree_section(
        lines, review,
        "Requires review / explicit discard decision:",
        "Requires review / discard decision: none", _append_review_worktrees,
    )
    _append_worktree_section(
        lines, unsafe,
        "Excluded / retained (in use or unsafe):",
        "Excluded / retained (in use or unsafe): none",
        _append_retained_worktrees,
    )
    return lines


def _format_branch_lines(plan):
    lines = ["", "Local branch cleanup plan (independent of worktree removal):"]
    eligible = plan["branches"]["eligible"]
    if not eligible:
        lines.append("  Eligible: none")
    else:
        lines.append("  Eligible (non-forced `git branch -d` only):")
        for item in eligible:
            proof = item["evidence"].get("merged") or {}
            dep = item.get("required_worktree_removals") or []
            suffix = (" after worktree removal: " + ", ".join(dep)) if dep else ""
            lines.append(
                "    - %s @ %s reasons=%s merged=%s%s fingerprint=%s" % (
                    item["branch"], item["tip"], ", ".join(item["reasons"]),
                    proof.get("kind"), suffix, item["fingerprint"][:12],
                )
            )
    excluded = plan["branches"]["excluded"]
    if not excluded:
        lines.append("  Excluded: none")
    else:
        lines.append("  Excluded / retained:")
        for item in excluded:
            lines.append(
                "    - %s @ %s: %s" % (
                    item["branch"], item["tip"], _format_item_reasons(item),
                )
            )
    return lines


def _format_prune_lines(plan):
    lines = ["", "Prune scope (metadata / remote-tracking refs):"]
    prune = plan.get("prune", {})
    metadata = prune.get("worktree_metadata", [])
    refs = prune.get("remote_tracking_refs", [])
    if not metadata and not refs:
        lines.append("  none")
    for entry in metadata:
        lines.append("  worktree metadata: %s" % canonical_json(entry))
    for entry in refs:
        lines.append("  remote-tracking ref: %s" % canonical_json(entry))
    return lines


def format_plan(plan):
    lines = _format_plan_header(plan)
    lines.extend(_format_worktree_lines(plan))
    lines.extend(_format_branch_lines(plan))
    lines.extend(_format_prune_lines(plan))
    lines.extend([
        "",
        "Plan digest: %s" % plan["plan_digest"],
        "Confirm unused worktrees: %s" % canonical_json(
            plan["confirmations_required"]["unused_worktrees"]
        ),
        "No mutation was performed. Explicit confirmation of this exact plan is required.",
    ])
    return "\n".join(lines)


def _recompute_plan_digest(plan):
    copy = json.loads(json.dumps(plan))
    stored = copy.pop("plan_digest", None)
    confirmations = copy.get("confirmations_required")
    if isinstance(confirmations, dict):
        confirmations["plan_digest"] = None
    recomputed = digest(copy)
    if isinstance(confirmations, dict):
        confirmations["plan_digest"] = stored
    return recomputed


class GitCleanupExecutor:
    """Thin adapter for local Git cleanup mutations."""

    def __init__(self, repo):
        self.repo = repo

    def remove_worktree(self, path, force=False):
        _validate_worktree_path_operand(path)
        args = ["worktree", "remove"]
        if force:
            args.append("--force")
        args.extend(["--", path])
        return _run_git(self.repo, *args, timeout=120)

    def delete_branch(self, branch):
        _validate_branch_name(branch)
        return _run_git(self.repo, "branch", "-d", "--", branch)


def _normalize_discard_approvals(plan, confirm_discard):
    if confirm_discard is None:
        return {}
    if not isinstance(confirm_discard, dict):
        raise EvidenceError("discard confirmation must map paths to digests")
    review_by_path = {
        _real(item["path"]): item
        for item in plan.get("worktrees", {}).get("excluded", [])
        if item.get("classification") == "requires_review"
        and item.get("discard", {}).get("eligible")
    }
    normalized = {}
    for raw_path, raw_digest in confirm_discard.items():
        if not isinstance(raw_path, str) or not isinstance(raw_digest, str):
            raise EvidenceError("invalid discard confirmation")
        _validate_control_free(raw_path, "discard path")
        path = _real(raw_path)
        if path in normalized:
            raise EvidenceError("duplicate discard confirmation path")
        item = review_by_path.get(path)
        if item is None:
            raise EvidenceError(
                "discard confirmation does not match a reviewable worktree"
            )
        expected = item["discard"]["confirmation_digest"]
        if raw_digest != expected:
            raise EvidenceError(
                "discard confirmation digest does not match exact reviewed differences"
            )
        normalized[path] = {"item": item, "digest": raw_digest}
    return normalized


def _force_candidate_items(plan):
    worktrees = plan.get("worktrees", {})
    by_path = {}
    for section in ("eligible", "excluded"):
        for item in worktrees.get(section, []):
            if item.get("force", {}).get("eligible"):
                by_path[_real(item["path"])] = item
    return by_path


def _add_force_approval(normalized, by_path, raw_path, raw_digest):
    if not isinstance(raw_path, str) or not isinstance(raw_digest, str):
        raise EvidenceError("invalid force confirmation")
    _validate_control_free(raw_path, "force path")
    path = _real(raw_path)
    if path in normalized:
        raise EvidenceError("duplicate force confirmation path")
    item = by_path.get(path)
    if item is None:
        raise EvidenceError(
            "force confirmation does not match an unused worktree with reviewed files"
        )
    expected = item["force"]["confirmation_digest"]
    if raw_digest != expected:
        raise EvidenceError(
            "force confirmation digest does not match exact reviewed differences"
        )
    normalized[path] = raw_digest


def _normalize_force_approvals(plan, confirm_force):
    if confirm_force is None:
        return {}
    if not isinstance(confirm_force, dict):
        raise EvidenceError("force confirmation must map paths to digests")
    by_path = _force_candidate_items(plan)
    normalized = {}
    for raw_path, raw_digest in confirm_force.items():
        _add_force_approval(normalized, by_path, raw_path, raw_digest)
    return normalized


def _validate_force_approval_scope(eligible_worktrees, discards, forces):
    eligible_paths = {_real(item["path"]) for item in eligible_worktrees}
    for path in forces:
        if path in eligible_paths or path in discards:
            continue
        raise EvidenceError(
            "force confirmation requires approved unused worktree and discard approval when reviewed"
        )


def _validate_apply_confirmation(plan, confirm_plan, confirm_unused,
                                 confirm_discard=None, confirm_force=None):
    if not isinstance(plan, dict) or not isinstance(plan.get("plan_digest"), str):
        raise EvidenceError("invalid plan")
    stored_digest = plan["plan_digest"]
    if _recompute_plan_digest(plan) != stored_digest:
        raise EvidenceError("plan digest does not match plan content")
    if confirm_plan != stored_digest:
        raise EvidenceError("explicit confirmation of the exact plan digest is required")
    eligible_worktrees = plan.get("worktrees", {}).get("eligible", [])
    discards = _normalize_discard_approvals(plan, confirm_discard)
    forces = _normalize_force_approvals(plan, confirm_force)
    _validate_force_approval_scope(eligible_worktrees, discards, forces)
    approved_unused = sorted({_real(item) for item in (confirm_unused or [])})
    required_unused = sorted(
        {_real(item["path"]) for item in eligible_worktrees} | set(discards)
    )
    if approved_unused != required_unused:
        raise EvidenceError(
            "confirmed unused worktrees must exactly match planned eligible worktrees"
        )
    return eligible_worktrees, [
        discards[path] for path in sorted(discards)
    ], forces


def _new_freshness_tracker():
    return {
        "last_completed": None,
        "last_captured": None,
        "nonces": set(),
    }


def _freshness_rejection(external, tracker, now):
    record = _freshness_record(external)
    if record["status"] != "available":
        return "evidence-freshness-invalid"
    captured = _parse_iso_utc(record["captured_at"])
    if tracker["last_completed"] is not None and captured < tracker["last_completed"]:
        return "stale-evidence-reused"
    future_limit = now + datetime.timedelta(seconds=FRESHNESS_FUTURE_SKEW_SECONDS)
    if captured > future_limit:
        return "evidence-from-future"
    age_limit = now - datetime.timedelta(seconds=FRESHNESS_MAX_AGE_SECONDS)
    if captured < age_limit:
        return "stale-evidence"
    if record["nonce"] in tracker["nonces"]:
        return "stale-evidence-reused"
    if tracker["last_captured"] is not None and captured < tracker["last_captured"]:
        return "stale-evidence"
    tracker["nonces"].add(record["nonce"])
    tracker["last_captured"] = captured
    return None


def _load_fresh_plan(external_loader, repo_path, protected_branches, tracker):
    try:
        external = external_loader()
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return None, "evidence-unavailable", {"error": str(exc)}, None
    rejection = _freshness_rejection(external, tracker, _utcnow())
    if rejection:
        return None, rejection, None, external
    try:
        fresh = plan_repository(repo_path, external, protected_branches)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return None, "evidence-unavailable", {"error": str(exc)}, external
    return fresh, None, None, external


def _repo_matches(fresh, planned_repo):
    fresh_repo = fresh.get("repository", {})
    return all(
        fresh_repo.get(key) == planned_repo.get(key)
        for key in ("identity", "root", "git_common_dir")
    )


def _find_fresh_worktree(fresh, path):
    return next(
        (item for item in fresh["worktrees"]["eligible"] if _real(item["path"]) == path),
        None,
    )


def _find_fresh_branch(fresh, branch):
    return next(
        (item for item in fresh["branches"]["eligible"] if item["branch"] == branch),
        None,
    )


def _skipped_action(kind, target_key, target, reason, details=None):
    action = {
        "kind": kind,
        target_key: target,
        "status": "skipped",
        "reason": reason,
    }
    if details:
        action["details"] = details
    return action


def _find_fresh_discard_candidate(fresh, path):
    return next(
        (
            item for item in fresh["worktrees"]["excluded"]
            if _real(item["path"]) == path
            and item.get("classification") == "requires_review"
            and item.get("discard", {}).get("eligible")
        ),
        None,
    )


def _candidate_changed_details(fresh, path, discard):
    if discard:
        item = _find_fresh_discard_candidate(fresh, path)
    else:
        item = _find_fresh_worktree(fresh, path)
    reasons = []
    if item is not None:
        reasons = list(item.get("reasons", []))
    else:
        excluded = next(
            (entry for entry in fresh["worktrees"]["excluded"]
             if _real(entry["path"]) == path),
            None,
        )
        if excluded:
            reasons = excluded.get("reasons", [])
    return {"reasons": reasons}


def _candidate_allows_force(fresh_item, discard):
    if discard:
        return True
    local_files = fresh_item.get("local_files") or {}
    files = local_files.get("files") or []
    return (
        local_files.get("status") == "available"
        and bool(files)
        and all(
            record.get("category") in SAFE_FILE_CATEGORIES
            for record in files
        )
    )


def _fresh_candidate(fresh, path, discard):
    if discard:
        return _find_fresh_discard_candidate(fresh, path)
    return _find_fresh_worktree(fresh, path)


def _matches_approval(
    fresh_item, approved, discard, discard_digest, force_digest=None
):
    if fresh_item is None or fresh_item["fingerprint"] != approved["fingerprint"]:
        return False
    if discard:
        planned_digest = approved.get("discard", {}).get("confirmation_digest")
        fresh_digest = fresh_item.get("discard", {}).get("confirmation_digest")
        if planned_digest != discard_digest or fresh_digest != discard_digest:
            return False
    if force_digest is not None:
        planned_force = approved.get("force", {}).get("confirmation_digest")
        fresh_force = fresh_item.get("force", {}).get("confirmation_digest")
        if planned_force != force_digest or fresh_force != force_digest:
            return False
    return True


def _revalidated_force_candidate(context):
    path = context["path"]
    revalidated, error, details, _external = _load_fresh_plan(
        context["external_loader"], context["repo_path"],
        context["protected_branches"], context["tracker"],
    )
    if error:
        return None, _skipped_action(
            "worktree", "path", path, error, details,
        )
    if not _repo_matches(revalidated, context["planned_repo"]):
        return None, _skipped_action(
            "worktree", "path", path, "repository-identity-changed"
        )
    fresh_item = _fresh_candidate(
        revalidated, path, context["discard"]
    )
    if not _matches_approval(
        fresh_item, context["approved"], context["discard"],
        context["discard_digest"], context.get("force_digest"),
    ):
        return None, _skipped_action(
            "worktree", "path", path, "candidate-changed",
            _candidate_changed_details(revalidated, path, context["discard"]),
        )
    return fresh_item, None


def _remove_worktree_once(context, fresh_item):
    path = context["path"]
    approved = context["approved"]
    tracker = context["tracker"]
    executor = context["executor"]
    direct_force = context["discard"] or context.get("force_digest") is not None
    if direct_force:
        result = executor.remove_worktree(fresh_item["path"], force=True)
        tracker["last_completed"] = _utcnow()
        forced = True
    else:
        result = executor.remove_worktree(fresh_item["path"])
        tracker["last_completed"] = _utcnow()
        forced = False
        if (
            result.returncode != 0
            and DIRTY_REMOVAL_REFUSAL_RE.search((result.stderr or result.stdout))
            and _candidate_allows_force(fresh_item, context["discard"])
        ):
            refreshed, skipped = _revalidated_force_candidate(context)
            if skipped is not None:
                return skipped, False
            result = executor.remove_worktree(refreshed["path"], force=True)
            tracker["last_completed"] = _utcnow()
            forced = True
    if result.returncode == 0:
        action = {
            "kind": "worktree",
            "path": path,
            "status": "removed",
            "branch": approved.get("branch"),
            "head": approved.get("head"),
        }
        if forced:
            action["forced"] = True
        return action, True
    return {
        "kind": "worktree",
        "path": path,
        "status": "retained",
        "reason": "git-refused-worktree-remove",
        "details": {"stderr": (result.stderr or result.stdout).strip()},
    }, True


def _apply_worktree_candidate(
    approved, repo_path, external_loader, protected_branches,
    planned_repo, executor, tracker, *, discard=False, discard_digest=None,
    force_digest=None,
):
    path = _real(approved["path"])
    fresh, error, details, _external = _load_fresh_plan(
        external_loader, repo_path, protected_branches, tracker
    )
    if error:
        return _skipped_action("worktree", "path", path, error, details), False
    if not _repo_matches(fresh, planned_repo):
        return _skipped_action(
            "worktree", "path", path, "repository-identity-changed"
        ), False
    fresh_item = _fresh_candidate(fresh, path, discard)
    if not _matches_approval(
        fresh_item, approved, discard, discard_digest, force_digest
    ):
        return _skipped_action(
            "worktree", "path", path, "candidate-changed",
            _candidate_changed_details(fresh, path, discard),
        ), False
    context = {
        "approved": approved,
        "path": path,
        "executor": executor,
        "tracker": tracker,
        "repo_path": repo_path,
        "external_loader": external_loader,
        "protected_branches": protected_branches,
        "planned_repo": planned_repo,
        "discard": discard,
        "discard_digest": discard_digest,
        "force_digest": force_digest,
    }
    return _remove_worktree_once(context, fresh_item)


def _apply_branch_candidate(
    approved, repo_path, external_loader, protected_branches,
    planned_repo, executor, tracker,
):
    branch = approved["branch"]
    fresh, error, details, _external = _load_fresh_plan(
        external_loader, repo_path, protected_branches, tracker
    )
    if error:
        return _skipped_action("branch", "branch", branch, error, details), False
    if not _repo_matches(fresh, planned_repo):
        return _skipped_action(
            "branch", "branch", branch, "repository-identity-changed"
        ), False
    fresh_item = _find_fresh_branch(fresh, branch)
    if (
        fresh_item is None
        or fresh_item["fingerprint"] != approved["fingerprint"]
        or fresh_item.get("required_worktree_removals")
    ):
        reason = "candidate-changed"
        fresh_reasons = []
        if fresh_item is not None:
            fresh_reasons = list(fresh_item.get("reasons", []))
            if fresh_item.get("required_worktree_removals"):
                fresh_reasons.append("checked-out-in-retained-worktree")
        excluded = next(
            (item for item in fresh["branches"]["excluded"] if item["branch"] == branch),
            None,
        )
        if excluded:
            fresh_reasons = excluded.get("reasons", [])
        return _skipped_action(
            "branch", "branch", branch, reason,
            {"reasons": sorted(set(fresh_reasons))},
        ), False
    result = executor.delete_branch(fresh_item["branch"])
    tracker["last_completed"] = _utcnow()
    if result.returncode == 0:
        return {
            "kind": "branch",
            "branch": branch,
            "status": "deleted",
            "tip": approved.get("tip"),
        }, True
    return {
        "kind": "branch",
        "branch": branch,
        "status": "retained",
        "reason": "git-refused-safe-branch-delete",
        "details": {
            "stderr": (result.stderr or result.stdout).strip(),
            "explanation": (
                "Normal non-forced git branch -d refused deletion (for example a "
                "squash/rebase-merged tip not ancestor of HEAD/upstream). The branch "
                "was retained; never substitute force deletion."
            ),
        },
    }, True


def _apply_worktree_entries(
    entries, context, selected, forces, discard=False
):
    actions = []
    for entry in entries:
        if discard:
            approved, discard_digest = entry["item"], entry["digest"]
        else:
            approved, discard_digest = entry, None
        path = _real(approved["path"])
        if selected is not None and path not in selected:
            continue
        action, _attempted = _apply_worktree_candidate(
            approved, context["repo_path"], context["external_loader"],
            context["protected_branches"], context["planned_repo"],
            context["executor"], context["tracker"],
            discard=discard, discard_digest=discard_digest,
            force_digest=forces.get(path),
        )
        actions.append(action)
    return actions


def _apply_branch_entries(entries, context, selected):
    actions = []
    for approved in entries:
        if selected is not None and approved["branch"] not in selected:
            continue
        action, _attempted = _apply_branch_candidate(
            approved, context["repo_path"], context["external_loader"],
            context["protected_branches"], context["planned_repo"],
            context["executor"], context["tracker"],
        )
        actions.append(action)
    return actions


def apply_plan(plan, *, confirm_plan, confirm_unused, confirm_discard=None,
               confirm_force=None, repo_path, external_loader,
               protected_branches=None, executor=None, only_worktree=None,
               only_branch=None):
    eligible_worktrees, discard_candidates, forces = (
        _validate_apply_confirmation(
            plan, confirm_plan, confirm_unused, confirm_discard, confirm_force
        )
    )
    planned_repo = plan.get("repository", {})
    context = {
        "repo_path": repo_path,
        "external_loader": external_loader,
        "protected_branches": protected_branches,
        "planned_repo": planned_repo,
        "executor": executor or GitCleanupExecutor(
            planned_repo.get("root") or repo_path
        ),
        "tracker": _new_freshness_tracker(),
    }
    if only_worktree:
        selected_worktrees = {_real(path) for path in only_worktree}
    elif only_branch:
        selected_worktrees = set()
    else:
        selected_worktrees = None
    if only_branch:
        selected_branches = set(only_branch)
    elif only_worktree:
        selected_branches = set()
    else:
        selected_branches = None
    actions = _apply_worktree_entries(
        eligible_worktrees, context, selected_worktrees, forces
    )
    actions.extend(_apply_worktree_entries(
        discard_candidates, context, selected_worktrees, forces,
        discard=True,
    ))
    actions.extend(_apply_branch_entries(
        plan.get("branches", {}).get("eligible", []),
        context, selected_branches,
    ))
    return {
        "plan_digest": plan["plan_digest"],
        "actions": actions,
        "warnings": [],
    }


def format_apply_result(result):
    lines = ["Plan digest: %s" % result["plan_digest"]]
    if not result["actions"]:
        lines.append("No actions executed.")
    for action in result["actions"]:
        target = action.get("path") or action.get("branch")
        suffix = (" reason=" + action["reason"]) if action.get("reason") else ""
        lines.append("%s %s [%s]%s" % (
            action["kind"], target, action["status"], suffix,
        ))
        if action.get("details"):
            lines.append("  details: %s" % canonical_json(action["details"]))
    return "\n".join(lines)


EVIDENCE_SCHEMA = {
    "freshness": {
        "captured_at": "fresh ISO-8601 timestamp with timezone from the latest evidence query",
        "nonce": "unique non-reused token (8-256 safe characters) for this fresh collection",
    },
    "repository": {
        "identity": "verified GitHub owner/repo for the active repository",
        "verified": "true only after checking the authoritative hosting API",
        "stale": "true if the verified identity query is no longer current",
    },
    "remotes": {
        "<git-remote-name>": {
            "repository": "verified GitHub owner/repo served by this remote (fork-aware)",
            "verified": "true after checking remote URL and hosting identity",
            "stale": "false for a fresh query",
        },
    },
    "integration": {
        "branch": "authoritative integration/default branch name",
        "remote": "remote serving the authoritative repository",
        "remote_tip": "optional exact 40-char tip from the hosting API; must match ls-remote",
    },
    "protected_branches": ["exact names or glob patterns from repository policy"],
    "pr_status": {
        "status": "available | stale | unavailable",
        "verified": True,
        "stale": False,
        "repository": VERIFIED_REPO_PLACEHOLDER,
    },
    "prs": [{
        "number": 123,
        "repository": VERIFIED_REPO_PLACEHOLDER,
        "base_repository": VERIFIED_REPO_PLACEHOLDER,
        "base_ref": "base branch name",
        "head_repository": "verified head owner/repo (fork allowed)",
        "head_ref": "head branch name",
        "head_sha": "exact historical PR head commit SHA",
        "state": "open | closed | merged (GitHub closed+merged is accepted)",
        "merged": "true/false consistent with state and merged status",
        "merge_commit_sha": "exact merged result SHA when merged, else null",
        "verified": True,
        "stale": False,
    }],
    "stack_status": {
        "status": "available | stale | unavailable",
        "verified": True,
        "stale": False,
        "repository": VERIFIED_REPO_PLACEHOLDER,
    },
    "stacks": [{
        "id": "stack identifier",
        "repository": VERIFIED_REPO_PLACEHOLDER,
        "active": True,
        "verified": True,
        "stale": False,
        "branches": ["branch names that are active stack heads or bases"],
    }],
    "in_use_worktrees": ["absolute paths confirmed in use by an active session/tooling"],
    "in_use_branches": ["branch names in use by an active session/tooling"],
    "generated_artifacts": [
        "optional exact repository-relative paths of untracked or ignored known disposable generated files (no tracked files, directories or globs)"
    ],
    "prune": {
        "worktree_metadata": ["approved safe entries from worktree prune dry-run"],
        "remote_tracking_refs": ["approved safe entries from remote prune dry-run"],
    },
}


def _plan_command(args, allowed_roots):
    external = _load_json_file(args.external_evidence, allowed_roots)
    plan = plan_repository(args.repo, external, args.protected_branch)
    if args.output:
        _write_new_confined_file(
            args.output, allowed_roots,
            json.dumps(plan, indent=2, sort_keys=True) + "\n",
        )
    if args.format == "json":
        print(json.dumps(plan, indent=2, sort_keys=True))
    else:
        print(format_plan(plan))
    return 0


def _parse_path_digest_cli(values, option):
    approvals = {}
    for value in values or []:
        if "=" not in value:
            raise EvidenceError("%s requires PATH=DIGEST" % option)
        raw_path, _separator, confirmation_digest = value.rpartition("=")
        if not raw_path or not re.fullmatch(r"[0-9a-f]{64}", confirmation_digest):
            raise EvidenceError("%s requires PATH=DIGEST" % option)
        _validate_control_free(raw_path, option + " path")
        path = _real(raw_path)
        if path in approvals:
            raise EvidenceError("duplicate %s path" % option)
        approvals[path] = confirmation_digest
    return approvals


def _parse_discard_cli_approvals(values):
    return _parse_path_digest_cli(values, "--confirm-discard")


def _parse_force_cli_approvals(values):
    return _parse_path_digest_cli(values, "--confirm-force")


def _apply_command(args, allowed_roots):
    plan = _load_json_file(args.plan, allowed_roots)
    if not isinstance(plan, dict):
        raise EvidenceError("invalid plan file")
    planned_root = plan.get("repository", {}).get("root")
    if not planned_root and not args.repo:
        raise EvidenceError("plan has no repository root; pass --repo")
    selected_repo = args.repo or planned_root

    def external_loader():
        return _load_json_file(args.external_evidence, allowed_roots)

    result = apply_plan(
        plan,
        confirm_plan=args.confirm_plan,
        confirm_unused=args.confirm_unused,
        confirm_discard=_parse_discard_cli_approvals(args.confirm_discard),
        confirm_force=_parse_force_cli_approvals(args.confirm_force),
        repo_path=selected_repo,
        external_loader=external_loader,
        protected_branches=args.protected_branch,
        only_worktree=args.only_worktree or None,
        only_branch=args.only_branch or None,
    )
    if args.format == "json":
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        print(format_apply_result(result))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    plan_cmd = sub.add_parser("plan", help="Collect evidence and print the separate plans")
    plan_cmd.add_argument("--repo", default=".")
    plan_cmd.add_argument("--external-evidence", required=True)
    plan_cmd.add_argument("--protected-branch", action="append", default=[])
    plan_cmd.add_argument("--format", choices=("text", "json"), default="text")
    plan_cmd.add_argument("--output", help="write new JSON plan to this path")
    apply_cmd = sub.add_parser("apply", help="Revalidate and apply a confirmed exact plan")
    apply_cmd.add_argument("--repo", default=None)
    apply_cmd.add_argument("--plan", required=True)
    apply_cmd.add_argument("--external-evidence", required=True)
    apply_cmd.add_argument("--confirm-plan", required=True)
    apply_cmd.add_argument("--confirm-unused", action="append", default=[])
    apply_cmd.add_argument(
        "--confirm-discard", action="append", default=[],
        metavar="PATH=DIGEST",
        help="explicitly discard exact reviewed differences for one unused worktree",
    )
    apply_cmd.add_argument(
        "--confirm-force", "--force-worktree", dest="confirm_force",
        action="append", default=[], metavar="PATH=DIGEST",
        help="explicitly force-remove one approved unused worktree and its exact local files",
    )
    apply_cmd.add_argument("--protected-branch", action="append", default=[])
    apply_cmd.add_argument("--only-worktree", action="append", default=[])
    apply_cmd.add_argument("--only-branch", action="append", default=[])
    apply_cmd.add_argument("--format", choices=("text", "json"), default="text")
    schema_cmd = sub.add_parser(
        "evidence-schema", help="Print the external evidence JSON contract"
    )
    schema_cmd.add_argument("--format", choices=("json", "text"), default="json")
    args = parser.parse_args(argv)
    allowed_roots = _allowed_roots()
    try:
        if args.command == "evidence-schema":
            if args.format == "json":
                print(json.dumps(EVIDENCE_SCHEMA, indent=2, sort_keys=True))
            else:
                print(canonical_json(EVIDENCE_SCHEMA))
            return 0
        if args.command == "plan":
            return _plan_command(args, allowed_roots)
        return _apply_command(args, allowed_roots)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print("cleanup_plan: %s" % exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

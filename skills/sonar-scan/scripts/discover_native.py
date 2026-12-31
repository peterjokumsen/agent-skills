#!/usr/bin/env python3
"""Read-only discovery of a documented repository-native Sonar wrapper."""
import argparse
import json
import os
import sys
from pathlib import Path

SKIP_DIRS = {
    ".git", ".hg", ".svn", ".venv", "venv", "node_modules", "vendor",
    "coverage", "dist", "build", "target", ".cache", "__pycache__",
    ".next", ".nuxt", ".tox", ".mypy_cache", ".pytest_cache",
}
MAX_DOCS = 200
MAX_DOC_BYTES = 4 * 1024 * 1024
MAX_FILE_BYTES = 512 * 1024
DOC_SUFFIXES = (".md", ".txt", ".rst")
FALLBACK = (
    "Use a repository-documented fallback such as IDE Connected Mode or "
    "manual verification; never claim a local Sonar pass."
)


def _is_sonar_local(text):
    lower = text.lower()
    return "sonar" in lower and ("local" in lower or "preflight" in lower)


def _inside(root, path):
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _read_text(path, limit=MAX_FILE_BYTES):
    try:
        if path.is_symlink() or not path.is_file():
            return ""
        if path.stat().st_size > limit:
            return ""
        return path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""


def _is_doc_file(path):
    return path.suffix.lower() in DOC_SUFFIXES


def _root_doc_files(root):
    try:
        entries = sorted(root.iterdir())
    except OSError:
        return []
    return [path for path in entries
            if path.is_file() and _is_doc_file(path)]


def _docs_files(root):
    docs = root / "docs"
    if not docs.is_dir():
        return []
    files = []
    for current, dirs, names in os.walk(docs):
        dirs[:] = sorted(d for d in dirs
                         if d not in SKIP_DIRS and not d.startswith("."))
        for name in sorted(names):
            path = Path(current) / name
            if _is_doc_file(path):
                files.append(path)
    return files


def _read_docs(paths):
    texts = []
    total = 0
    for path in paths:
        if len(texts) >= MAX_DOCS or total >= MAX_DOC_BYTES:
            break
        text = _read_text(path)
        if not text:
            continue
        texts.append(text)
        total += len(text)
    return "\n".join(texts)


def _documentation(root):
    return _read_docs(_root_doc_files(root) + _docs_files(root))


def _walk_sorted(root, max_depth):
    for current, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs
                         if d not in SKIP_DIRS and not d.startswith("."))
        depth = len(Path(current).relative_to(root).parts)
        if depth >= max_depth:
            dirs[:] = []
        yield Path(current), sorted(files)


def _package_manifests(root):
    manifests = []
    for current, files in _walk_sorted(root, 2):
        if "package.json" in files:
            manifests.append(current / "package.json")
    return manifests


def _package_manager(package_dir):
    for name, manager in (
        ("pnpm-lock.yaml", "pnpm"),
        ("yarn.lock", "yarn"),
        ("package-lock.json", "npm"),
        ("npm-shrinkwrap.json", "npm"),
        ("bun.lock", "bun"),
        ("bun.lockb", "bun"),
    ):
        if (package_dir / name).is_file():
            return manager
    return None


def _executable_candidate(root, root_resolved, current, name, corpus_lower):
    if not _is_sonar_local(name):
        return None
    path = current / name
    if not _inside(root_resolved, path.resolve()):
        return None
    if not path.is_file() or not os.access(path, os.X_OK):
        return None
    relative = path.relative_to(root).as_posix()
    if (relative.lower() not in corpus_lower
            and name.lower() not in corpus_lower):
        return None
    return {
        "kind": "executable",
        "path": relative,
        "documented": True,
    }


def _executable_candidates(root, corpus_lower):
    root_resolved = root.resolve()
    candidates = []
    for current, files in _walk_sorted(root, 4):
        for name in files:
            candidate = _executable_candidate(
                root, root_resolved, current, name, corpus_lower
            )
            if candidate is not None:
                candidates.append(candidate)
    return candidates


def _package_hint(manager, name):
    if manager == "pnpm":
        return f"pnpm {name}"
    if manager == "npm":
        return f"npm run {name}"
    if manager == "yarn":
        return f"yarn {name}"
    if manager == "bun":
        return f"bun run {name}"
    return None


def _script_candidates(package_rel, scripts, manager):
    candidates = []
    for name, command in sorted(scripts.items()):
        if not isinstance(name, str) or not isinstance(command, str):
            continue
        if not (_is_sonar_local(name) or _is_sonar_local(command)):
            continue
        candidates.append({
            "kind": "package-script",
            "package": package_rel,
            "script": name,
            "packageManager": manager,
            "commandHint": _package_hint(manager, name),
            "documented": True,
        })
    return candidates


def _manifest_candidates(root, manifest):
    text = _read_text(manifest)
    if not text:
        return []
    try:
        document = json.loads(text)
    except ValueError:
        return []
    scripts = document.get("scripts") if isinstance(document, dict) else None
    if not isinstance(scripts, dict):
        return []
    package_dir = manifest.parent
    return _script_candidates(
        package_dir.relative_to(root).as_posix(),
        scripts,
        _package_manager(package_dir),
    )


def _package_candidates(root):
    candidates = []
    for manifest in _package_manifests(root):
        candidates.extend(_manifest_candidates(root, manifest))
    return candidates


def _safe_entry_path(entry_point):
    if not entry_point or not isinstance(entry_point, str):
        return "entry point is required"
    if entry_point.startswith("/") or "\\" in entry_point:
        return "entry point must be a clean repository-relative path"
    parts = entry_point.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return "entry point must be a clean repository-relative path"
    return None


def _explicit_candidate(root, entry_point, corpus_lower):
    path_error = _safe_entry_path(entry_point)
    if path_error:
        return None, path_error
    path = root / entry_point
    if not _inside(root.resolve(), path.resolve()):
        return None, "entry point resolves outside the repository"
    if not path.is_file():
        return None, f"entry point does not exist: {entry_point}"
    if not os.access(path, os.X_OK):
        return None, f"entry point is not executable: {entry_point}"
    if (entry_point.lower() not in corpus_lower
            and path.name.lower() not in corpus_lower):
        return None, "entry point is not documented in repository guidance"
    return {
        "kind": "executable",
        "path": entry_point,
        "documented": True,
    }, None


def _unsupported(root, reason):
    return {
        "repoRoot": str(root),
        "status": "unsupported",
        "reason": reason,
        "runner": None,
        "candidates": [],
        "fallback": FALLBACK,
        "exitCode": 2,
    }


def _unique_candidates(candidates):
    unique = []
    seen = set()
    for candidate in candidates:
        marker = json.dumps(candidate, sort_keys=True)
        if marker not in seen:
            seen.add(marker)
            unique.append(candidate)
    return unique


def discover(repo_root, entry_point=None):
    root = Path(repo_root).resolve()
    if not root.is_dir():
        return _unsupported(
            root, "repository root does not exist or is not a directory"
        )
    corpus = _documentation(root).lower()
    if entry_point is not None:
        candidate, error = _explicit_candidate(root, entry_point, corpus)
        if error:
            return _unsupported(root, error)
        candidates = [candidate]
    else:
        candidates = _executable_candidates(root, corpus)
        candidates.extend(_package_candidates(root))
    unique = _unique_candidates(candidates)
    if not unique:
        return _unsupported(
            root, "no documented repository-native wrapper for the pinned local "
            "Sonar binary found"
        )
    if len(unique) > 1:
        return {
            "repoRoot": str(root),
            "status": "ambiguous",
            "reason": "multiple documented local Sonar wrapper candidates found; "
                      "inspect repository instructions before choosing",
            "runner": None,
            "candidates": unique,
            "fallback": FALLBACK,
            "exitCode": 3,
        }
    return {
        "repoRoot": str(root),
        "status": "supported",
        "reason": "one documented repository-native wrapper candidate found",
        "runner": unique[0],
        "candidates": unique,
        "fallback": None,
        "exitCode": 0,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", default=".")
    parser.add_argument("--entry-point")
    options = parser.parse_args(argv)
    report = discover(options.repo_root, options.entry_point)
    print(json.dumps(report, indent=2))
    return report["exitCode"]


if __name__ == "__main__":
    sys.exit(main())

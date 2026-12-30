#!/usr/bin/env python3
"""Read-only discovery of a documented repository-local Sonar runner."""
import argparse
import json
import os
import re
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


def _documentation(root):
    texts = []
    total = 0

    def add(path):
        nonlocal total
        if len(texts) >= MAX_DOCS or total >= MAX_DOC_BYTES:
            return
        text = _read_text(path)
        if text:
            texts.append(text)
            total += len(text)

    try:
        root_files = sorted(root.iterdir())
    except OSError:
        root_files = []
    for path in root_files:
        if path.is_file() and path.suffix.lower() in (".md", ".txt", ".rst"):
            add(path)
    docs = root / "docs"
    if docs.is_dir():
        for current, dirs, files in os.walk(docs):
            dirs[:] = sorted(d for d in dirs
                             if d not in SKIP_DIRS and not d.startswith("."))
            for name in sorted(files):
                if Path(name).suffix.lower() in (".md", ".txt", ".rst"):
                    add(Path(current) / name)
                if len(texts) >= MAX_DOCS or total >= MAX_DOC_BYTES:
                    break
            if len(texts) >= MAX_DOCS or total >= MAX_DOC_BYTES:
                break
    return "\n".join(texts)


def _package_manifests(root):
    manifests = []
    for current, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs
                         if d not in SKIP_DIRS and not d.startswith("."))
        depth = len(Path(current).relative_to(root).parts)
        if depth >= 3:
            dirs[:] = []
        if "package.json" in files:
            manifests.append(Path(current) / "package.json")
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


def _executable_candidates(root, corpus_lower):
    candidates = []
    for current, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs
                         if d not in SKIP_DIRS and not d.startswith("."))
        depth = len(Path(current).relative_to(root).parts)
        if depth >= 4:
            dirs[:] = []
        for name in sorted(files):
            if not _is_sonar_local(name):
                continue
            path = Path(current) / name
            resolved = path.resolve()
            if not _inside(root.resolve(), resolved):
                continue
            if path.is_symlink() and not _inside(root.resolve(), resolved):
                continue
            if not path.is_file() or not os.access(path, os.X_OK):
                continue
            relative = path.relative_to(root).as_posix()
            if (relative.lower() not in corpus_lower
                    and name.lower() not in corpus_lower):
                continue
            candidates.append({
                "kind": "executable",
                "path": relative,
                "documented": True,
            })
    return candidates


def _package_candidates(root):
    candidates = []
    for manifest in _package_manifests(root):
        text = _read_text(manifest)
        if not text:
            continue
        try:
            document = json.loads(text)
        except ValueError:
            continue
        scripts = document.get("scripts") if isinstance(document, dict) else None
        if not isinstance(scripts, dict):
            continue
        package_dir = manifest.parent
        package_rel = package_dir.relative_to(root).as_posix()
        manager = _package_manager(package_dir)
        for name, command in sorted(scripts.items()):
            if not isinstance(name, str) or not isinstance(command, str):
                continue
            if not (_is_sonar_local(name) or _is_sonar_local(command)):
                continue
            hint = None
            if manager == "pnpm":
                hint = f"pnpm {name}"
            elif manager == "npm":
                hint = f"npm run {name}"
            elif manager == "yarn":
                hint = f"yarn {name}"
            elif manager == "bun":
                hint = f"bun run {name}"
            candidates.append({
                "kind": "package-script",
                "package": package_rel,
                "script": name,
                "packageManager": manager,
                "commandHint": hint,
                "documented": True,
            })
    return candidates


def _explicit_candidate(root, entry_point, corpus_lower):
    if not entry_point or not isinstance(entry_point, str):
        return None, "entry point is required"
    if (entry_point.startswith("/") or "\\" in entry_point
            or entry_point in (".", "..")
            or any(part in ("", ".", "..")
                   for part in entry_point.split("/"))):
        return None, "entry point must be a clean repository-relative path"
    path = root / entry_point
    resolved = path.resolve()
    if not _inside(root.resolve(), resolved):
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


def discover(repo_root, entry_point=None):
    root = Path(repo_root).resolve()
    if not root.is_dir():
        return {
            "repoRoot": str(root),
            "status": "unsupported",
            "reason": "repository root does not exist or is not a directory",
            "runner": None,
            "candidates": [],
            "fallback": FALLBACK,
            "exitCode": 2,
        }
    corpus = _documentation(root).lower()
    candidates = []
    if entry_point is not None:
        candidate, error = _explicit_candidate(root, entry_point, corpus)
        if error:
            return {
                "repoRoot": str(root),
                "status": "unsupported",
                "reason": error,
                "runner": None,
                "candidates": [],
                "fallback": FALLBACK,
                "exitCode": 2,
            }
        candidates.append(candidate)
    else:
        candidates.extend(_executable_candidates(root, corpus))
        candidates.extend(_package_candidates(root))

    unique = []
    seen = set()
    for candidate in candidates:
        marker = json.dumps(candidate, sort_keys=True)
        if marker not in seen:
            seen.add(marker)
            unique.append(candidate)
    if not unique:
        return {
            "repoRoot": str(root),
            "status": "unsupported",
            "reason": "no documented repository-local Sonar preflight runner found",
            "runner": None,
            "candidates": [],
            "fallback": FALLBACK,
            "exitCode": 2,
        }
    if len(unique) > 1:
        return {
            "repoRoot": str(root),
            "status": "ambiguous",
            "reason": "multiple documented local Sonar candidates found; inspect repository instructions before choosing",
            "runner": None,
            "candidates": unique,
            "fallback": FALLBACK,
            "exitCode": 3,
        }
    return {
        "repoRoot": str(root),
        "status": "supported",
        "reason": "one documented repository-local runner candidate found",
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

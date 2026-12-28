"""Publish independently versioned skills and command bundles from the exact CI-validated tree."""
from dataclasses import dataclass
import os
import re
import subprocess
from typing import Optional

COMMAND_BUNDLE = "opencode-commands"
COMMAND_PATH = "commands/opencode"
LEGACY_TAG = "v1.1.1"
LEGACY_SHA = "4e5d24a7a2c887b71528b13bab2474dfac0ca92e"
SHA = re.compile(r"[0-9a-f]{40}")
SKILL = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
VERSION = re.compile(r"v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")


@dataclass(frozen=True)
class Release:
    skill: str
    tag: str
    sha: str
    previous: Optional[str]


def command(*args):
    return subprocess.run(args, check=True, stdout=subprocess.PIPE, text=True).stdout.strip()


def git(*args):
    return command("git", *args)


def commit(ref):
    return git("rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}")


def skills_at(sha):
    return set(git("ls-tree", "-d", "--name-only", f"{sha}:skills").splitlines())


def release_path(name):
    return COMMAND_PATH if name == COMMAND_BUNDLE else f"skills/{name}"


def release_tree(sha, name):
    return git("rev-parse", "--verify", "--end-of-options", f"{sha}:{release_path(name)}")


def release_units(sha):
    skills = skills_at(sha)
    if COMMAND_BUNDLE in skills:
        raise ValueError(f"Reserved command bundle name: {COMMAND_BUNDLE}")
    for skill in skills:
        if not SKILL.fullmatch(skill) or len(skill) > 64:
            raise ValueError(f"Invalid skill directory: {skill!r}")
        git("cat-file", "-e", f"{sha}:skills/{skill}/SKILL.md")
    if git("ls-tree", "-d", "--name-only", sha, "--", COMMAND_PATH) == COMMAND_PATH:
        skills.add(COMMAND_BUNDLE)
    return sorted(skills)


def skill_tags(skill):
    prefix = f"{skill}/"
    tags = []
    for tag in git("tag", "--list", f"{prefix}v*").splitlines():
        match = VERSION.fullmatch(tag[len(prefix):])
        if not match:
            raise ValueError(f"Invalid release tag for {skill}: {tag!r}")
        tags.append((tuple(map(int, match.groups())), tag))
    return sorted(tags)


def plan_releases(candidate, publications, *, legacy_sha=LEGACY_SHA):
    """Plan against independently published tags; legacy fallback applies only to skills."""
    if not SHA.fullmatch(candidate) or commit("HEAD") != candidate:
        raise ValueError("Checkout must match the full validated CI SHA")
    if commit(f"refs/tags/{LEGACY_TAG}") != legacy_sha:
        raise ValueError("Legacy release tag no longer points to its recorded commit")
    git("merge-base", "--is-ancestor", legacy_sha, candidate)
    legacy_skills = skills_at(legacy_sha)

    releases = []
    for skill in release_units(candidate):
        tags = skill_tags(skill)
        if tags:
            version, previous = tags[-1]
            base = commit(f"refs/tags/{previous}")
            git("merge-base", "--is-ancestor", base, candidate)
            if publications.get(previous) != "published":
                # A retry may recover a tag at this exact validated SHA,
                # but never implicitly publish an older or draft release.
                if base == candidate and previous not in publications:
                    releases.append(Release(skill, previous, candidate, None))
                    continue
                raise ValueError(f"Unpublished or draft tag {previous}; investigate before releasing")
        elif skill != COMMAND_BUNDLE and skill in legacy_skills:
            version, previous, base = (1, 1, 1), LEGACY_TAG, legacy_sha
        else:
            version, previous, base = None, None, None

        if base is not None and release_tree(base, skill) == release_tree(candidate, skill):
            continue
        if version is None:
            tag = f"{skill}/v1.0.0"
        else:
            major, minor, patch = version
            tag = f"{skill}/v{major}.{minor}.{patch + 1}"
        if tag in publications:
            raise ValueError(f"Release already exists without matching local tag: {tag}")
        releases.append(Release(skill, tag, candidate, previous))
    return releases


def published_releases(repo):
    result = command(
        "gh", "api", "--paginate", f"repos/{repo}/releases?per_page=100",
        "--jq", ".[] | [.tag_name, (.draft | tostring)] | @tsv",
    )
    publications = {}
    for line in result.splitlines():
        tag, draft = line.split("\t")
        if draft not in ("true", "false") or tag in publications:
            raise ValueError("Unexpected release metadata")
        publications[tag] = "draft" if draft == "true" else "published"
    return publications


def publish(repo, release):
    """Create a GitHub Release and its tag in one API request, never moving tags."""
    version = release.tag.split("/", 1)[1]
    notes = f"Version of `{release_path(release.skill)}` at commit `{release.sha}`."
    if release.previous:
        notes += f"\n\nPrevious version: `{release.previous}`."
    # GitHub ignores target_commitish if a tag already exists. Check the
    # remote ref before publishing as well as verifying the result afterwards.
    remote = command(
        "gh", "api", f"repos/{repo}/git/matching-refs/tags/{release.tag}",
        "--jq", f'.[] | select(.ref == "refs/tags/{release.tag}") | .object.sha',
    )
    if remote and remote != release.sha:
        raise ValueError(f"Existing tag {release.tag} has a conflicting target")
    url = command(
        "gh", "api", "--method", "POST", f"repos/{repo}/releases",
        "-f", f"tag_name={release.tag}", "-f", f"target_commitish={release.sha}",
        "-f", f"name={release.skill} {version}", "-f", f"body={notes}",
        "-f", "make_latest=false", "--jq", ".html_url",
    )
    actual = command(
        "gh", "api", f"repos/{repo}/git/ref/tags/{release.tag}",
        "--jq", ".object.sha",
    )
    if actual != release.sha:
        raise ValueError(f"Release tag {release.tag} does not point to the validated SHA")
    print(f"Published {release.tag}: {url}", flush=True)


def run(repo, candidate):
    publications = published_releases(repo)
    releases = plan_releases(candidate, publications)
    if not releases:
        print("No affected skills or command bundles to release.")
    for release in releases:
        # Recheck after planning, including between release units. A newer CI run
        # will compare against the last published versions and catch up.
        head = command("gh", "api", f"repos/{repo}/git/ref/heads/main", "--jq", ".object.sha")
        if not SHA.fullmatch(head):
            raise ValueError("Invalid main head from GitHub")
        if head != candidate:
            print("Main advanced; a newer successful CI run must authorize further releases.")
            return
        publish(repo, release)


if __name__ == "__main__":
    run(os.environ["GITHUB_REPOSITORY"], os.environ["VALIDATED_SHA"])

#!/bin/sh
# Install the repository's OpenCode command templates into a commands directory.
set -eu

script_dir=$(
    CDPATH=
    cd -P -- "$(dirname -- "$0")" && pwd
)
source_dir="$script_dir/../commands/opencode"

usage() {
    cat <<'EOF'
Usage: install-commands.sh [--force] [--destination DIR]

Copy OpenCode command templates and their supporting helper scripts from
commands/opencode/ into the OpenCode commands directory.

Options:
  -d, --destination DIR  Install into DIR instead of
                         ${XDG_CONFIG_HOME:-$HOME/.config}/opencode/commands
  -f, --force            Overwrite existing commands that differ
  -h, --help             Show this help

Identical existing files are left in place and reported as up to date.
Without --force, differing same-name files are skipped and the script exits
nonzero. Unrelated files in the destination are left untouched.
EOF
}

fail() {
    printf 'install-commands: %s\n' "$1" >&2
    exit 1
}

destination=
force=0

while [ "$#" -gt 0 ]; do
    case "$1" in
        -d|--destination)
            [ "$#" -ge 2 ] || fail "option $1 requires a directory argument"
            [ -n "$2" ] || fail "option $1 requires a non-empty directory argument"
            destination=$2
            shift 2
            ;;
        --destination=*)
            destination=${1#*=}
            [ -n "$destination" ] || fail "option --destination requires a non-empty directory argument"
            shift
            ;;
        -f|--force)
            force=1
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        --)
            shift
            if [ "$#" -gt 0 ]; then
                fail "unexpected argument: $1"
            fi
            ;;
        -*)
            fail "unknown option: $1"
            ;;
        *)
            fail "unexpected argument: $1"
            ;;
    esac
done

if [ -z "$destination" ]; then
    if [ -n "${XDG_CONFIG_HOME:-}" ]; then
        config_home=$XDG_CONFIG_HOME
    elif [ -n "${HOME:-}" ]; then
        config_home=$HOME/.config
    else
        fail "cannot determine global config directory; set XDG_CONFIG_HOME, HOME, or pass --destination"
    fi
    destination="$config_home/opencode/commands"
fi

[ -d "$source_dir" ] || fail "source command directory not found: $source_dir"
found_source=0
for candidate in "$source_dir"/*.md "$source_dir"/*.py; do
    if [ -f "$candidate" ]; then
        found_source=1
        break
    fi
done
[ "$found_source" -eq 1 ] || fail "no command files found in: $source_dir"

if ! mkdir -p -- "$destination"; then
    fail "cannot create destination directory: $destination"
fi
[ -d "$destination" ] || fail "destination is not a directory: $destination"

installed=0
up_to_date=0
overwritten=0
conflicts=0
blocked=0

for source in "$source_dir"/*.md "$source_dir"/*.py; do
    [ -f "$source" ] || continue
    name=${source##*/}
    target="$destination/$name"

    if [ -e "$target" ] || [ -L "$target" ]; then
        if [ -f "$target" ] && [ ! -L "$target" ] && cmp -s -- "$source" "$target"; then
            printf 'Up to date: %s\n' "$name"
            up_to_date=$((up_to_date + 1))
        elif [ -d "$target" ] && [ ! -L "$target" ]; then
            printf 'Skipped directory: %s\n' "$name" >&2
            blocked=$((blocked + 1))
        elif [ "$force" -eq 1 ]; then
            tmp="$target.install-commands.$$"
            if [ -e "$tmp" ] || [ -L "$tmp" ]; then
                fail "temporary path already exists: $tmp"
            fi
            if ! cp -- "$source" "$tmp"; then
                rm -f -- "$tmp"
                fail "failed to overwrite: $target"
            fi
            if ! mv -f -- "$tmp" "$target"; then
                rm -f -- "$tmp"
                fail "failed to overwrite: $target"
            fi
            printf 'Overwrote: %s\n' "$name"
            overwritten=$((overwritten + 1))
        else
            printf 'Skipped existing: %s\n' "$name" >&2
            conflicts=$((conflicts + 1))
        fi
    else
        if ! cp -- "$source" "$target"; then
            fail "failed to install: $target"
        fi
        printf 'Installed: %s\n' "$name"
        installed=$((installed + 1))
    fi
done

printf 'Installed %d, up to date %d, overwritten %d, skipped %d.\n' \
    "$installed" "$up_to_date" "$overwritten" "$((conflicts + blocked))"

if [ "$conflicts" -gt 0 ]; then
    printf 'Skipped %d differing existing file(s); rerun with --force to overwrite.\n' "$conflicts" >&2
fi
if [ "$blocked" -gt 0 ]; then
    printf 'Skipped %d directory conflict(s); remove or rename them before installing.\n' "$blocked" >&2
fi
if [ "$conflicts" -gt 0 ] || [ "$blocked" -gt 0 ]; then
    exit 1
fi

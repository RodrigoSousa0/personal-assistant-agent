#!/usr/bin/env sh
# John AI installer for Linux and macOS (the development machines; Windows is install.ps1).
#
# Run it from the folder you cloned:  scripts/install.sh [--no-onboard] [--branch NAME] [--dry-run]
#
# It finds Python 3.12 and hands over to src/pa/ops/install.py, which does the rest: a private
# environment under ~/.local/share/john-ai, the libraries from requirements/john.lock.txt checked
# against their hashes, a `john` link in ~/.local/bin, and then `john onboard`. No administrator
# rights, nothing downloaded and run, nothing written outside your own profile.
set -eu

usage() {
    cat <<'EOF'
Usage: scripts/install.sh [--no-onboard] [--branch NAME] [--dry-run]

  --no-onboard   install only; do not start the setup afterwards
  --branch NAME  the branch `john update` follows (default: main)
  --dry-run      print what would run, change nothing
EOF
}

no_onboard=0
dry_run=0
branch=main
while [ $# -gt 0 ]; do
    case "$1" in
        --no-onboard) no_onboard=1 ;;
        --dry-run) dry_run=1 ;;
        --branch)
            if [ $# -lt 2 ]; then
                echo "John AI installer: --branch needs a branch name."
                exit 2
            fi
            branch=$2
            shift
            ;;
        --branch=*) branch=${1#--branch=} ;;
        -h | --help)
            usage
            exit 0
            ;;
        *)
            echo "John AI installer: I do not know \"$1\". scripts/install.sh --help lists the options."
            exit 2
            ;;
    esac
    shift
done

here=$(cd "$(dirname "$0")" && pwd)
repo=$(cd "$here/.." && pwd)

python=""
if command -v python3.12 >/dev/null 2>&1; then
    python=$(command -v python3.12)
    if ! "$python" -I -c 'import sys; sys.exit(0 if sys.version_info[:2] == (3, 12) else 1)' >/dev/null 2>&1; then
        python=""
    fi
fi
if [ -z "$python" ]; then
    case "$(uname -s)" in
        Darwin) how="brew install python@3.12" ;;
        *) how="your package manager's python3.12 package (for example: sudo apt install python3.12 python3.12-venv)" ;;
    esac
    echo "John AI needs Python 3.12 and python3.12 was not found. Install it with $how, then run scripts/install.sh again."
    exit 1
fi

set -- install --repo "$repo" --branch "$branch"
if [ "$no_onboard" = 1 ]; then
    set -- "$@" --no-onboard
fi
if [ "$dry_run" = 1 ]; then
    set -- "$@" --dry-run
fi
# -I keeps this folder's own modules (logging, secrets, ...) off the import path of the helper.
exec "$python" -I "$repo/src/pa/ops/install.py" "$@"

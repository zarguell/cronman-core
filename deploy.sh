#!/usr/bin/env bash
# deploy.sh — render cron.d/ templates and install them to /etc/cron.d.
#
# Templates use {{USER}}, {{HOME}}, and {{CRONMAN_ROOT}} placeholders. This
# script renders them for the checkout owner (SUDO_USER-aware, so `sudo
# ./deploy.sh` still runs jobs as the owning user), pre-creates each job's
# logs/<job>/ directory (cron's redirect fails before the job can mkdir), and
# installs the rendered files.
#
# Usage:
#   ./deploy.sh                 install rendered cron.d/* into /etc/cron.d
#   ./deploy.sh --dest DIR      render into DIR instead (no sudo needed)
#   CRON_USER=... CRON_HOME=... ./deploy.sh
set -euo pipefail

ROOT="${CRONMAN_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}"
DEST="/etc/cron.d"
CRON_USER="${CRON_USER:-${SUDO_USER:-$(id -un)}}"
CRON_HOME="${CRON_HOME:-$(eval echo "~${CRON_USER}")}"

while [[ $# -gt 0 ]]; do
    case "$1" in
        --dest) DEST="$2"; shift ;;
        -h|--help) sed -n '2,13p' "$0"; exit 0 ;;
        *) echo "unknown argument: $1" >&2; exit 2 ;;
    esac
    shift
done

if [[ ! -d "$ROOT/cron.d" ]]; then
    echo "error: $ROOT/cron.d not found" >&2
    exit 1
fi
id -u "$CRON_USER" >/dev/null 2>&1 || {
    echo "error: unknown cron user '$CRON_USER'" >&2
    exit 1
}

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
count=0

for template in "$ROOT"/cron.d/*; do
    [[ -f "$template" ]] || continue
    name="$(basename "$template")"
    [[ "$name" == .* ]] && continue
    sed -e "s|{{HOME}}|$CRON_HOME|g" \
        -e "s|{{USER}}|$CRON_USER|g" \
        -e "s|{{CRONMAN_ROOT}}|$ROOT|g" \
        "$template" > "$tmp/$name"
    if grep -qE '\{\{[A-Z_]+\}\}' "$tmp/$name"; then
        echo "error: unexpanded placeholder in cron template $name" >&2
        exit 1
    fi
    while IFS= read -r job; do
        [[ -n "$job" ]] && mkdir -p "$ROOT/logs/$job"
    done < <(grep -oE 'cronman run [a-zA-Z0-9_-]+' "$tmp/$name" \
             | awk '{print $3}' | sort -u || true)
    count=$((count + 1))
done

if [[ "$count" -eq 0 ]]; then
    echo "error: no cron templates found in $ROOT/cron.d" >&2
    exit 1
fi

if [[ ! -d "$DEST" ]]; then
    mkdir -p "$DEST"
fi

for rendered in "$tmp"/*; do
    target="$DEST/$(basename "$rendered")"
    if [[ -w "$DEST" ]]; then
        install -m 644 "$rendered" "$target"
    else
        sudo install -m 644 "$rendered" "$target"
    fi
    echo "installed $target"
done

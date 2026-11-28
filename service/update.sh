#!/usr/bin/env bash
# Refresh an existing Niko install: re-render the service definition and the
# `niko` command from this repository, reload the service manager, and restart
# Niko if it was running.
#
#   service/update.sh                refresh and restart when it was running
#   service/update.sh --no-restart   refresh without restarting
#   service/update.sh --dry-run      show the rendered files, change nothing
#
# Use this after `git pull` (and after `pip install -r requirements.txt` when
# the dependencies changed). For first-time setup run service/setup.sh.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=service/lib.sh
. "$SCRIPT_DIR/lib.sh"

usage() {
    cat <<'EOF'
Usage: service/update.sh [options]

Rewrites the installed service definition and `niko` command from this
repository, then restarts Niko if it was running.

  --no-restart  update the files without restarting the service
  --dry-run     show the rendered files without installing anything
  --user        use a systemd --user unit even when root/sudo is available
  -h, --help    show this help
EOF
}

restart_service=1

while [ $# -gt 0 ]; do
    case "$1" in
        -h|--help) usage; exit 0 ;;
        --no-restart) restart_service=0 ;;
        --dry-run) NIKO_DRY_RUN=1 ;;
        --user) NIKO_FORCE_USER_UNIT=1 ;;
        *) die "unknown option: $1 (try --help)" ;;
    esac
    shift
done

say "Niko service update"
niko_gather

# Keep the command where the previous install put it instead of moving it.
installed="$(command -v niko 2>/dev/null || true)"
if [ -n "$installed" ] && [ "$installed" != "$CLI_TEMPLATE" ]; then
    NIKO_BIN_DIR="$(cd "$(dirname "$installed")" && pwd)"
fi

if [ "${NIKO_DRY_RUN:-0}" != "1" ] && [ ! -x "$NIKO_BIN_DIR/niko" ]; then
    die "no installed niko command found; run service/setup.sh first"
fi

niko_report

was_running=0
if niko_service_running; then
    was_running=1
fi

niko_install_unit
niko_install_cli
niko_reload

if [ "${NIKO_DRY_RUN:-0}" = "1" ]; then
    say "dry-run: no changes were made"
    exit 0
fi

if [ "$was_running" -eq 1 ] && [ "$restart_service" -eq 1 ]; then
    if "$NIKO_BIN_DIR/niko" service restart; then
        note "Restarted Niko with the new definition."
    else
        warn "restart failed; check 'niko service logs'"
    fi
else
    note "Niko was not running, so it was not restarted."
fi

say "Done"
note "Control the service with: niko service start|stop|restart|status|logs"

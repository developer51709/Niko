#!/usr/bin/env bash
# Register Niko with the service manager on this machine and put the `niko`
# command on PATH.
#
#   service/setup.sh               install, enable at boot, and start
#   service/setup.sh --no-start    install and enable, but do not start
#   service/setup.sh --dry-run     print what would be written, change nothing
#   service/setup.sh --uninstall   stop and remove the unit and the command
#
# It works with:
#   * systemd, as a system unit when it can use root/sudo, otherwise as a
#     --user unit under ~/.config/systemd/user (force it with --user)
#   * runit, through termux-services on Termux (pkg install termux-services)
#   * no manager at all, where `niko start` runs the supervisor as a background
#     process with a pidfile and a log
#
# Safe to re-run. After pulling changes, use service/update.sh instead so a
# running service is restarted with the new definition.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=service/lib.sh
. "$SCRIPT_DIR/lib.sh"

usage() {
    cat <<'EOF'
Usage: service/setup.sh [options]

Installs Niko's service definition and the `niko` command.

  --no-start    install and enable at boot, but do not start it now
  --dry-run     show the rendered files without installing anything
  --uninstall   stop Niko and remove the unit, runit service and niko command
  --user        use a systemd --user unit even when root/sudo is available
  -h, --help    show this help

Environment:
  NIKO_SERVICE_USER   account a systemd system unit should run as
  NIKO_SERVICE_GROUP  group for that unit (defaults to the user's group)
EOF
}

# Remove everything setup.sh installed, leaving the repository and its data.
niko_uninstall() {
    say "Removing the Niko service"

    if [ -x "$NIKO_BIN_DIR/niko" ]; then
        "$NIKO_BIN_DIR/niko" service stop >/dev/null 2>&1 || true
        "$NIKO_BIN_DIR/niko" service disable >/dev/null 2>&1 || true
    fi

    case "$NIKO_MODE" in
        systemd)
            niko_systemd stop "$NIKO_UNIT_NAME" 2>/dev/null || true
            niko_systemd disable "$NIKO_UNIT_NAME" 2>/dev/null || true
            niko_remove "$NIKO_UNIT_PATH" || warn "could not remove $NIKO_UNIT_PATH"
            niko_systemd daemon-reload 2>/dev/null || true
            ;;
        runit)
            niko_runit_sv down niko 2>/dev/null || true
            niko_remove "$NIKO_SV_DIR/niko" || warn "could not remove $NIKO_SV_DIR/niko"
            ;;
        process)
            if [ -f "$NIKO_STATE_DIR/niko.pid" ]; then
                kill "$(cat "$NIKO_STATE_DIR/niko.pid")" 2>/dev/null || true
                rm -f "$NIKO_STATE_DIR/niko.pid"
            fi
            ;;
    esac

    niko_remove "$NIKO_BIN_DIR/niko" || warn "could not remove $NIKO_BIN_DIR/niko"

    note "Removed the unit and the niko command; the repository and its data are untouched."
    if [ "$NIKO_MODE" = "runit" ] && [ -d "$NIKO_SVLOG_DIR/niko" ]; then
        note "Old logs are still in $NIKO_SVLOG_DIR/niko"
    elif [ -d "$NIKO_STATE_DIR" ]; then
        note "Old logs are still in $NIKO_STATE_DIR"
    fi
}

start_service=1
uninstall=0

while [ $# -gt 0 ]; do
    case "$1" in
        -h|--help) usage; exit 0 ;;
        --no-start) start_service=0 ;;
        --dry-run) NIKO_DRY_RUN=1 ;;
        --uninstall) uninstall=1 ;;
        --user) NIKO_FORCE_USER_UNIT=1 ;;
        *) die "unknown option: $1 (try --help)" ;;
    esac
    shift
done

say "Niko service setup"
niko_gather
niko_report

if [ "$uninstall" -eq 1 ]; then
    niko_uninstall
    exit 0
fi

if [ "${NIKO_DRY_RUN:-0}" != "1" ] && [ ! -f "$NIKO_WORKDIR/src/.env" ]; then
    warn "$NIKO_WORKDIR/src/.env not found; copy env.example there before starting Niko"
fi

niko_install_unit
niko_install_cli
niko_reload

if [ "${NIKO_DRY_RUN:-0}" = "1" ]; then
    say "dry-run: no changes were made"
    exit 0
fi

if ! "$NIKO_BIN_DIR/niko" service enable; then
    warn "could not enable Niko at boot; you can still use 'niko service start'"
fi

if [ "$start_service" -eq 1 ]; then
    if ! "$NIKO_BIN_DIR/niko" service start; then
        warn "Niko did not start; check 'niko service logs' and the .env file"
    elif [ "$NIKO_MODE" = "systemd" ] || [ "$NIKO_MODE" = "runit" ]; then
        # The manager reports success as soon as it forks, so a supervisor that
        # exits immediately (port taken, wrong account, missing module) would
        # otherwise look like a finished install.
        sleep 2
        if ! "$NIKO_BIN_DIR/niko" service status >/dev/null 2>&1; then
            warn "Niko stopped right after starting; check 'niko service logs'"
        fi
    fi
fi

say "Done"
note "Run the bot in the foreground with: niko start"
note "Control the service with: niko service start|stop|restart|status|logs"
note "Set up a Cloudflare tunnel with: niko tunnel setup"
note "Re-run service/update.sh after pulling changes to refresh the unit and command."

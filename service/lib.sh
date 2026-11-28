#!/usr/bin/env bash
# Shared helpers for service/setup.sh and service/update.sh.
#
# This file is sourced, never executed on its own. It answers three questions
# for the caller:
#
#   * where the repository is and which Python should run the supervisor
#   * which service manager this machine has -- systemd (system or user unit),
#     runit through termux-services on Termux, or no manager at all, in which
#     case `niko` runs the supervisor as a background process with a pidfile
#   * where the unit/run files and the `niko` command belong
#
# Both entry points render service/niko.service and service/cli/bin/niko with
# these values, so the repository copies stay the only place the definitions
# live.

SERVICE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SERVICE_DIR/.." && pwd)"
UNIT_FILENAME="niko.service"
CLI_TEMPLATE="$SERVICE_DIR/cli/bin/niko"

if [ -t 2 ] && [ -z "${NO_COLOR:-}" ]; then
    C_BOLD=$'\033[1m'
    C_DIM=$'\033[2m'
    C_WARN=$'\033[33m'
    C_ERR=$'\033[31m'
    C_OFF=$'\033[0m'
else
    C_BOLD=""
    C_DIM=""
    C_WARN=""
    C_ERR=""
    C_OFF=""
fi

say() { printf '%s==>%s %s\n' "$C_BOLD" "$C_OFF" "$*"; }
note() { printf '    %s\n' "$*"; }
warn() { printf '%swarn:%s %s\n' "$C_WARN" "$C_OFF" "$*" >&2; }
die() { printf '%serror:%s %s\n' "$C_ERR" "$C_OFF" "$*" >&2; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }

niko_is_termux() {
    if [ -n "${TERMUX_VERSION:-}" ]; then
        return 0
    fi
    case "${PREFIX:-}" in
        *com.termux*) return 0 ;;
    esac
    return 1
}

# Run a command as root, using sudo when it is available.
niko_sudo() {
    if [ "$(id -u)" -eq 0 ]; then
        "$@"
    elif have sudo; then
        sudo "$@"
    else
        return 1
    fi
}

niko_detect_mode() {
    if [ -d /run/systemd/system ] && have systemctl; then
        printf 'systemd\n'
    elif [ -n "${PREFIX:-}" ] && [ -x "$PREFIX/bin/sv" ] && [ -d "$PREFIX/var/service" ]; then
        printf 'runit\n'
    elif have sv && [ -d "${SVDIR:-/var/service}" ]; then
        printf 'runit\n'
    else
        printf 'process\n'
    fi
}

# The account the unit should run as. sudo drops to the invoking user rather
# than leaving the bot on root.
niko_detect_owner() {
    if [ -n "${NIKO_SERVICE_USER:-}" ]; then
        printf '%s\n' "$NIKO_SERVICE_USER"
    elif [ -n "${SUDO_USER:-}" ] && [ "$(id -u)" -eq 0 ] && id -u "$SUDO_USER" >/dev/null 2>&1; then
        printf '%s\n' "$SUDO_USER"
    else
        id -un
    fi
}

niko_detect_python() {
    local candidate
    for candidate in \
        "$REPO_ROOT/.venv/bin/python" \
        "$REPO_ROOT/.venv/bin/python3" \
        "$REPO_ROOT/venv/bin/python" \
        "$REPO_ROOT/venv/bin/python3"; do
        if [ -x "$candidate" ]; then
            printf '%s\n' "$candidate"
            return 0
        fi
    done
    if have python3; then
        command -v python3
        return 0
    fi
    if have python; then
        command -v python
        return 0
    fi
    return 1
}

niko_runit_sv() {
    local sv_bin="${NIKO_SV_BIN:-}"
    [ -n "$sv_bin" ] || sv_bin="sv"
    if [ -w "$NIKO_SV_DIR" ]; then
        SVDIR="$NIKO_SV_DIR" "$sv_bin" "$@"
    else
        niko_sudo env SVDIR="$NIKO_SV_DIR" "$sv_bin" "$@"
    fi
}

# Fill in every value the entry points need. Sets NIKO_MODE, NIKO_SCOPE,
# NIKO_WORKDIR, NIKO_PYTHON, NIKO_OWNER/NIKO_GROUP, NIKO_UNIT_PATH,
# NIKO_WANTED_BY, NIKO_SV_DIR, NIKO_SVLOG_DIR, NIKO_SV_BIN, NIKO_BIN_DIR and
# NIKO_STATE_DIR.
niko_gather() {
    NIKO_WORKDIR="$REPO_ROOT"
    NIKO_UNIT_NAME="$UNIT_FILENAME"
    NIKO_UNIT_PATH=""
    NIKO_WANTED_BY="multi-user.target"
    NIKO_SCOPE=""
    NIKO_OWNER=""
    NIKO_GROUP=""
    NIKO_SV_DIR=""
    NIKO_SVLOG_DIR=""
    NIKO_SV_BIN=""

    if [ ! -f "$NIKO_WORKDIR/src/supervisor.py" ]; then
        die "$NIKO_WORKDIR/src/supervisor.py not found; run this script from the Niko repository"
    fi

    NIKO_MODE="$(niko_detect_mode)"
    NIKO_PYTHON="$(niko_detect_python)" || die "no Python 3 interpreter found; install python3 or create $NIKO_WORKDIR/.venv"

    case "$NIKO_MODE" in
        systemd)
            if [ "${NIKO_FORCE_USER_UNIT:-0}" = "1" ]; then
                NIKO_SCOPE="user"
            elif [ "$(id -u)" -eq 0 ] || have sudo; then
                NIKO_SCOPE="system"
            else
                NIKO_SCOPE="user"
            fi
            if [ "$NIKO_SCOPE" = "system" ]; then
                NIKO_UNIT_PATH="/etc/systemd/system/$UNIT_FILENAME"
                NIKO_OWNER="$(niko_detect_owner)"
                NIKO_GROUP="${NIKO_SERVICE_GROUP:-$(id -gn "$NIKO_OWNER" 2>/dev/null || id -gn)}"
            else
                NIKO_UNIT_PATH="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/$UNIT_FILENAME"
                NIKO_WANTED_BY="default.target"
            fi
            ;;
        runit)
            NIKO_SV_BIN="$(command -v sv 2>/dev/null || true)"
            if [ -n "${PREFIX:-}" ] && [ -d "$PREFIX/var/service" ]; then
                NIKO_SV_DIR="$PREFIX/var/service"
                NIKO_SVLOG_DIR="$PREFIX/var/log/sv"
            else
                NIKO_SV_DIR="${SVDIR:-/var/service}"
                NIKO_SVLOG_DIR="/var/log/sv"
            fi
            ;;
    esac

    # Prefer wherever the shell already looks, then /usr/local/bin, then a
    # per-user directory. Termux keeps everything under $PREFIX.
    if [ -n "${PREFIX:-}" ] && [ -d "$PREFIX/bin" ]; then
        NIKO_BIN_DIR="$PREFIX/bin"
    elif [ -d /usr/local/bin ] && [ -w /usr/local/bin ]; then
        NIKO_BIN_DIR="/usr/local/bin"
    elif [ "$NIKO_SCOPE" != "user" ] && [ -d /usr/local/bin ] && have sudo; then
        NIKO_BIN_DIR="/usr/local/bin"
    else
        NIKO_BIN_DIR="${XDG_BIN_HOME:-$HOME/.local/bin}"
    fi

    NIKO_STATE_DIR="${NIKO_STATE_DIR_OVERRIDE:-${XDG_STATE_HOME:-$HOME/.local/state}/niko}"
}

niko_report() {
    note "Repository: $NIKO_WORKDIR"
    note "Python:     $NIKO_PYTHON"
    case "$NIKO_MODE" in
        systemd) note "Manager:    systemd ($NIKO_SCOPE unit at $NIKO_UNIT_PATH)" ;;
        runit) note "Manager:    runit ($NIKO_SV_DIR/niko)" ;;
        process) note "Manager:    none found, Niko runs as a background process" ;;
    esac
    note "Command:    $NIKO_BIN_DIR/niko"
    if [ "$NIKO_MODE" = "process" ] && niko_is_termux; then
        note "Tip:        pkg install termux-services, then re-run this script for boot startup"
    fi
    # A system unit runs as the invoking user. A checkout cloned as root (or
    # kept in a root-only directory) leaves that account unable to create
    # data/run and the unit dies at startup with the reason only in the journal.
    if [ "$NIKO_MODE" = "systemd" ] && [ "$NIKO_SCOPE" = "system" ] \
        && [ "$(id -u)" -eq 0 ] && [ "${NIKO_OWNER:-root}" != "root" ] && have sudo \
        && ! sudo -u "$NIKO_OWNER" test -w "$NIKO_WORKDIR"; then
        warn "$NIKO_OWNER cannot write to $NIKO_WORKDIR, but the unit runs as that account and Niko keeps its runtime state in $NIKO_WORKDIR/data; fix with: chown -R $NIKO_OWNER $NIKO_WORKDIR"
    fi
}

_niko_escape() {
    printf '%s' "$1" | sed 's/[\\&|]/\\&/g'
}

# Render a template from this directory into a real file.
niko_render() {
    local template="$1" output="$2"
    sed \
        -e "s|@NIKO_MODE@|$(_niko_escape "${NIKO_MODE:-}")|g" \
        -e "s|@NIKO_SCOPE@|$(_niko_escape "${NIKO_SCOPE:-}")|g" \
        -e "s|@NIKO_UNIT_NAME@|$(_niko_escape "${NIKO_UNIT_NAME:-}")|g" \
        -e "s|@NIKO_UNIT_PATH@|$(_niko_escape "${NIKO_UNIT_PATH:-}")|g" \
        -e "s|@NIKO_WORKDIR@|$(_niko_escape "${NIKO_WORKDIR:-}")|g" \
        -e "s|@NIKO_PYTHON@|$(_niko_escape "${NIKO_PYTHON:-}")|g" \
        -e "s|@NIKO_SV_DIR@|$(_niko_escape "${NIKO_SV_DIR:-}")|g" \
        -e "s|@NIKO_SVLOG_DIR@|$(_niko_escape "${NIKO_SVLOG_DIR:-}")|g" \
        -e "s|@NIKO_SV_BIN@|$(_niko_escape "${NIKO_SV_BIN:-}")|g" \
        -e "s|@NIKO_STATE_DIR@|$(_niko_escape "${NIKO_STATE_DIR:-}")|g" \
        -e "s|@NIKO_WANTED_BY@|$(_niko_escape "${NIKO_WANTED_BY:-}")|g" \
        "$template" >"$output" || die "could not render $template"
}

# Install a file, escalating through sudo only when the destination needs it.
# With NIKO_DRY_RUN=1 the rendered content is printed instead.
niko_install_file() {
    local src="$1" dest="$2" perm="${3:-0644}"
    local dir
    dir="$(dirname "$dest")"

    if [ "${NIKO_DRY_RUN:-0}" = "1" ]; then
        say "dry-run: would install $dest (mode $perm)"
        sed 's/^/    | /' "$src"
        return 0
    fi

    if [ ! -d "$dir" ]; then
        mkdir -p "$dir" 2>/dev/null || niko_sudo mkdir -p "$dir" || die "cannot create $dir"
    fi
    if install -m "$perm" "$src" "$dest" 2>/dev/null; then
        return 0
    fi
    niko_sudo install -m "$perm" "$src" "$dest" || die "cannot write $dest (run as root or install sudo)"
}

niko_write_unit() {
    local tmp rendered source
    tmp="$(mktemp)"
    rendered="$tmp.rendered"
    niko_render "$SERVICE_DIR/niko.service" "$rendered"
    source="$rendered"

    # A system unit names its account; a user unit is owned by whoever starts it.
    if [ "$NIKO_SCOPE" = "system" ]; then
        awk -v owner="$NIKO_OWNER" -v group="$NIKO_GROUP" '
            { print }
            $0 == "[Service]" && !done {
                printf "User=%s\nGroup=%s\n", owner, group
                done = 1
            }
        ' "$rendered" >"$tmp" || die "could not render the service unit"
        source="$tmp"
    fi

    niko_install_file "$source" "$NIKO_UNIT_PATH" 0644
    rm -f "$tmp" "$rendered"
}

niko_write_runit() {
    local service_dir="$NIKO_SV_DIR/niko"
    local tmp
    tmp="$(mktemp)"

    {
        printf '#!/bin/sh\n'
        printf '# Generated by service/setup.sh from the Niko repository.\n'
        printf 'exec 2>&1\n'
        printf 'cd "%s" || exit 1\n' "$NIKO_WORKDIR"
        printf 'exec "%s" src/supervisor.py\n' "$NIKO_PYTHON"
    } >"$tmp"
    niko_install_file "$tmp" "$service_dir/run" 0755

    {
        printf '#!/bin/sh\n'
        printf 'exec svlogd -tt "%s/niko"\n' "$NIKO_SVLOG_DIR"
    } >"$tmp"
    niko_install_file "$tmp" "$service_dir/log/run" 0755

    if [ "${NIKO_DRY_RUN:-0}" != "1" ]; then
        mkdir -p "$NIKO_SVLOG_DIR/niko" 2>/dev/null \
            || niko_sudo mkdir -p "$NIKO_SVLOG_DIR/niko" \
            || warn "could not create $NIKO_SVLOG_DIR/niko"
    fi

    rm -f "$tmp"
}

niko_install_unit() {
    case "$NIKO_MODE" in
        systemd) niko_write_unit ;;
        runit) niko_write_runit ;;
        process) note "no service manager, so there is no unit file to install" ;;
    esac
}

# Remove a file or directory, escalating through sudo only when needed.
niko_remove() {
    local path="$1"
    [ -e "$path" ] || return 0
    if [ -w "$(dirname "$path")" ]; then
        rm -rf "$path"
    else
        niko_sudo rm -rf "$path"
    fi
}

niko_install_cli() {
    local tmp
    tmp="$(mktemp)"
    niko_render "$CLI_TEMPLATE" "$tmp"
    niko_install_file "$tmp" "$NIKO_BIN_DIR/niko" 0755
    rm -f "$tmp"

    if [ "${NIKO_DRY_RUN:-0}" = "1" ]; then
        return 0
    fi

    case ":$PATH:" in
        *":$NIKO_BIN_DIR:"*) ;;
        *) warn "$NIKO_BIN_DIR is not on your PATH; add: export PATH=\"$NIKO_BIN_DIR:\$PATH\"" ;;
    esac
}

niko_reload() {
    if [ "$NIKO_MODE" = "systemd" ]; then
        if [ "${NIKO_DRY_RUN:-0}" = "1" ]; then
            say "dry-run: would reload systemd"
            return 0
        fi
        niko_systemd daemon-reload || warn "systemctl daemon-reload failed"
    fi
}

niko_systemd() {
    if [ "$NIKO_SCOPE" = "user" ]; then
        systemctl --user "$@"
    else
        niko_sudo systemctl "$@"
    fi
}

niko_service_running() {
    case "$NIKO_MODE" in
        systemd) niko_systemd is-active --quiet "$NIKO_UNIT_NAME" ;;
        runit) niko_runit_sv status niko >/dev/null 2>&1 ;;
        process)
            [ -f "$NIKO_STATE_DIR/niko.pid" ] \
                && kill -0 "$(cat "$NIKO_STATE_DIR/niko.pid" 2>/dev/null)" 2>/dev/null
            ;;
        *) return 1 ;;
    esac
}

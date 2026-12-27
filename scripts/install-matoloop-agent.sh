#!/usr/bin/env sh
# MatoLoop native setup and Agent launcher
# Agent source CLI: 1
set -eu

UV_VERSION=0.10.9
PLATFORM=$(uname -s)
USER_PATH=${PATH:-}
DEFAULT_ROOT=${XDG_DATA_HOME:-$HOME/.local/share}/matoloop-agent
BASE=${XDG_DATA_HOME:-$HOME/.local/share}/matoloop
if [ "$PLATFORM" = Darwin ]; then
    DEFAULT_ROOT="$HOME/Library/Application Support/MatoLoop Agent"
    BASE="$HOME/Library/Application Support/MatoLoop"
fi
LEGACY_AGENT=$DEFAULT_ROOT
if [ -f "$BASE/agent/.managed-by-matoloop-agent" ] || [ ! -e "$DEFAULT_ROOT" ]; then
    DEFAULT_ROOT="$BASE/agent"
fi
DESKTOP_REVISION=
desktop_done() {
    printf '\nPress Enter to close. '
    read -r answer || true
}
case "${1:-}" in
    --desktop-install|--desktop-pair)
        # A terminal server may have a different environment from the desktop app.
        [ "$#" -eq 4 ] && { [ -t 0 ] || [ "${MATOLOOP_DESKTOP_NONINTERACTIVE:-}" = 1 ]; } || exit 1
        unset MATOLOOP_AGENT_PAIRING_TOKEN MATOLOOP_AGENT_ID MATOLOOP_AGENT_BACKEND_URL \
            MATOLOOP_AGENT_SOURCE_URL MATOLOOP_AGENT_WRAPPER_PATH MATOLOOP_AGENT_INSTALL_LOCK_FD
        MATOLOOP_AGENT_INSTALL_ROOT=$2
        if [ "${MATOLOOP_DESKTOP_NONINTERACTIVE:-}" != 1 ]; then trap desktop_done EXIT; fi
        ;;
esac
INSTALL_ROOT=${MATOLOOP_AGENT_INSTALL_ROOT:-$DEFAULT_ROOT}
# BSD readlink has neither -f nor -m. Resolve the command without GNU utilities.
RESOLVED_SCRIPT=$0
case "$RESOLVED_SCRIPT" in
    */*) ;;
    *) RESOLVED_SCRIPT=$(command -v "$RESOLVED_SCRIPT" 2>/dev/null || true) ;;
esac
LINK_COUNT=0
while [ -L "$RESOLVED_SCRIPT" ] && [ "$LINK_COUNT" -lt 40 ]; do
    SCRIPT_DIRECTORY=$(CDPATH= cd -P -- "$(dirname -- "$RESOLVED_SCRIPT")" && pwd)
    RESOLVED_SCRIPT=$(readlink "$RESOLVED_SCRIPT")
    case "$RESOLVED_SCRIPT" in
        /*) ;;
        *) RESOLVED_SCRIPT="$SCRIPT_DIRECTORY/$RESOLVED_SCRIPT" ;;
    esac
    LINK_COUNT=$((LINK_COUNT + 1))
done
if [ -f "$RESOLVED_SCRIPT" ]; then
    RESOLVED_SCRIPT="$(CDPATH= cd -P -- "$(dirname -- "$RESOLVED_SCRIPT")" && pwd)/$(basename -- "$RESOLVED_SCRIPT")"
fi
INSTALLED=false
case "$RESOLVED_SCRIPT" in
    */bin/matoloop-agent)
        INSTALLED=true
        INSTALL_ROOT=$(dirname "$(dirname "$RESOLVED_SCRIPT")")
        export MATOLOOP_AGENT_WRAPPER_PATH="$0"
        ;;
esac
case "$INSTALL_ROOT" in
    /*) ;;
    *) INSTALL_ROOT="$PWD/$INSTALL_ROOT" ;;
esac
INSTALL_ROOT=$(printf '%s\n' "$INSTALL_ROOT" | awk -F / '{
    n=0; for (i=1; i<=NF; i++) {
        if ($i=="" || $i==".") continue;
        if ($i=="..") {if (n>0) n--; continue}; a[++n]=$i
    }
    if (n==0) printf "/"; else for (i=1; i<=n; i++) printf "/%s", a[i]; printf "\n"
}')
export MATOLOOP_AGENT_INSTALL_ROOT="$INSTALL_ROOT"
TOOLS_DIR="$INSTALL_ROOT/tools"
UV="$TOOLS_DIR/bin/uv"
PYTHON="$INSTALL_ROOT/bin/python"
MANAGER="$INSTALL_ROOT/installer.py"
WRAPPER=${XDG_BIN_HOME:-$HOME/.local/bin}/matoloop-agent
SERVICE=/etc/systemd/system/matoloop-agent.service
LEGACY_SERVICE=${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/matoloop-agent.service
if [ "$PLATFORM" = Darwin ]; then
    SERVICE="$HOME/Library/LaunchAgents/com.matoloop.agent.plist"
    LEGACY_SERVICE="$SERVICE"
    # launchd does not load interactive shell startup files.
    export PATH="$TOOLS_DIR/bin:$HOME/.local/bin:$PATH:/usr/bin:/bin:/usr/sbin:/sbin"
fi
ROOT=
if [ -f "$RESOLVED_SCRIPT" ]; then
    ROOT=$(CDPATH= cd -- "$(dirname -- "$RESOLVED_SCRIPT")/.." && pwd)
fi
INPUT=
if [ -t 0 ]; then
    # After su the inherited terminal is readable but its device may belong to root.
    INPUT=stdin
elif [ "${MATOLOOP_AGENT_MAINTENANCE:-}" != 1 ] && (: </dev/tty) 2>/dev/null; then
    INPUT=/dev/tty
fi

red= green= yellow= reset=
if [ -t 2 ] && [ "${TERM:-dumb}" != dumb ] && [ -z "${NO_COLOR:-}" ]; then
    red=$(printf '\033[31m') green=$(printf '\033[32m') yellow=$(printf '\033[33m') reset=$(printf '\033[0m')
fi

fail() {
    printf '%sError:%s %s\n' "$red" "$reset" "$*" >&2
    exit 1
}

progress() {
    if [ -n "$INPUT" ]; then printf '%s\n' "$1" >&2; fi
}

SETUP=false
app_target= app_pid=
# The service explicitly uses run. Keep private lifecycle calls and scripted
# Agent-only options on the native launcher, not the interactive controller.
if $INSTALLED && [ -L "$0" ]; then
    case "${1:-}" in
        '') if [ -t 0 ]; then SETUP=true; fi ;;
        pair) if [ "${2:-}" = --agent ] || { [ "$#" = 1 ] && [ -t 0 ]; }; then SETUP=true; fi ;;
        status|adopt|--agent|--desktop|--all) SETUP=true ;;
        --setup) SETUP=true; shift ;;
        update|uninstall|install|source)
            if [ -f "$BASE/bin/matoloop" ] && [ -t 0 ] && [ "$#" = 1 ]; then SETUP=true; fi
            for option do
                case "$option" in --desktop|--agent|--all|--from-github|--build-local|--from-source) SETUP=true ;; esac
            done
            if ! $SETUP && [ "$1" = uninstall ] && [ -f "$BASE/bin/matoloop" ]; then
                SETUP=true; set -- "$@" --agent
            fi ;;
    esac
elif ! $INSTALLED || [ "${1:-}" = --agent-bootstrap ]; then
    case "${RESOLVED_SCRIPT##*/}" in matoloop|install.sh) SETUP=true ;; esac
    case "${1:-}" in
        --agent-bootstrap) INSTALLED=false SETUP=false; shift ;;
        --desktop-update)
            app_target=${MATOLOOP_DESKTOP_REVISION:?} app_origin=${MATOLOOP_DESKTOP_ORIGIN:?}
            app_current=${MATOLOOP_DESKTOP_CURRENT:?} app_mode=${MATOLOOP_DESKTOP_MODE:?} app_pid=$PPID
            unset MATOLOOP_DESKTOP_REVISION MATOLOOP_DESKTOP_ORIGIN MATOLOOP_DESKTOP_CURRENT MATOLOOP_DESKTOP_MODE MATOLOOP_DESKTOP_PID
            INPUT= SETUP=true
            set -- update --desktop ;;
        --setup) SETUP=true; shift ;;
        --agent|--desktop|--all|--build-local|--from-github|--yes) SETUP=true ;;
    esac
fi
case "$SETUP:${1:-}" in
    false:--build)
        [ -f "$ROOT/scripts/build-agent.py" ] || fail 'Build requires a source checkout.'
        shift
        exec uv run --no-project --python 3.13 "$ROOT/scripts/build-agent.py" "$@"
        ;;
    false:--from-source)
        [ -f "$ROOT/apps/matoloop-agent/pyproject.toml" ] || fail 'Source install requires a checkout.'
        shift
        ;;
esac

RUNTIME=bin/matoloop-agent
if [ "$PLATFORM" = Darwin ]; then RUNTIME='MatoLoop Agent.app/Contents/MacOS/matoloop-agent'; fi
AGENT="$INSTALL_ROOT/venv/$RUNTIME"

ask() {
    [ -n "$INPUT" ] || fail 'Interactive selection requires a terminal.'
    printf '%s' "$1" >&2
    if [ "$INPUT" = stdin ]; then
        read -r answer
    else
        read -r answer < "$INPUT"
    fi || exit 1
}

prepare_installer_input() {
    case "$INPUT" in
        stdin|'') ;;
        *) exec < "$INPUT" ;;
    esac
}

confirm() {
    ask "$1 [y/N] "
    case "$answer" in j|ja|y|yes|J|Y) return 0 ;; *) return 1 ;; esac
}

# Each option is a single key:label argument.
choose() {
    printf '\n%s\n\n' "$1" >&2
    shift
    count=0
    for item in "$@"; do
        count=$((count + 1))
        printf '  %s) %s\n' "$count" "${item#*:}" >&2
    done
    printf '  0) Exit\n\n' >&2
    while :; do
        ask 'Select an option [1]: '
        case "${answer:-1}" in
            0) exit 0 ;;
            [1-9]) if [ "${answer:-1}" -le "$#" ]; then break; fi ;;
        esac
        printf 'Enter a number from 0 to %s.\n' "$#" >&2
    done
    shift $(( ${answer:-1} - 1 ))
    choice=${1%%:*}
}

check_path() {
    case "$1/" in */../*|*/./*) fail 'Unsafe installation directory.' ;; /*) ;; *) fail 'Expected an absolute path.' ;; esac
    while [ "$1" != / ]; do
        [ ! -L "$1" ] || fail "Unexpected symlink: $1"
        set -- "$(dirname "$1")"
    done
}

platform_target() {
    case "$PLATFORM/$(uname -m)" in
        Linux/x86_64) target=linux-x64 ;;
        Linux/aarch64|Linux/arm64) target=linux-arm64 ;;
        Darwin/arm64) target=macos-arm64 ;;
        *) fail 'No native package for this platform. Use a supported source checkout.' ;;
    esac
}

validate_instance() {
    case "$INSTANCE_URL" in http://*|https://*) ;; *) fail 'A MatoLoop instance URL is required.' ;; esac
    case "${INSTANCE_URL#*://}" in ''|*@*|*\?*|*\#*|*[[:space:]]*) fail 'Invalid instance URL.' ;; esac
}

installation_target() {
    validate_instance
    metadata=$(curl -q -gfsS --max-time "${2:-30}" --max-filesize 4096 --proto '=https,http' -- "$INSTANCE_URL/api/execution-agents/installation-target?component=$1") || fail 'Cannot reach the MatoLoop server.'
    metadata=$(printf '%s' "$metadata" | tr -d '[:space:]')
    REVISION=$(printf '%s\n' "$metadata" | sed -nE 's/^\{"revision":"([0-9a-f]{40})","version":"[0-9]{4}-[0-9]{2}-[0-9]{2}-[0-9a-f]{8}"\}$/\1/p')
    case "$metadata" in *-"$(printf '%.8s' "$REVISION")"'"}') ;; *) fail 'Invalid backend version.' ;; esac
    [ "${#REVISION}" = 40 ] || fail 'Invalid backend revision.'
    VERSION=${metadata##*\"version\":\"}
    VERSION=${VERSION%%\"*}
}

# Only a missing release can offer a local build. Never recover from a failed
# transfer or integrity check by running different code.
obtain() {
    [ "${#REVISION}" = 40 ] || fail 'Invalid installation revision.'
    case "$REVISION" in *[!0-9a-f]*) fail 'Invalid installation revision.' ;; esac
    name="matoloop-$1-$REVISION-$target.$2"
    url="https://github.com/devmato/mato-loop/releases/download/native-$REVISION/$name"
    ARCHIVE="$STAGE/$name"
    case "$MODE" in
        auto|github)
            code=$(curl -q --proto '=https' --proto-redir '=https' --max-time 60 --max-filesize 4096 -sSL \
                --output "$ARCHIVE.sha256" --write-out '%{http_code}' -- "$url.sha256")
            if [ "$code" = 404 ] && [ "$MODE" = auto ] && [ -n "$INPUT$app_target" ] &&
                [ "${MATOLOOP_AGENT_MAINTENANCE:-}" != 1 ] && [ "${MATOLOOP_DESKTOP_NONINTERACTIVE:-}" != 1 ]; then
                available=$(curl -q --proto '=https' --max-time 30 -sS -I -o /dev/null -w '%{http_code}' -- "$url")
                [ "$available" = 404 ] || fail 'Package checksum missing. Refusing to build instead.'
                if [ -z "$app_target" ]; then
                    confirm "No GitHub package for $1. Build locally from official sources now and for future updates?" || fail 'Build cancelled.'
                fi
                MODE=local
            else
                [ "$code" = 200 ] || fail "No checksum for $name (HTTP $code)."
                progress "Downloading the $1 package..."
                curl -q --proto '=https' --proto-redir '=https' --max-time 900 -fsSL --output "$ARCHIVE" -- "$url"
            fi ;;
        local) ;;
        checkout) [ "$1" = desktop ] || fail 'Use --from-source for a local Agent checkout.' ;;
        *) fail 'Invalid installation source.' ;;
    esac
    if [ "$MODE" = local ] || [ "$MODE" = checkout ]; then
        update_phase=build
        build_native "$1" "$2" </dev/null >&2
    fi
}

digest() {
    if [ "$PLATFORM" = Darwin ]; then shasum -a 256; else sha256sum; fi < "$ARCHIVE"
}

verify_archive() {
    expected=$(awk 'NR==1 {print $1}' "$ARCHIVE.sha256")
    actual=$(digest)
    [ "${actual%% *}" = "$expected" ] || fail 'Package checksum mismatch.'
}

private_uv() (
    bootstrap=$(mktemp "${TMPDIR:-/tmp}/matoloop-uv.XXXXXX")
    trap 'rm -f "$bootstrap"' EXIT
    curl -q --proto '=https' --proto-redir '=https' --tlsv1.2 -fsSL --max-time 120 -o "$bootstrap" "https://astral.sh/uv/$UV_VERSION/install.sh"
    UV_UNMANAGED_INSTALL="$1/bin" sh "$bootstrap"
)

# Build in a private, disposable directory. An instance-selected SHA must be
# reachable from an official branch, not merely fetchable via a fork on GitHub.
build_native() (
    if [ -n "$INPUT" ]; then
        progress "Building $1 locally. This may take a few minutes..."
        # Keep errexit active for each build step. Only show output on failure.
        log="$STAGE/$1-build.log"
        exec 3>&2 >"$log" 2>&1
        trap 'rc=$?; if [ "$rc" -ne 0 ]; then tail -n 25 "$log" >&3; fi' EXIT
    fi
    command -v git >/dev/null || fail 'Local builds require Git.'
    if [ "$PLATFORM" = Linux ] && [ "$1" = agent ]; then
        command -v objdump >/dev/null || fail 'Local Agent builds require objdump (binutils).'
    fi
    if [ "$PLATFORM" = Darwin ]; then
        xcode-select -p >/dev/null || fail 'Local builds require Xcode Command Line Tools.'
        PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
    fi
    # Do not reuse the other component's checkout or ancestry check.
    work="$STAGE/build/$1"
    mkdir -p -m 700 "$work/home" "$work/tmp"
    export HOME="$work/home" TMPDIR="$work/tmp" XDG_CACHE_HOME="$work/home/cache" XDG_CONFIG_HOME="$work/home/config" XDG_DATA_HOME="$work/home/data"
    export UV_CACHE_DIR="$work/uv-cache" UV_PYTHON_INSTALL_DIR="$work/python" UV_PYTHON_INSTALL_BIN=0
    export COREPACK_HOME="$work/corepack" npm_config_cache="$work/npm" ELECTRON_CACHE="$work/electron" ELECTRON_BUILDER_CACHE="$work/builder"
    export GIT_TERMINAL_PROMPT=0 GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 BUILD_REVISION="$REVISION"
    unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_CONFIG_COUNT GIT_CONFIG_PARAMETERS VIRTUAL_ENV UV_PROJECT_ENVIRONMENT CSC_LINK CSC_KEY_PASSWORD
    repo="$work/repo" history="$work/repo"
    if [ "$MODE" = checkout ]; then
        # Include local edits, not node_modules, ignored files or build output.
        mkdir "$repo"
        git -C "$ROOT" ls-files -co --exclude-standard -z -- apps/frontend apps/desktop scripts > "$work/files"
        tar -C "$ROOT" -cf "$work/checkout.tar" --null -T "$work/files"
        tar -C "$repo" -xf "$work/checkout.tar"
        history=$ROOT
    else
        git init -q "$repo"
        git -C "$repo" remote add origin https://github.com/devmato/mato-loop.git
        git -C "$repo" fetch -q --filter=blob:none --no-tags origin refs/heads/develop:refs/remotes/origin/develop refs/heads/main:refs/remotes/origin/main
        git -C "$repo" merge-base --is-ancestor "$REVISION" origin/develop ||
            git -C "$repo" merge-base --is-ancestor "$REVISION" origin/main || fail 'Not an official release commit.'
        git -C "$repo" checkout -q --detach "$REVISION"
    fi
    [ "$(git -C "$history" rev-parse HEAD)" = "$REVISION" ] || fail 'Unexpected source revision.'
    if [ "$1" = agent ]; then
        if ! command -v uv >/dev/null; then
            private_uv "$work"
            PATH="$work/bin:$PATH"
        fi
        sh "$repo/scripts/install-matoloop-agent.sh" --build --output-dir "$STAGE"
    else
        for tool in node npm corepack; do command -v "$tool" >/dev/null || fail 'Desktop builds require Node.js 22, npm and Corepack.'; done
        [ "$(git -C "$history" rev-parse --is-shallow-repository)" = false ] || fail 'Desktop requires full commit history.'
        count=$(git -C "$history" rev-list --count "$REVISION")
        printf '%s\n' "$count" > "$STAGE/desktop-build"
        timestamp=$(git -C "$history" show -s --format=%ct "$REVISION")
        day=$(node -p "new Date(Number(process.argv[1])*1000).toISOString().slice(0,10)" "$timestamp")
        export MATOLOOP_VERSION="$day-$(printf '%.8s' "$REVISION")" MATOLOOP_DESKTOP_BUILD="$count" CSC_IDENTITY_AUTO_DISCOVERY=false
        cd "$repo/apps/desktop"
        npm run bundle
        if [ "$PLATFORM" = Darwin ]; then npm run dist -- --mac zip --arm64; else npm run dist -- --linux AppImage --x64; fi
        set -- dist/*."$2"
        [ "$#" = 1 ] && [ -s "$1" ] || fail 'Expected a single desktop package.'
        mv "$1" "$ARCHIVE"
        digest > "$ARCHIVE.sha256"
    fi
)

stage_package() {
    platform_target
    if [ -z "$ARCHIVE" ]; then obtain agent tar.gz; fi
    verify_archive
    mkdir -m 700 "$STAGE/package"
    tar -xzf "$ARCHIVE" -C "$STAGE/package"
    revision=$(cat "$STAGE/package/revision.txt")
    [ "${#revision}" = 40 ] || fail 'Invalid package revision.'
    case "$revision" in *[!0-9a-f]*) fail 'Invalid package revision.' ;; esac
    [ "$revision" = "${REVISION:-$revision}" ] || fail 'Package does not match the backend revision.'
    [ -x "$STAGE/package/$RUNTIME" ] || fail 'Missing Agent executable.'
    if [ "${MATOLOOP_UNIFIED_SETUP:-}" = 1 ]; then
        grep -qx '# Agent source CLI: 1' "$STAGE/package/scripts/install-matoloop-agent.sh" || fail 'The target predates unified Agent management.'
    fi
    if [ -n "${MODE:-}" ]; then printf '%s\n' "$MODE" > "$STAGE/package-source"; fi
}

if [ "${1:-}" = --stage-package ]; then
    REVISION=$2 STAGE=$3 ARCHIVE= MODE=${4:-auto}
    stage_package
    exit 0
fi

# Only one contender can rename the dead owner's exact stage. An empty lock
# might belong to an older installer or one still starting: never steal it.
setup_lock() {
    lock="$BASE/.setup-lock" stale=
    if ! mkdir "$lock" 2>/dev/null; then
        [ -d "$lock" ] && [ ! -L "$lock" ] && [ -O "$lock" ] || fail 'Cannot create setup lock.'
        set -- "$lock"/*
        [ "$#" = 1 ] && [ -d "$1" ] && [ ! -L "$1" ] && [ -O "$1" ] || fail 'Cannot identify setup lock owner.'
        name=${1##*/}
        case "$name" in *[!a-zA-Z0-9.]*) fail 'Invalid setup lock owner.' ;; esac
        printf '%s\n' "$name" | grep -Eq '^[1-9][0-9]{0,8}\.[a-zA-Z0-9]{6}$' || fail 'Invalid setup lock owner.'
        if kill -0 "${name%%.*}" 2>/dev/null; then fail 'Another setup is running.'; fi
        stale="$BASE/.setup.$name"
        [ ! -e "$stale" ] && [ ! -L "$stale" ] || fail 'Setup recovery path occupied.'
        mv "$1" "$stale" || fail 'Setup lock changed.'
    fi
    STAGE=$(mktemp -d "$lock/$$.XXXXXX") || { rmdir "$lock"; exit 1; }
    if [ -n "$stale" ] && [ ! -e "$stale/previous" ] && [ ! -L "$stale/previous" ]; then rm -rf "$stale"; fi
}

# Keep the setup CLI independent of either component's lifetime. Neither the
# shared base nor an existing Electron profile is ever removed recursively.
setup_cleanup() {
    if [ "$?" -ne 0 ] && [ -n "$app_target" ] && [ -n "$update_phase" ]; then
        (printf 'error:%s\n' "$update_phase") || :
    fi
    [ -n "$STAGE" ] || return 0
    if [ -n "${saved_app:-}" ] && [ ! -e "$external" ] && [ ! -L "$external" ] && [ ! -e "$DESKTOP" ]; then
        mv "$saved_app" "$external" || return 1
    fi
    if [ -d "$STAGE/previous" ] && [ ! -e "$DESKTOP" ]; then
        mv "$STAGE/previous" "$DESKTOP" || return 1
    fi
    rm -rf "$STAGE"
    rmdir "$BASE/.setup-lock" "$BASE/bin" "$BASE/data" "$BASE" 2>/dev/null || :
}

link_command() {
    if [ ! -e "$1" ] && [ ! -L "$1" ]; then
        mkdir -p "$(dirname "$1")"
        ln -s "$CLI" "$1"
    fi
}

# Keep the line literal: never interpolate an installation path as shell code.
profile_line='case ":$PATH:" in *":${XDG_BIN_HOME:-$HOME/.local/bin}:"*) ;; *) export PATH="$PATH:${XDG_BIN_HOME:-$HOME/.local/bin}" ;; esac # MatoLoop CLI'
user_path() (
    bin_dir=$(dirname "$WRAPPER")
    if [ "$1" = add ]; then
        case ":$USER_PATH:" in *":$bin_dir:"*) return 0 ;; esac
        login_shell=${SHELL:-sh}
        case "${login_shell##*/}" in
            bash) set -- add .bashrc
                if [ -f "$HOME/.bash_profile" ]; then set -- "$@" .bash_profile
                elif [ -f "$HOME/.bash_login" ]; then set -- "$@" .bash_login
                else set -- "$@" .profile; fi ;;
            zsh) set -- add .zshrc ;;
            sh|dash|'') set -- add .profile ;;
            *) return 1 ;;
        esac
    else
        set -- remove .bashrc .bash_profile .bash_login .profile .zshrc
    fi
    operation=$1; shift
    for name in "$@"; do
        file="$HOME/$name"
        if [ -L "$file" ] || { [ -e "$file" ] && { [ ! -f "$file" ] || [ ! -O "$file" ] || [ ! -w "$file" ]; }; }; then
            if [ "$operation" = add ]; then return 1; fi
            continue
        fi
        if [ -f "$file" ] && grep -Fqx "$profile_line" "$file"; then
            [ "$operation" = remove ] || continue
            # Only remove the exact, unchanged installer line.
            tmp=$(mktemp "$HOME/.matoloop-path.XXXXXX") || return 1
            cp -p "$file" "$tmp" && awk -v line="$profile_line" '$0 != line' "$file" > "$tmp" &&
                mv -f "$tmp" "$file" || { rm -f "$tmp"; return 1; }
        elif [ "$operation" = add ]; then
            if [ -s "$file" ] && [ -n "$(tail -c 1 "$file")" ]; then printf '\n' >> "$file" || return 1; fi
            printf '%s\n' "$profile_line" >> "$file" || return 1
        fi
    done
    if [ "$operation" = add ]; then printf 'Open a new terminal or run %s directly.\n' "$WRAPPER"; fi
)

setup_cli() {
    mkdir -p "$BASE/bin"
    if [ "$RESOLVED_SCRIPT" != "$CLI" ]; then
        cp "$RESOLVED_SCRIPT" "$STAGE/matoloop"
        chmod 700 "$STAGE/matoloop"
        mv -f "$STAGE/matoloop" "$CLI"
    fi
    link_command "$LINK"
    if [ ! -f "$INSTALL_ROOT/install.json" ]; then link_command "$WRAPPER"; fi
    if [ -z "$INPUT" ]; then printf 'MatoLoop CLI: %s\n' "$WRAPPER"; fi
}

check_desktop() {
    if [ -n "$desktop_mode" ]; then
        [ ! -L "$record" ] && [ "$(cat "$record")" = "$installed_record" ] || fail 'Desktop installation changed.'
        if [ "$PLATFORM" = Darwin ]; then binary="$DESKTOP/MatoLoop.app/Contents/MacOS/MatoLoop"; else binary="$DESKTOP/MatoLoop.AppImage"; fi
        [ -f "$binary" ] && [ -x "$binary" ] && [ ! -L "$binary" ] || fail 'Missing or invalid Desktop executable.'
    fi
    if [ -d "$DESKTOP" ]; then
        [ -n "$desktop_mode" ] || fail 'Unmanaged desktop directory.'
        for item in "$DESKTOP"/* "$DESKTOP"/.[!.]* "$DESKTOP"/..?*; do
            if [ ! -e "$item" ] && [ ! -L "$item" ]; then continue; fi
            case "${item##*/}" in
                install.json) ;;
                MatoLoop.AppImage) [ "$PLATFORM" = Linux ] || fail "Unexpected file: $item" ;;
                MatoLoop.app) [ "$PLATFORM" = Darwin ] && [ ! -L "$item" ] || fail 'Invalid application bundle.' ;;
                *) fail "Unknown desktop file, move it before continuing: $item" ;;
            esac
        done
    fi
    if [ "$action" != source ] && [ -z "$app_target" ]; then
        if [ "$PLATFORM" = Darwin ]; then
            # Older Electron builds can run without a lock in the managed profile.
            processes=$(ps -U "$(id -u)" -ww -o comm=) || fail 'Cannot check running desktop applications.'
            if printf '%s\n' "$processes" | grep -Eq '(^|/)MatoLoop\.app(\.before-matoloop)?/Contents/MacOS/MatoLoop$'; then
                fail 'Quit MatoLoop Desktop with Command-Q and run setup again.'
            fi
        fi
        for dir in "$PROFILE" "$BASE" "${XDG_CONFIG_HOME:-$HOME/.config}/MatoLoop"; do
            if [ -e "$dir/SingletonLock" ] || [ -L "$dir/SingletonLock" ]; then fail 'Quit MatoLoop Desktop and run setup again.'; fi
        done
    fi
}

mac_link_owned() {
    [ -L "$mac_link" ] && [ "$(readlink "$mac_link")" = "$DESKTOP/MatoLoop.app" ]
}

finish_mac_setup() {
    check_path "$HOME/Applications"
    if ! mac_link_owned; then
        mkdir -p "$HOME/Applications"
        ln -s "$DESKTOP/MatoLoop.app" "$HOME/Applications/"
    fi
    printf '\nMatoLoop Desktop is ready.\nApplications: %s\n' "$mac_link"
    if ! $yes; then
        ask 'Launch MatoLoop now? [Y/n] '
        case "$answer" in ''|j|ja|y|yes|J|Y) /usr/bin/open "$DESKTOP/MatoLoop.app" ;; esac
    fi
}

desktop_build() {
    manifest="https://github.com/devmato/mato-loop/releases/download/native-$1/matoloop-desktop-$1.json"
    json=$(curl -q --proto '=https' --proto-redir '=https' -fsSL --max-filesize 4096 --max-time 60 -- "$manifest")
    json=$(printf '%s' "$json" | tr -d '[:space:]')
    case "$json" in *"\"revision\":\"$1\""*) ;; *) fail 'Invalid desktop release revision.' ;; esac
    printf '%s\n' "$json" | sed -nE 's/^.*"build":([1-9][0-9]{0,8})[,}].*$/\1/p'
}

# Do not launch an external app to identify it. A name match alone can block
# a duplicate install, but cannot authorize replacing or removing a file.
detect_desktop() {
    if [ "$PLATFORM" = Darwin ]; then
        set -- "$HOME/Applications/MatoLoop.app" /Applications/MatoLoop.app
    else
        if command -v dpkg-query >/dev/null && [ "$(dpkg-query -W -f='${db:Status-Abbrev}' matoloop-desktop 2>/dev/null || :)" = 'ii ' ]; then
            external='DEB (system-managed)'; return 0
        fi
        set -- "$HOME/Applications"/*[Mm]ato[Ll]oop*.AppImage "$(dirname "$LINK")"/*[Mm]ato[Ll]oop*.AppImage "$HOME"/*[Mm]ato[Ll]oop*.AppImage
    fi
    for candidate in "$@" "$desktop_path"; do
        [ -e "$candidate" ] || continue
        [ -z "$external" ] || [ "$candidate" = "$external" ] || fail 'Multiple Desktop installations detected. Resolve the conflict first.'
        external=$candidate
    done
}

verify_desktop() {
    check_path "$external"
    case "$external/" in "$BASE/"*|"$INSTALL_ROOT/"*) fail 'Cannot adopt a file inside a managed directory.' ;; esac
    case "$BASE/" in "$external/"*) fail 'Unsafe Desktop path.' ;; esac
    [ -O "$external" ] && [ -w "$(dirname "$external")" ] || fail 'Desktop must be owned and writable by the installing user.'
    [ ! -e "$external.before-matoloop" ] && [ ! -L "$external.before-matoloop" ] || fail 'A previous Desktop backup exists.'
    if [ "$PLATFORM" = Darwin ]; then
        case "$external" in */MatoLoop.app) ;; *) fail 'Expected MatoLoop.app.' ;; esac
        plist="$external/Contents/Info.plist"
        check_path "$plist"
        check_path "$external/Contents/MacOS/MatoLoop"
        check_path "$external/Contents/Resources/app.asar"
        [ -x "$external/Contents/MacOS/MatoLoop" ] && [ -f "$external/Contents/Resources/app.asar" ] &&
            [ "$(plutil -extract CFBundleIdentifier raw -o - "$plist")" = com.devmato.matoloop.desktop ] || fail 'Not a packaged MatoLoop app.'
        codesign --verify --deep --strict "$external" || fail 'The existing macOS app failed its integrity check.'
        version=$(plutil -extract CFBundleShortVersionString raw -o - "$plist")
        previous_build=$(printf '%s\n' "$version" | awk -F. '/^1\.[0-9]+\.[0-9]+$/ && $3<10000 {printf "%.0f", $2*10000+$3} /^0\.1\.0$/ {print 0}')
        [ -n "$previous_build" ] || fail 'Unknown macOS Desktop version.'
    else
        [ -f "$external" ] && [ -x "$external" ] || fail 'Expected an executable AppImage.'
        old=${desktop_revision:-$(basename "$external" | sed -nE 's/^matoloop-desktop-([a-f0-9]{40})-linux-x64\.AppImage$/\1/p')}
        old=${old:-$REVISION}
        [ "${#old}" = 40 ] || fail 'Expected the installed AppImage revision.'
        case "$old" in *[!0-9a-f]*) fail 'Invalid AppImage revision.' ;; esac
        checksum="https://github.com/devmato/mato-loop/releases/download/native-$old/matoloop-desktop-$old-linux-x64.AppImage.sha256"
        curl -q --proto '=https' --proto-redir '=https' --max-filesize 4096 --max-time 60 -fsSL -o "$STAGE/old.sha256" -- "$checksum"
        original_digest=$(sha256sum < "$external")
        [ "${original_digest%% *}" = "$(awk 'NR==1 {print $1}' "$STAGE/old.sha256")" ] || fail 'Unverified AppImage. Specify its original --desktop-revision SHA.'
        previous_build=$(desktop_build "$old")
    fi
    [ "$previous_build" -ge 0 ] || fail 'Cannot establish the installed build.'
    external_id=$(ls -di "$external" | awk '{print $1}')
}

prepare_desktop() {
    case "$target" in
        macos-arm64) format=zip ;;
        linux-x64) format=AppImage ;;
        *) fail 'Desktop requires Linux x64 or Apple Silicon.' ;;
    esac
    printf '%s\n' "$INSTANCE_URL" | grep -Eq "^$origin_pattern$" || fail 'Expected an HTTPS origin without a path.'
    MODE=${source_mode:-${desktop_mode:-auto}}
    update_phase=download
    obtain desktop "$format"
    update_phase=verify
    progress 'Verifying the Desktop package...'
    verify_archive
    if [ "$MODE" = auto ] || [ "$MODE" = github ]; then desktop_build "$REVISION" > "$STAGE/desktop-build"; fi
    build=$(cat "$STAGE/desktop-build")
    [ "$build" -gt 0 ] || fail 'Invalid desktop build number.'
    if [ -n "$external" ]; then [ "$build" -ge "$previous_build" ] || fail 'Refusing to downgrade the external Desktop.'; fi
    if [ -n "$desktop_mode" ] && [ "$MODE" != checkout ] && [ "$installed_revision" != "$REVISION" ]; then
        [ "$build" -gt "$installed_build" ] || fail 'Refusing to downgrade the installed Desktop.'
    fi
    # Electron holds stdin open only while the offer is current. EOF means
    # cancel, including ordinary quit. Recheck the original digest on restart.
    if [ -n "$app_target" ]; then
        rm -rf "$STAGE/build"
        update_phase=
        printf 'ready\n'
        read -r decision && [ "$decision" = restart ] || exit 1
        update_phase=target
        installation_target desktop
        [ "$app_target" = "$REVISION" ] || fail 'Desktop update target changed.'
        update_phase=verify
        check_desktop
        actual=$(digest)
        [ "${actual%% *}" = "$expected" ] || fail 'Desktop archive changed.'
    fi
    next="$STAGE/desktop"
    mkdir "$next"
    if [ "$PLATFORM" = Darwin ]; then
        mkdir "$STAGE/zip"
        ditto -x -k "$ARCHIVE" "$STAGE/zip"
        mv "$STAGE/zip/MatoLoop.app" "$next/"
        [ -x "$next/MatoLoop.app/Contents/MacOS/MatoLoop" ] && [ ! -L "$next/MatoLoop.app" ] || fail 'Invalid desktop application.'
        codesign --verify --deep --strict "$next/MatoLoop.app"
    else
        mv "$ARCHIVE" "$next/MatoLoop.AppImage"
        chmod 700 "$next/MatoLoop.AppImage"
    fi
    desktop_record "$MODE" "$REVISION" "$build" "$INSTANCE_URL" > "$next/install.json"
}

desktop_record() {
    # Preserve the active source while an offline preference change is pending.
    pending=
    if [ "${5:-$1}" != "$1" ]; then pending=",\"installedMode\":\"$5\""; fi
    printf '{"component":"desktop","mode":"%s","revision":"%s","build":%s,"instanceUrl":"%s"%s}\n' "$1" "$2" "$3" "$4" "$pending"
}

# Only read the installer's own scalar metadata here. Never read credentials or
# execute a discovered legacy launcher to identify a previous installation.
agent_field() {
    sed -nE 's/^[[:space:]]*"'"$1"'"[[:space:]]*:[[:space:]]*"([^"\\]*)",?[[:space:]]*$/\1/p' "$INSTALL_ROOT/install.json"
}

detect_agent() {
    if [ -e "$LEGACY_AGENT" ] && [ -e "$BASE/agent" ]; then fail 'Ambiguous Agent directories. Resolve the conflict first.'; fi
    check_path "$INSTALL_ROOT"
    for path in bin bin/matoloop-agent .managed-by-matoloop-agent install.json data data/config.json data/agent-state venvs; do
        [ ! -L "$INSTALL_ROOT/$path" ] || fail "Unexpected Agent link: $path"
    done
    [ -f "$INSTALL_ROOT/install.json" ] || return 0
    [ -f "$INSTALL_ROOT/.managed-by-matoloop-agent" ] && [ -f "$launcher" ] && [ -x "$launcher" ] &&
        [ -O "$launcher" ] && [ -O "$INSTALL_ROOT" ] && [ -O "$INSTALL_ROOT/install.json" ] || fail 'Unrecognized Agent installation.'
    agent_kind=$(agent_field sourceType)
    agent_origin=$(agent_field instanceUrl)
    case "$agent_kind" in
        checkout) agent_mode=checkout ;;
        managed|package) agent_mode=$(agent_field packageSource); agent_mode=${agent_mode:-auto} ;;
        *) fail 'Unrecognized Agent metadata. Use the original installer.' ;;
    esac
    case "$agent_mode" in auto|github|local|checkout) ;; *) fail 'Invalid Agent source.' ;; esac
    active_agent_mode=$(agent_field installedMode)
    active_agent_mode=${active_agent_mode:-$agent_mode}
    case "$agent_origin" in http://*|https://*) ;; *) fail 'Invalid Agent instance.' ;; esac
    case "${agent_origin#*://}" in ''|*@*|*\?*|*\#*|*[[:space:]]*) fail 'Invalid Agent instance.' ;; esac
    agent_present=true
    if [ "$agent_kind" != checkout ] && ! grep -Eq '^[[:space:]]*"setupManaged": true,?$' "$INSTALL_ROOT/install.json"; then agent_legacy=true; fi
}

source_label() {
    case "$1" in
        auto) echo Automatic ;;
        github) echo 'GitHub package' ;;
        local) echo 'Local build' ;;
        checkout) echo 'Local checkout' ;;
    esac
}

agent_version() {
    stamp="$INSTALL_ROOT/venv/revision.txt"
    if [ "$agent_kind" = managed ]; then stamp="$INSTALL_ROOT/source/libs/python/version/src/matoloop_version/build-version.txt"; fi
    sed -nE '1s/^([a-f0-9]{40}|[0-9]{4}-[0-9]{2}-[0-9]{2}-[a-f0-9]{8})$/\1/p;1q' "$stamp" 2>/dev/null || :
}

agent_status_lines() {
    service=Unknown
    if [ "$PLATFORM" = Linux ]; then
        case "$(systemctl is-active matoloop-agent.service 2>/dev/null || :)" in
            active) service=Running ;; inactive|failed) service=Stopped ;;
        esac
    elif job=$(launchctl print "gui/$(id -u)/com.matoloop.agent" 2>/dev/null); then
        service=Stopped
        if printf '%s\n' "$job" | grep -Eq '^[[:space:]]*state = running$'; then service=Running; fi
    fi
    credential="$INSTALL_ROOT/data/agent-state/credential.json"
    pairing='Not paired'
    if [ -L "$credential" ]; then pairing=Unknown
    elif [ -f "$credential" ]; then pairing=Paired; fi
    printf 'Service: %s\nPairing: %s\n' "$service" "$pairing"
}

show_components() {
    if [ "$component" != agent ]; then
        if [ "$action" = source ]; then printf 'Desktop: %s\n' "${desktop_mode:-–}"
        elif [ -n "$desktop_mode" ]; then printf 'Desktop: %s (%s) · %s · %s\n' "$installed_revision" "$desktop_mode" "$installed_origin" "$DESKTOP"
        else printf 'Desktop: %s\n' "${external:-–}"; fi
    fi
    if [ "$component" != desktop ]; then
        if [ "$action" = source ] || ! $agent_present; then printf 'Agent: %s\n' "${agent_mode:-–}"
        else
            version=$(agent_version)
            printf 'Agent: %s (%s, %s) · %s · %s\n' "${version:-–}" "$agent_mode" "$agent_kind" "$agent_origin" "$INSTALL_ROOT"
            agent_status_lines
            if $agent_legacy; then echo 'Agent: use adopt --agent to manage this installation.'; fi
        fi
    fi
}

# Print the summary on stderr and return only the available actions on stdout.
component_summary() (
    label=$2 actions=$3 origin=$4 color=
    case "$actions" in
        install) state='Not installed' ;;
        adopt) state='Not managed' ;;
        uninstall) state='Local checkout' ;;
        '') state='System managed' ;;
        'update uninstall')
            name=$(printf '%s' "$1" | tr '[:upper:]' '[:lower:]')
            if [ "$origin" != "$preview_url" ]; then state='Different server'
            elif [ "$5" != "$6" ]; then state='Source changed' color=$yellow
            elif preview=$(INSTANCE_URL=$origin; installation_target "$name" 4 2>/dev/null; printf '%s %s' "$REVISION" "$VERSION"); then
                if [ "$label" = "${preview% *}" ] || [ "$label" = "${preview#* }" ]; then
                    label=${preview#* } state='Up to date' color=$green actions=uninstall
                else state="Server target: ${preview#* }" color=$yellow; fi
            else state='Could not check the server version.'; fi ;;
    esac
    if [ "$1" = Agent ] && [ "${#label}" = 40 ]; then
        stamp="$INSTALL_ROOT/venv/bin/_internal/matoloop_version/build-version.txt"
        if [ "$PLATFORM" = Darwin ]; then stamp="$INSTALL_ROOT/venv/MatoLoop Agent.app/Contents/Resources/matoloop_version/build-version.txt"; fi
        if [ -f "$stamp" ]; then
            dated=$(sed -nE "1s/^([0-9]{4}-[0-9]{2}-[0-9]{2}-$(printf '%.8s' "$2"))$/\\1/p;1q" "$stamp" 2>/dev/null || :)
            label=${dated:-$label}
        fi
    fi
    if [ "${#label}" = 40 ]; then label=; fi
    printf '  %-9s %-20s %s%s%s\n' "$1" "$label" "$color" "$state" "$reset" >&2
    printf '%s' "$actions"
)

setup_menu() {
    case "$target" in
        macos-arm64) platform='macOS (Apple Silicon)' ;;
        linux-arm64) platform='Linux (ARM64)' ;;
        linux-x64) platform='Linux (x64)' ;;
    esac
    printf '\nMatoLoop Setup\n----------------------------------------\nPlatform: %s\n' "$platform" >&2
    preview_url=${INSTANCE_URL:-${installed_origin:-$agent_origin}}
    if [ -n "$preview_url" ]; then
        (INSTANCE_URL=$preview_url; validate_instance)
        printf 'Server:   %s\n' "$preview_url" >&2
        if [ -n "$desktop_mode" ] || $agent_present; then progress 'Checking for updates...'; fi
    fi
    agent_build=
    if $agent_present; then agent_build=$(agent_version); fi
    printf '\n' >&2
    if [ "$component" != agent ]; then
        desktop_actions=$(component_summary Desktop "$installed_revision" "$desktop_actions" "${installed_origin:-}" "$active_desktop_mode" "$desktop_mode")
    fi
    agent_actions=$(component_summary Agent "$agent_build" "$agent_actions" "$agent_origin" "$active_agent_mode" "$agent_mode")
    set -- 'What would you like to do?'
    if $agent_present; then
        agent_status_lines >&2
        if ! $agent_legacy && [ "$pairing" = 'Not paired' ]; then set -- "$@" 'pair:Pair agent'; fi
    fi
    available=" $desktop_actions $agent_actions status "
    for item in 'adopt:Adopt an existing installation' update:Update install:Install 'status:Installation details' uninstall:Uninstall; do
        case "$available" in *" ${item%%:*} "*) set -- "$@" "$item" ;; esac
    done
    while :; do
        choose "$@"
        action=$choice
        if [ "$action" != pair ] || pair_agent; then return 0; fi
    done
}

pair_agent() {
    [ "$(id -u)" -ne 0 ] || fail 'Run setup as a regular user.'
    $agent_present || fail 'Install the Agent before pairing.'
    if $agent_legacy && ! $INSTALLED; then fail 'Use adopt --agent to take over the existing installation first.'; fi
    check_launcher
    printf 'Server:   %s\n' "$agent_origin"
    origin=${agent_origin%/}
    websocket="ws${origin#http}/api/execution-agents/connect"
    while :; do
        if "$launcher" pair --backend-url "$websocket"; then return 0; else result=$?; fi
        [ -t 0 ] && confirm 'Pairing failed. Retry?' || return "$result"
    done
}

check_launcher() {
    if [ "$agent_kind" = package ]; then
        cmp -s "$launcher" "$INSTALL_ROOT/venv/scripts/install-matoloop-agent.sh" || fail 'Agent launcher does not match the installed release.'
    fi
}

set_source() {
    if $desktop; then
        check_desktop
        desktop_record "$source_mode" "$installed_revision" "$installed_build" "$installed_origin" "$active_desktop_mode" > "$STAGE/install.json"
    fi
    if $agent; then
        agent_mode=$("$launcher" source "$source_mode")
    fi
    if $desktop; then
        mv -f "$STAGE/install.json" "$record"
        desktop_mode=$source_mode
    fi
    show_components
}

up_to_date() {
    # Explicit installs repair, and a pending source change still needs activation.
    [ "$action" = update ] && [ "$source_mode" != checkout ] && [ "$1" = "$REVISION" ] &&
        [ "$2" = "$3" ] && [ "$2" = "${source_mode:-$2}" ]
}

setup() {
    umask 077
    action= component= source_mode= INSTANCE_URL= HOME_DIRECTORY= yes=false purge=false desktop_path= desktop_revision= saved_app=
    case "${1:-}" in install|update|status|uninstall|source|adopt|pair) action=$1; shift ;; esac
    if [ "$action" = pair ]; then
        case "$#:${1:-}" in 0:|1:--agent) component=agent; set -- ;; *) fail 'Use matoloop-agent pair.' ;; esac
    fi
    while [ "$#" -gt 0 ]; do
        case "$1" in
            --instance-url|--desktop-path|--desktop-revision|--home)
                case "${2:-}" in ''|--*) fail "Missing value for $1." ;; esac ;;
        esac
        case "$1" in
            --agent|--desktop|--all) [ -z "$component" ] || fail 'Select one component option.'; component=${1#--} ;;
            auto|github|local) [ "$action" = source ] && [ -z "$source_mode" ] || fail 'Use source auto|github|local.'; source_mode=$1 ;;
            --from-github|--build-local|--from-source)
                [ "$action" != source ] || fail 'Use source auto|github|local.'
                [ -z "$source_mode" ] || fail 'Select one source.'
                case "$1" in --from-github) source_mode=github ;; --build-local) source_mode=local ;; *) source_mode=checkout ;; esac ;;
            --instance-url) INSTANCE_URL=${2%/}; shift ;;
            --desktop-path) desktop_path=$2; shift ;;
            --desktop-revision) desktop_revision=$2; shift ;;
            --home) HOME_DIRECTORY=$2; shift ;;
            --yes) yes=true ;;
            --purge) purge=true ;;
            -h|--help) printf '%s\n' 'Usage: matoloop-agent [install|update|status|uninstall] [--agent|--desktop|--all] [--from-github|--build-local|--from-source] [--instance-url URL] [--home PATH] [--yes] [--purge]' '       matoloop-agent pair' '       matoloop-agent source [auto|github|local] [--agent|--desktop|--all]' '       matoloop-agent adopt [--agent|--desktop|--all] [--instance-url URL] [--desktop-path PATH] [--desktop-revision SHA]'; return 0 ;;
            *) fail "Unknown setup option: $1" ;;
        esac
        shift
    done
    if [ "$action" = source ] && { [ -n "$INSTANCE_URL$HOME_DIRECTORY" ] || $purge; }; then fail 'Source only changes the update preference.'; fi
    if [ -n "$desktop_path$desktop_revision" ]; then
        case "$action:$component" in adopt:desktop|status:desktop) ;; *) fail 'Use adopt or status --desktop with a Desktop path.' ;; esac
        if [ -n "$desktop_path" ]; then [ -e "$desktop_path" ] || fail 'Desktop path not found.'; fi
    fi
    platform_target
    choose_action=false
    if $yes; then
        case "$action" in
            status|source) ;;
            *) [ -n "$component" ] || fail 'Specify --agent, --desktop or --all with --yes.' ;;
        esac
        # Reuse the Agent's non-interactive maintenance path (including sudo -n).
        INPUT=
        exec </dev/null
        export MATOLOOP_AGENT_MAINTENANCE=1 GIT_TERMINAL_PROMPT=0
    elif [ -z "$component" ] && [ "$action" != status ] && [ "$action" != source ]; then
        if [ -z "$action" ]; then choose_action=true; fi
        if [ -n "${SSH_CONNECTION:-}${SSH_TTY:-}" ] || [ "$target" = linux-arm64 ] ||
            { [ "$PLATFORM" = Linux ] && [ -z "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]; } ||
            { [ "$PLATFORM" = Darwin ] && ! launchctl print "gui/$(id -u)" >/dev/null 2>&1; }; then
            component=agent
            progress 'Headless session: Agent only.'
        fi
    fi
    DESKTOP="$BASE/desktop" PROFILE="$BASE/data/desktop" CLI="$BASE/bin/matoloop"
    LINK="$(dirname "$WRAPPER")/matoloop"
    check_path "$BASE"
    record="$DESKTOP/install.json"
    for path in "$BASE/bin" "$BASE/data" "$DESKTOP" "$PROFILE" "$CLI" "$record" "$PROFILE/.matoloop-profile"; do
        [ ! -L "$path" ] || fail "Unexpected symlink: $path"
    done
    desktop_mode= installed_revision= agent_present=false agent_legacy=false agent_mode= agent_origin= external=
    active_desktop_mode= active_agent_mode=
    launcher="$INSTALL_ROOT/bin/matoloop-agent"
    origin_pattern='https://([a-zA-Z0-9._-]+|\[[a-fA-F0-9:.]+\])(:[0-9]{1,5})?'
    if [ "$component" != agent ] && [ -f "$record" ]; then
        # Read only our canonical record, without requiring jq, Node or Python.
        installed_record=$(cat "$record")
        fields=$(sed -nE 's@^\{"component":"desktop","mode":"(auto|github|local|checkout)","revision":"([0-9a-f]{40})","build":([1-9][0-9]{0,8}),"instanceUrl":"('"$origin_pattern"')"(,"installedMode":"(auto|github|local)")?\}$@\1 \2 \3 \4 \8@p' "$record")
        [ -n "$fields" ] && [ "$(awk 'END {print NR}' "$record")" = 1 ] || fail 'Invalid desktop install.json.'
        read -r desktop_mode installed_revision installed_build installed_origin active_desktop_mode <<EOF
$fields
EOF
        active_desktop_mode=${active_desktop_mode:-$desktop_mode}
    fi
    if [ -n "$app_target" ]; then
        INSTANCE_URL=${installed_origin:-}
        [ "$app_origin" = "$INSTANCE_URL" ] && [ "$app_current" = "$installed_revision" ] &&
            [ "$app_mode" = "$desktop_mode" ] && [ "$app_mode" != checkout ] || fail 'Desktop installation changed.'
    fi
    if [ "$component" != desktop ]; then detect_agent; fi
    if [ "$component" != agent ] && [ -z "$desktop_mode" ] && [ "$action" != source ]; then detect_desktop; fi
    desktop_actions=install agent_actions=install
    if [ "$component" = agent ] || [ "$external" = 'DEB (system-managed)' ]; then desktop_actions=
    elif [ "$desktop_mode" = checkout ]; then desktop_actions=uninstall
    elif [ -n "$desktop_mode" ]; then desktop_actions='update uninstall'
    elif [ -n "$external" ]; then desktop_actions=adopt; fi
    if $agent_legacy; then agent_actions=adopt
    elif [ "$agent_mode" = checkout ]; then agent_actions=uninstall
    elif $agent_present; then agent_actions='update uninstall'; fi
    if [ "$action" = pair ]; then pair_agent; return; fi
    if $choose_action; then setup_menu; fi
    action=${action:-install}
    if [ "$action" = status ] || { [ "$action" = source ] && [ -z "$source_mode" ]; }; then
        show_components
        return 0
    fi
    if [ "$action" = pair ]; then return 0; fi
    [ "$(id -u)" -ne 0 ] || fail 'Run setup as a regular user.'
    if [ -z "$component" ] && [ "$action" != source ]; then
        set --
        case " $desktop_actions " in *" $action "*) set -- desktop:Desktop ;; esac
        case " $agent_actions " in *" $action "*) set -- "$@" 'agent:Agent (Headless)' ;; esac
        [ "$#" -gt 0 ] || fail 'No matching components. Check installation details.'
        if [ "$#" = 2 ]; then set -- 'all:Desktop + Agent' "$@"; fi
        case "$action" in install|update) set -- "$@" 'advanced:Advanced options' ;; esac
        if [ "$#" = 1 ]; then component=${1%%:*}; fi
        while [ -z "$component" ]; do
            choose 'Choose components:' "$@"
            if [ "$choice" != advanced ]; then component=$choice
            else
                choose 'Choose a source:' auto:Automatic 'github:GitHub package' 'local:Local build'
                source_mode=$choice
            fi
        done
    fi
    component=${component:-all}
    agent=false desktop=false
    if [ "$component" != desktop ] && { [ "$action" = install ] || $agent_present; }; then agent=true; fi
    if [ "$component" != agent ] && { [ "$action" = install ] || [ -n "$desktop_mode" ]; }; then desktop=true; fi
    if [ "$action" = adopt ]; then
        [ -z "$HOME_DIRECTORY" ] && [ "$source_mode" != checkout ] || fail 'Adoption preserves the workspace and requires an official target.'
        if [ "$component" = all ] && ! $agent_legacy; then agent=false; fi
        desktop=false
        if [ "$component" != agent ] && [ -n "$external" ]; then desktop=true; fi
    fi
    if $desktop && [ -n "$external" ]; then
        case "$external" in 'DEB (system-managed)') fail 'Desktop is managed by dpkg. Use the system package manager.' ;; esac
        [ "$action" = adopt ] || fail 'Existing Desktop detected. Quit it and use adopt --desktop.'
        [ ! -e "$DESKTOP" ] || fail 'Desktop directory already exists.'
        printf 'Backup: %s.before-matoloop\n' "$external"
    fi
    if $agent && $agent_legacy && [ "$action" != adopt ]; then fail 'Use adopt --agent to take over the existing installation first.'; fi
    if $agent && $agent_present && [ "$action" != adopt ]; then check_launcher; fi
    if $desktop && [ -n "$desktop_mode" ]; then INSTANCE_URL=${INSTANCE_URL:-$installed_origin}; fi
    if $agent && $agent_present; then
        INSTANCE_URL=${INSTANCE_URL:-$agent_origin}
        if [ "$action" = adopt ]; then
            [ "$agent_origin" = "$INSTANCE_URL" ] || fail 'Different Agent instance. Adopt the components separately.'
        fi
    fi
    if ! $agent && ! $desktop; then fail 'No matching managed installation.'; fi
    if [ "$action" != uninstall ] && [ "$source_mode" != checkout ]; then
        if { $agent && [ "$agent_mode" = checkout ]; } || { $desktop && [ "$desktop_mode" = checkout ]; }; then
            fail 'Use --from-source in the original checkout; development installs remain unmanaged.'
        fi
    fi
    if $purge && [ "$action" != uninstall ]; then fail 'Use --purge only with uninstall.'; fi
    if $desktop && [ "$action" != source ] && [ "$action" != update ]; then check_desktop; fi
    if [ -e "$CLI" ]; then grep -qx '# MatoLoop native setup and Agent launcher' "$CLI" || fail 'Unmanaged CLI.'; fi
    if $desktop && [ "$action" != uninstall ] && [ -z "$app_target" ] && [ ! -f "$INSTALL_ROOT/install.json" ] &&
        { [ -L "$WRAPPER" ] || [ -e "$WRAPPER" ]; } && [ "$(readlink "$WRAPPER" 2>/dev/null || :)" != "$CLI" ]; then
        fail "Command path is occupied: $WRAPPER"
    fi
    mac_link=
    if $desktop && [ "$PLATFORM" = Darwin ] && [ "$action" != source ] && [ -z "$app_target" ]; then
        mac_link="$HOME/Applications/MatoLoop.app"
        check_path "$HOME/Applications"
        if [ "$action" != uninstall ] && [ "$mac_link" != "$external" ] && ! mac_link_owned &&
            { [ -e "$mac_link" ] || [ -L "$mac_link" ]; }; then
            fail "Desktop link path is occupied: $mac_link"
        fi
    fi
    if [ "$action" != source ] && [ "$action" != uninstall ] && [ -z "$app_target" ]; then
        if $agent && $agent_present && [ "$INSTANCE_URL" != "$agent_origin" ]; then
            fail 'Agent belongs to another instance. Check the URL or update components separately.'
        fi
        if $yes && [ -z "$INSTANCE_URL" ]; then fail 'Specify --instance-url URL with --yes.'; fi
        if [ -z "$INSTANCE_URL" ]; then ask 'MatoLoop instance URL (https://host): '; INSTANCE_URL=${answer%/}; fi
        validate_instance
        if ! $yes; then
            printf '\nMatoLoop %s\nServer:   %s\n' "$action" "$INSTANCE_URL"
            if $desktop; then
                change=install
                if [ -n "$desktop_mode$external" ]; then change='update existing app'; fi
                printf 'Desktop:  %s (%s)\n' "$change" "$(source_label "${source_mode:-${desktop_mode:-auto}}")"
                if [ -n "$mac_link" ]; then printf 'Shortcut: ~/Applications/MatoLoop.app\n'; fi
            fi
            if $agent; then
                change=install
                if $agent_present; then change='update and restart'; fi
                printf 'Agent:    %s (%s)\n' "$change" "$(source_label "${source_mode:-${agent_mode:-auto}}")"
                if [ "$INSTALL_ROOT" != "$DEFAULT_ROOT" ]; then printf 'Location: %s\n' "$INSTALL_ROOT"; fi
                if [ -n "$HOME_DIRECTORY" ]; then printf 'Workspace: %s\n' "$HOME_DIRECTORY"; fi
            fi
            printf '\n'
            confirm 'Proceed?' || return 0
        fi
    elif [ "$action" = uninstall ] && ! $yes; then
        if $choose_action && $agent && ! $purge && confirm 'Remove local Agent data and pairing?'; then
            purge=true
        fi
        detail='keep data'
        if $purge; then detail='including managed data and credentials'; fi
        confirm "Uninstall MatoLoop ($component) - $detail?" || return 0
    fi
    mkdir -p "$BASE"
    update_phase=lock
    setup_lock
    trap 'exit 1' HUP INT TERM
    update_phase=target
    if [ "$action" = source ]; then set_source; return 0; fi
    if [ "$action" = uninstall ]; then
        if $agent; then
            set -- uninstall --yes
            if $purge; then set -- "$@" --purge; fi
            "$launcher" "$@"
        fi
        if $desktop; then
            if [ "$PLATFORM" = Darwin ]; then
                if mac_link_owned; then rm "$mac_link"; fi
            else
                entry="${XDG_CONFIG_HOME:-$HOME/.config}/autostart/matoloop-desktop.desktop"
                if [ -f "$entry" ] && [ ! -L "$entry" ] && printf '[Desktop Entry]\nType=Application\nName=MatoLoop\nExec="%s"\n' "$DESKTOP/MatoLoop.AppImage" | cmp -s - "$entry"; then rm "$entry"; fi
            fi
            rm -rf "$DESKTOP"
            if $purge && ! $choose_action && [ -f "$PROFILE/.matoloop-profile" ]; then rm -rf "$PROFILE"; fi
        fi
        if [ ! -f "$INSTALL_ROOT/install.json" ] && [ ! -f "$record" ]; then
            for link in "$LINK" "$WRAPPER"; do
                if [ "$(readlink "$link" 2>/dev/null || :)" = "$CLI" ]; then rm "$link"; fi
            done
            user_path remove || printf 'Check your shell profile for the MatoLoop CLI line.\n' >&2
            rm -f "$CLI"
        elif [ -f "$record" ]; then
            link_command "$WRAPPER"
        fi
        return 0
    fi
    grep -qx '# MatoLoop native setup and Agent launcher' "$RESOLVED_SCRIPT" || fail 'Save the setup script to a file before running it.'
    if [ "$source_mode" = checkout ]; then
        if [ ! -f "$ROOT/apps/matoloop-agent/pyproject.toml" ]; then ROOT=$(git rev-parse --show-toplevel); fi
        [ -f "$ROOT/scripts/install-matoloop-agent.sh" ] || fail 'Run --from-source in a MatoLoop checkout.'
        REVISION=$(git -C "$ROOT" rev-parse HEAD)
    elif $agent; then
        installation_target agent
        agent_target=$REVISION
    fi
    if $desktop; then
        if [ "$source_mode" != checkout ]; then installation_target desktop; fi
        if [ -n "$external" ]; then verify_desktop; fi
        [ -z "$app_target" ] || [ "$app_target" = "$REVISION" ] || fail 'Desktop update target changed.'
        if [ -z "$app_target" ] && [ "${installed_origin:-}" = "$INSTANCE_URL" ] &&
            up_to_date "$installed_revision" "$desktop_mode" "$active_desktop_mode"; then
            echo 'Desktop is up to date.'
            desktop=false
            mac_link=
        else
            if [ "$action" = update ]; then check_desktop; fi
            prepare_desktop
        fi
    fi
    if $agent; then
        REVISION=${agent_target:-}
        if [ "${agent_kind:-}" = package ] && [ -z "$HOME_DIRECTORY" ] &&
            up_to_date "$(agent_version)" "$agent_mode" "$active_agent_mode"; then
            echo 'Agent is up to date.'
            agent=false
        else
            set -- --instance-url "$INSTANCE_URL"
            export MATOLOOP_UNIFIED_SETUP=1
            if [ -n "$HOME_DIRECTORY" ]; then set -- "$@" --home "$HOME_DIRECTORY"; fi
            if [ "$source_mode" = checkout ]; then
                sh "$ROOT/scripts/install-matoloop-agent.sh" --from-source "$@"
            else
                MODE=${source_mode:-${agent_mode:-auto}}
                obtain agent tar.gz
                progress 'Verifying and installing the Agent...'
                if [ "$action" = adopt ]; then export MATOLOOP_ADOPT_AGENT=1; fi
                MATOLOOP_PACKAGE_SOURCE=$MODE BUILD_REVISION=$REVISION sh "$RESOLVED_SCRIPT" --agent-bootstrap --from-package "$ARCHIVE" "$@"
            fi
        fi
    fi
    if ! $agent && ! $desktop; then return 0; fi
    if [ -n "$app_target" ]; then
        update_phase=
        printf 'verified\n'
        read -r decision && [ "$decision" = activate ] || exit 1
        attempts=30
        while kill -0 "$app_pid" 2>/dev/null; do
            [ "$attempts" -gt 0 ] || fail 'Desktop is still running.'
            attempts=$((attempts-1))
            sleep 1
        done
        app_target=
    else setup_cli; fi
    if $desktop; then
        progress 'Installing MatoLoop Desktop...'
        check_desktop
        if [ ! -e "$PROFILE" ]; then mkdir -p "$PROFILE"; touch "$PROFILE/.matoloop-profile"; fi
        if [ -n "$external" ]; then
            check_path "$external"
            [ -n "$external_id" ] && [ "$(ls -di "$external" | awk '{print $1}')" = "$external_id" ] || fail 'Desktop changed during adoption.'
            if [ "$PLATFORM" = Darwin ]; then codesign --verify --deep --strict "$external"
            else [ "$(sha256sum < "$external")" = "$original_digest" ] || fail 'AppImage changed during adoption.'; fi
            saved_app="$external.before-matoloop"
            [ ! -e "$saved_app" ] && [ ! -L "$saved_app" ] || fail 'Desktop backup path is occupied.'
            mv "$external" "$saved_app"
        fi
        if [ -e "$DESKTOP" ]; then mv "$DESKTOP" "$STAGE/previous"; fi
        mv "$STAGE/desktop" "$DESKTOP"
        if [ "$PLATFORM" = Darwin ]; then
            if [ -n "$app_pid" ]; then /usr/bin/open "$DESKTOP/MatoLoop.app"; fi
        elif [ -n "$app_pid" ]; then
            unset MATOLOOP_AGENT_INSTALL_ROOT
            "$DESKTOP/MatoLoop.AppImage" </dev/null >/dev/null 2>&1 &
        else echo "$DESKTOP/MatoLoop.AppImage"; fi
    fi
    if [ -n "$mac_link" ]; then finish_mac_setup; fi
    if [ -z "$app_pid" ]; then
        user_path add || printf 'Add %s to PATH or run %s directly.\n' "$(dirname "$WRAPPER")" "$WRAPPER" >&2
        progress "Run 'matoloop-agent' to manage this installation."
    fi
}

if $SETUP; then
    STAGE= update_phase=state
    trap setup_cleanup EXIT
    setup "$@"
    exit 0
fi

if [ -f "$INSTALL_ROOT/venv/revision.txt" ] || { [ -x "$PYTHON" ] && [ -f "$MANAGER" ]; }; then
    frozen=false
    if [ -f "$INSTALL_ROOT/venv/revision.txt" ]; then frozen=true; else AGENT="$INSTALL_ROOT/venv/bin/matoloop-agent"; fi
    case "$INSTALLED:${1:-run}" in
        true:install|true:source|*:update|*:status|*:uninstall)
            if $frozen; then exec "$AGENT" __installer "$@"; fi
            exec "$PYTHON" "$MANAGER" "$@" ;;
        true:-h|true:--help)
            printf '%s\n' 'matoloop-agent opens setup. Use pair, status, install, update or uninstall.' 'Components: --agent | --desktop | --all'
            "$AGENT" --help
            if $frozen; then exec "$AGENT" __installer --help; fi
            printf '%s\n' 'native installation commands:' '  install [--home PATH] [--instance-url URL]' \
                '  update' '  status' '  uninstall [--purge] [--yes]'
            exit 0 ;;
        true:*) export MATOLOOP_AGENT_CONFIG="$INSTALL_ROOT/data/config.json"; exec "$AGENT" "$@" ;;
    esac
fi

case "${1:-install}" in
    install) [ "$#" -eq 0 ] || shift ;;
    update|status|uninstall) fail "MatoLoop Agent is not installed." ;;
    -h|--help)
        printf '%s\n' 'Usage: install-matoloop-agent.sh [--build | --from-source | --from-package ARCHIVE [--verify-only]] [--home PATH] [--instance-url URL]'
        exit 0
        ;;
    --*) ;;
    *) fail "unknown command: $1" ;;
esac

ARCHIVE=
if [ "${1:-}" = --from-package ]; then
    [ -f "${2:-}" ] || fail 'Expected a local Agent archive.'
    ARCHIVE=$2
    case "$ARCHIVE" in /*) ;; *) ARCHIVE="$PWD/$ARCHIVE" ;; esac
    shift 2
    ROOT=
    if [ "${1:-}" = --verify-only ]; then
        STAGE=$(mktemp -d "${TMPDIR:-/tmp}/matoloop-verify.XXXXXX")
        trap 'rm -rf "$STAGE"' EXIT
        REVISION=${BUILD_REVISION:-}
        stage_package
        "$STAGE/package/$RUNTIME" --help
        "$STAGE/package/$RUNTIME" __installer install --help
        exit 0
    fi
fi
case "$PLATFORM" in
    Linux) ;;
    Darwin) [ "$(uname -m)" = arm64 ] || fail "Native macOS installation requires Apple Silicon (arm64), without Rosetta." ;;
    *) fail "Native installation is not supported on this platform yet." ;;
esac
[ "$(id -u)" -ne 0 ] || fail "The native Agent must be installed as a regular user."
check_path "$INSTALL_ROOT"
[ "$INSTALL_ROOT" != / ] || fail "Unsafe managed installation root."
case "$HOME/" in
    "$INSTALL_ROOT/"*) fail "Unsafe managed installation root." ;;
esac
[ ! -e "$INSTALL_ROOT" ] || [ -d "$INSTALL_ROOT" ] || fail "The installation root is not a directory."
case "${1:-}" in
    --desktop-install)
        [ ! -e "$INSTALL_ROOT" ] || fail "An Agent installation already exists."
        DESKTOP_REVISION=$4
        [ -n "$DESKTOP_REVISION" ] || fail 'Missing backend revision.'
        ROOT=  # Never deploy the desktop development checkout.
        set -- --instance-url "$3"
        ;;
    --desktop-pair)
        [ -f "$INSTALL_ROOT/.managed-by-matoloop-agent" ] || fail "Installation marker missing."
        if [ -f "$INSTALL_ROOT/venv/revision.txt" ]; then
            exec "$AGENT" __installer desktop-pair "$3"
        fi
        # Older source installations may predate desktop-pair. Use the same
        # locked handler from the Desktop bundle with the Agent's interpreter.
        "$PYTHON" -I "$(dirname "$RESOLVED_SCRIPT")/matoloop-agent-installer.py" desktop-pair "$3"
        exit 0
        ;;
esac
occupied=false
if { [ -e "$WRAPPER" ] || [ -L "$WRAPPER" ]; } && [ "$(readlink "$WRAPPER" 2>/dev/null || :)" != "$BASE/bin/matoloop" ]; then occupied=true; fi
if [ ! -f "$INSTALL_ROOT/.managed-by-matoloop-agent" ] &&
    { $occupied || [ -e "$SERVICE" ] || [ -L "$SERVICE" ] ||
      [ -e "$LEGACY_SERVICE" ] || [ -L "$LEGACY_SERVICE" ]; }; then
    fail "An unmanaged MatoLoop Agent command or service already exists."
fi
if [ -d "$INSTALL_ROOT" ] && [ ! -f "$INSTALL_ROOT/.managed-by-matoloop-agent" ] &&
    [ -n "$(ls -A "$INSTALL_ROOT")" ]; then
    fail "The installation root is not empty and is not managed by MatoLoop."
fi
if [ ! -f "$ROOT/apps/matoloop-agent/pyproject.toml" ] || [ -z "$ROOT" ]; then
    INSTANCE_URL=
    HOME_DIRECTORY=
    while [ "$#" -gt 0 ]; do
        case "$1" in
            --instance-url) INSTANCE_URL=$2; shift 2 ;;
            --home) HOME_DIRECTORY=$2; shift 2 ;;
            *) fail "Unknown installation option: $1" ;;
        esac
    done
    if [ -z "$INSTANCE_URL" ]; then ask 'MatoLoop instance URL (https://host): '; INSTANCE_URL=$answer; fi
    INSTANCE_URL=${INSTANCE_URL%/}
    case "$INSTANCE_URL" in http://*|https://*) ;; *) fail 'A MatoLoop instance URL is required.' ;; esac
    STAGE=$(mktemp -d "${TMPDIR:-/tmp}/matoloop-package.XXXXXX")
    trap 'rm -rf "$STAGE"; if [ -n "$DESKTOP_REVISION" ] && [ "${MATOLOOP_DESKTOP_NONINTERACTIVE:-}" != 1 ]; then desktop_done; fi' EXIT
    MODE=${MATOLOOP_PACKAGE_SOURCE:-auto}
    REVISION=$DESKTOP_REVISION
    if [ -n "$ARCHIVE" ]; then REVISION=${BUILD_REVISION:-}; fi
    if [ -z "$REVISION" ] && [ -z "$ARCHIVE" ]; then
        installation_target agent
    fi
    stage_package
    if [ -n "$DESKTOP_REVISION" ]; then
        mkdir -p "$(dirname "$INSTALL_ROOT")"
        mkdir -m 700 "$INSTALL_ROOT"
    fi
    set -- __installer install --package "$STAGE/package" --instance-url "$INSTANCE_URL"
    [ -z "$HOME_DIRECTORY" ] || set -- "$@" --home "$HOME_DIRECTORY"
    if [ "${MATOLOOP_DESKTOP_NONINTERACTIVE:-}" = 1 ]; then
        if [ -n "$DESKTOP_REVISION" ] && [ -t 0 ]; then set -- "$@" --home "$HOME/mato-loop-agent/workspace"; else INPUT=/dev/null; fi
    fi
    prepare_installer_input
    "$STAGE/package/$RUNTIME" "$@"
    exit 0
fi
mkdir -p "$TOOLS_DIR/bin" "$TOOLS_DIR/python" "$INSTALL_ROOT/cache/uv"
chmod 700 "$INSTALL_ROOT" "$TOOLS_DIR"
: > "$INSTALL_ROOT/.managed-by-matoloop-agent"
chmod 600 "$INSTALL_ROOT/.managed-by-matoloop-agent"

MISSING_PACKAGES=
command -v curl >/dev/null 2>&1 || MISSING_PACKAGES=curl
if [ "$PLATFORM" = Darwin ]; then
    # /usr/bin/git is an installer shim until Apple's Command Line Tools exist.
    xcode-select -p >/dev/null 2>&1 && git --version >/dev/null 2>&1 ||
        fail "Git requires Apple's Command Line Tools. Run xcode-select --install, complete setup, then retry. Homebrew is not required."
fi
if ! command -v git >/dev/null 2>&1; then
    MISSING_PACKAGES="${MISSING_PACKAGES:+$MISSING_PACKAGES }git"
fi
if [ -n "$MISSING_PACKAGES" ]; then
    [ "$PLATFORM" != Darwin ] || fail "Required tools are missing: $MISSING_PACKAGES. Install them on PATH, then retry. Homebrew is not required."
    printf 'Missing system packages: %s\n' "$MISSING_PACKAGES"
    answer=n
    if [ -n "$INPUT" ]; then ask 'Install missing system dependencies? [Y/n] '; answer=${answer:-y}; fi
    case "$answer" in
        y|Y|yes|YES|Yes)
            command -v apt-get >/dev/null 2>&1 && command -v dpkg-query >/dev/null 2>&1 ||
                fail "Automatic system dependency installation requires Debian or Ubuntu."
            command -v sudo >/dev/null 2>&1 || fail "sudo is required to install system dependencies."
            [ ! -L "$INSTALL_ROOT/system-packages.txt" ] || fail "Invalid system package tracking file."
            sudo apt-get update
            # shellcheck disable=SC2086
            sudo apt-get install -y --no-install-recommends $MISSING_PACKAGES
            for package in $MISSING_PACKAGES; do
                printf '%s\n' "$package" >> "$INSTALL_ROOT/system-packages.txt"
            done
            chmod 600 "$INSTALL_ROOT/system-packages.txt"
            ;;
        *) fail "$MISSING_PACKAGES is required to bootstrap the private runtime." ;;
    esac
fi

if [ ! -x "$UV" ]; then
    printf 'Installing private uv %s...\n' "$UV_VERSION"
    private_uv "$TOOLS_DIR"
fi

export UV_CACHE_DIR="$INSTALL_ROOT/cache/uv"
export UV_PYTHON_INSTALL_DIR="$TOOLS_DIR/python"
export UV_PYTHON_INSTALL_BIN=0
export UV_MANAGED_PYTHON=1
"$UV" python install 3.13
BOOTSTRAP_PYTHON=$("$UV" python find 3.13)

prepare_installer_input
exec "$BOOTSTRAP_PYTHON" "$ROOT/scripts/matoloop-agent-installer.py" install --source "$ROOT" "$@"

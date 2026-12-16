#!/bin/bash

set -eo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

action="${1:-}"
shift || true

validate_session_id() {
  [[ ${1:-} =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$ ]]
}

validate_window_addr() {
  [[ ${1:-} =~ ^0x[0-9a-fA-F]{1,32}$ ]]
}

mise_wrapper() {
  [[ ! -L $1 ]] && head -c 4096 "$1" | grep -qaE 'mise (use|x) '
}

load_launch_settings() {
  CLAUDE_PERMISSION_MODE="default"
  AGY_SKIP_PERMISSIONS="false"
  local raw=""
  raw=$(python3 "$SCRIPT_DIR/sessions.py" launch-settings 2>/dev/null || true)
  if [[ -n $raw ]]; then
    if [[ $raw == *'"claudePermissionMode": "auto"'* ]]; then
      CLAUDE_PERMISSION_MODE="auto"
    fi
    if [[ $raw == *'"agySkipPermissions": true'* ]]; then
      AGY_SKIP_PERMISSIONS="true"
    fi
  fi
}

resolve_agent_command() {
  local provider="$1"
  local session_id="${2:-}"
  local agent=""
  local -a cmd=()

  load_launch_settings

  case "$provider" in
  codex)
    agent="codex"
    cmd=(codex)
    [[ -n $session_id ]] && cmd+=(resume "$session_id")
    ;;
  agy)
    agent="agy"
    cmd=(agy)
    [[ $AGY_SKIP_PERMISSIONS == "true" ]] && cmd+=(--dangerously-skip-permissions)
    [[ -n $session_id ]] && cmd+=(--conversation "$session_id")
    ;;
  claude)
    agent="claude"
    cmd=(claude)
    [[ $CLAUDE_PERMISSION_MODE == "auto" ]] && cmd+=(--permission-mode auto)
    [[ -n $session_id ]] && cmd+=(--resume "$session_id")
    ;;
  *)
    echo "Unsupported agent provider: $provider" >&2
    exit 1
    ;;
  esac

  if command -v omarchy-cmd-missing >/dev/null 2>&1 && omarchy-cmd-missing "$agent"; then
    omarchy-notification-send -u low "$agent is not installed" "Install it with: omarchy default agent $agent"
    exit 1
  fi

  local user_install="$HOME/.local/bin/$agent"
  if [[ -f $user_install && -x $user_install ]] &&
    ! mise_wrapper "$user_install" && ! MISE_OFFLINE=1 mise which "$agent" &>/dev/null; then
    for i in "${!cmd[@]}"; do
      if [[ ${cmd[i]} == "$agent" ]]; then
        cmd[i]="$user_install"
        break
      fi
    done
  fi

  if [[ $agent == "claude" || $agent == "codex" ]]; then
    local home_env="CLAUDE_CONFIG_DIR"
    local account_pin="OMARCHY_AGENT_CLAUDE_HOME"
    if [[ $agent == "codex" ]]; then
      home_env="CODEX_HOME"
      account_pin="OMARCHY_AGENT_CODEX_HOME"
    fi
    if [[ -v $account_pin && ${!home_env:-} == "${!account_pin}" ]]; then
      unset "$home_env"
    fi
    unset "$account_pin"
    if [[ -z ${!home_env:-} ]] && command -v omarchy-agent-account-home >/dev/null 2>&1; then
      local home
      home=$(omarchy-agent-account-home "$agent" 2>/dev/null || true)
      local -a account_env=(env -u "$home_env" "$account_pin=$home")
      [[ -n $home ]] && account_env+=("$home_env=$home")
      cmd=("${account_env[@]}" "${cmd[@]}")
    fi
  fi

  RESOLVED_CMD=("${cmd[@]}")
}

cd_workspace() {
  local target="${1:-}"
  if [[ -n $target && -d $target ]]; then
    cd "$target"
  elif [[ -d $HOME/Work ]]; then
    cd "$HOME/Work"
  else
    cd "$HOME"
  fi
}

case "$action" in
focus)
  addr="${1:-}"
  validate_window_addr "$addr" || { echo "Invalid Hyprland window address" >&2; exit 1; }
  if ! python3 "$SCRIPT_DIR/sessions.py" focus --address "$addr" >/dev/null; then
    if command -v omarchy-notification-send >/dev/null 2>&1; then
      omarchy-notification-send -u low "Session window not found" "The window may have been closed. Try Resume instead."
    fi
    exit 1
  fi
  ;;
resume)
  provider="${1:-}"
  session_id="${2:-}"
  workspace="${3:-}"
  validate_session_id "$session_id" || { echo "Invalid session id" >&2; exit 1; }
  cd_workspace "$workspace"
  resolve_agent_command "$provider" "$session_id"
  exec omarchy-launch-tui --app-id=org.omarchy.agent "${RESOLVED_CMD[@]}"
  ;;
new)
  provider="${1:-}"
  workspace="${2:-}"
  if [[ $workspace != /* ]] || ! cd -- "$workspace"; then
    omarchy-notification-send -u low "Workspace unavailable" "Choose an existing folder and try again." || true
    exit 1
  fi
  resolve_agent_command "$provider" ""
  exec omarchy-launch-tui --app-id=org.omarchy.agent "${RESOLVED_CMD[@]}"
  ;;
copy)
  session_id="${1:-}"
  validate_session_id "$session_id" || { echo "Invalid session id" >&2; exit 1; }
  if ! command -v wl-copy >/dev/null 2>&1; then
    echo "wl-copy is not installed" >&2
    exit 1
  fi
  printf '%s' "$session_id" | wl-copy
  if command -v omarchy-notification-send >/dev/null 2>&1; then
    omarchy-notification-send -u low "Session ID copied" "$session_id"
  fi
  ;;
*)
  echo "Usage: launch-session.sh <focus|resume|new|copy> ..." >&2
  exit 1
  ;;
esac

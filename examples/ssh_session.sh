#!/usr/bin/env bash
# Optional client-side OpenSSH multiplexing shared by the Bash helpers.

RGPU_SSH_ARGS=()
RGPU_SSH_SESSION_OWNER=0

rgpu_ssh_configure() {
  RGPU_SSH_ARGS=()
  if [[ -n "${RGPU_SSH_CONTROL_PATH:-}" ]]; then
    RGPU_SSH_ARGS=(-S "$RGPU_SSH_CONTROL_PATH")
  fi
}

rgpu_ssh() {
  local ssh_bin="${SSH:-${RGPU_SSH:-ssh}}"
  if (( ${#RGPU_SSH_ARGS[@]} )); then
    "$ssh_bin" "${RGPU_SSH_ARGS[@]}" "$@"
  else
    "$ssh_bin" "$@"
  fi
}

rgpu_ssh_session_start() {
  local host="$1"
  local ssh_bin="${SSH:-${RGPU_SSH:-ssh}}"
  local platform="$(uname -s 2>/dev/null || true)"
  rgpu_ssh_configure

  # Native Linux clients can reuse one authenticated connection. Git Bash on
  # Windows deliberately keeps its normal OpenSSH path.
  [[ "$platform" == Linux* ]] || return 0
  [[ -z "${RGPU_SSH:-}" ]] || return 0
  [[ -z "${RGPU_SSH_CONTROL_PATH:-}" ]] || return 0

  local temp_root="${XDG_RUNTIME_DIR:-${TMPDIR:-/tmp}}"
  local control_dir
  control_dir="$(mktemp -d "${temp_root%/}/rgpu-ssh.XXXXXX")" || {
    echo "note: cannot create SSH control socket directory; using separate SSH connections" >&2
    return 0
  }
  chmod 700 "$control_dir" 2>/dev/null || true

  local socket_path="$control_dir/c"
  if (( ${#socket_path} >= 100 )); then
    rmdir -- "$control_dir" 2>/dev/null || true
    echo "note: SSH control socket path is too long; using separate SSH connections" >&2
    return 0
  fi

  if ! "$ssh_bin" -M -N -f -S "$socket_path" \
    -o BatchMode=yes -o ConnectTimeout=10 "$host"; then
    rmdir -- "$control_dir" 2>/dev/null || true
    echo "ERROR: cannot open SSH control connection to $host" >&2
    return 1
  fi

  export RGPU_SSH_CONTROL_PATH="$socket_path"
  RGPU_SSH_CONTROL_DIR="$control_dir"
  RGPU_SSH_CONTROL_HOST="$host"
  RGPU_SSH_SESSION_OWNER=1
  rgpu_ssh_configure
}

rgpu_ssh_session_stop() {
  [[ "$RGPU_SSH_SESSION_OWNER" == 1 ]] || return 0
  local ssh_bin="${SSH:-${RGPU_SSH:-ssh}}"
  "$ssh_bin" -S "$RGPU_SSH_CONTROL_PATH" -O exit "$RGPU_SSH_CONTROL_HOST" \
    >/dev/null 2>&1 || true
  rmdir -- "$RGPU_SSH_CONTROL_DIR" 2>/dev/null || true
  unset RGPU_SSH_CONTROL_PATH RGPU_SSH_CONTROL_DIR RGPU_SSH_CONTROL_HOST
  RGPU_SSH_SESSION_OWNER=0
  rgpu_ssh_configure
}

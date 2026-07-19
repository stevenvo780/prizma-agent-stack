#!/usr/bin/env bash
set -euo pipefail

verify_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
stack_root="$(cd "$verify_dir/.." && pwd)"
cd "$stack_root"

usage() {
  echo "usage: scripts/verify.sh [--docker]" >&2
}

run_docker=0
if [[ ${1:-} == "--docker" ]]; then
  run_docker=1
  shift
fi
if [[ $# -ne 0 ]]; then
  usage
  exit 2
fi

if [[ -n ${PRIZMA_VERIFY_PYTHON:-} ]]; then
  python_bin=$PRIZMA_VERIFY_PYTHON
elif [[ -x "$stack_root/.venv/bin/python" ]]; then
  python_bin="$stack_root/.venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
  python_bin=python3
else
  echo "scripts/verify.sh: Python 3 is required" >&2
  exit 2
fi

"$python_bin" -m compileall -q src ops
"$python_bin" -m pytest -q -p no:cacheprovider
npm --prefix vercel test
npm --prefix vercel run check
"$python_bin" -m build

if [[ $run_docker -eq 1 ]]; then
  verify_state_root="$(mktemp -d -t prizma-stack-verify.XXXXXX)"
  verify_token="${verify_state_root##*.}"
  verify_instance="$(printf '%s' "$verify_state_root/stack" | sha256sum | cut -c1-16)"
  verify_base_id="$(printf '%s' "$verify_state_root/agents" | sha256sum | cut -c1-16)"
  cleanup_stack() {
    PRIZMA_STACK_STATE_DIR="$verify_state_root/stack" \
      AGENTCTL_BASE_DIR="$verify_state_root/agents" \
      ops/prizma-stack down >/dev/null 2>&1 || true
    while IFS= read -r container_id; do
      [[ -n "$container_id" ]] && docker rm -f "$container_id" >/dev/null 2>&1 || true
    done < <(docker ps -aq \
      --filter "label=io.prizma.stack=agent-stack" \
      --filter "label=io.prizma.base-id=$verify_base_id" 2>/dev/null || true)
    if [[ "$(docker inspect --format '{{ index .Config.Labels "io.prizma.instance" }}' prizma-stack-clawbus 2>/dev/null || true)" == "$verify_instance" ]]; then
      docker rm -f prizma-stack-clawbus >/dev/null 2>&1 || true
    fi
    if [[ "$(docker network inspect --format '{{ index .Labels "io.prizma.instance" }}' prizma-stack-bus 2>/dev/null || true)" == "$verify_instance" ]]; then
      docker network rm prizma-stack-bus >/dev/null 2>&1 || true
    fi
    if [[ "$(docker image inspect --format '{{ index .Config.Labels "io.prizma.instance" }}' prizma-agent-stack-runtime:local 2>/dev/null || true)" == "$verify_instance" ]]; then
      docker image rm prizma-agent-stack-runtime:local >/dev/null 2>&1 || true
    fi
    if [[ "$(docker image inspect --format '{{ index .Config.Labels "io.prizma.verify" }}' prizma-agent-stack-demo:verify 2>/dev/null || true)" == "$verify_token" ]]; then
      docker image rm prizma-agent-stack-demo:verify >/dev/null 2>&1 || true
    fi
    [[ ! -d "$verify_state_root" ]] || rm -r "$verify_state_root"
  }
  trap cleanup_stack EXIT

  docker build \
    -f docker/demo-agent.Dockerfile \
    --label "io.prizma.verify=$verify_token" \
    -t prizma-agent-stack-demo:verify \
    .
  "$python_bin" -m prizma_agent_stack.docker_smoke \
    --image prizma-agent-stack-demo:verify

  PRIZMA_STACK_STATE_DIR="$verify_state_root/stack" \
    AGENTCTL_BASE_DIR="$verify_state_root/agents" \
    ops/prizma-stack apply
  PRIZMA_STACK_STATE_DIR="$verify_state_root/stack" \
    AGENTCTL_BASE_DIR="$verify_state_root/agents" \
    ops/prizma-stack doctor
  cleanup_stack
  trap - EXIT
fi

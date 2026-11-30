#!/usr/bin/env bash
set -euo pipefail

if [ -z "${ISSUE:-}" ] && [ -n "${GITHUB_EVENT_PATH:-}" ]; then
  ISSUE=$(jq -r '.issue.number // .number // .issue.index // empty' "$GITHUB_EVENT_PATH")
fi
: "${ISSUE:?could not determine issue number}"
export ISSUE
export PATH="$PWD/.forgejo:$PATH"
chmod +x .forgejo/forge

git config user.name  "agent"
git config user.email "christian+forgejoagent@theune.cc"

if [ "${MODEL_CHOICE:-}" = "qwen" ] || forge issue | grep -qE '^labels:.*\bqwen\b'; then
  MODEL="local/qwen3.8-27b"
  PI_AUTH=(--api-key "${LOCAL_LLM_KEY:-none}")
else
  MODEL="anthropic/claude-sonnet-5-5"
  PI_AUTH=()
fi

pi --no-session --model "$MODEL" "${PI_AUTH[@]}" @.forgejo/agent-protocol.md \
  "Your issue is #$ISSUE. This run was triggered by: ${EVENT:-unknown}. Begin with: forge issue" \
  2>&1 | tee /tmp/agent.log

# Safety net: the run must end with an open PR for this issue.
if ! forge pr-url >/dev/null; then
  forge comment "The agent run ended without opening a PR. See the job log."
  exit 1
fi

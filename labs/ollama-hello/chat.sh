#!/usr/bin/env bash
# chat.sh — talk to the daemon's API directly, so you can see the request path
# from Chapter 1 (CLI/client → daemon → scheduler → runner) without the CLI.
#
# Usage:  ./chat.sh "your prompt here"
#         MODEL=llama3.2 ./chat.sh "hi"          # override the model
#         STREAM=false ./chat.sh "hi"            # one response object instead of a stream
#
# This is intentionally just `curl` against http://localhost:11434 — the exact
# endpoint `ollama run` POSTs to (api/client.go → server/routes.go:GenerateHandler).

set -euo pipefail

HOST="${OLLAMA_HOST:-http://localhost:11434}"
MODEL="${MODEL:-ollama-hello}"
STREAM="${STREAM:-true}"
PROMPT="${1:-say hi in three words}"

echo "→ POST ${HOST}/api/generate  (model=${MODEL}, stream=${STREAM})" >&2

# -N keeps curl unbuffered so you SEE the NDJSON stream arrive one line per token
# (Chapter 4: each line is one CompletionResponse mapped to a GenerateResponse).
curl -sN "${HOST}/api/generate" -d "$(cat <<JSON
{ "model": "${MODEL}", "prompt": $(printf '%s' "$PROMPT" | python3 -c 'import json,sys;print(json.dumps(sys.stdin.read()))'), "stream": ${STREAM} }
JSON
)"
echo

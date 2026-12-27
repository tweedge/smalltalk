#!/bin/bash
set -uo pipefail
BIN=/home/tweedge/llama120/build/bin/llama-server
NODES="${1:-7}"
OUT=/home/tweedge/campaign/results/AD-debug-n$NODES
MODEL=/home/tweedge/models/LFM3-1.7B-QAD-Q4_0-embQ5_K.gguf
DRAFT=/home/tweedge/campaign/p204/LFM3-1.7B-DFlash2-Q4_0-headQ4_0.gguf
restore() {
  pkill -f "llama-server.*--port 8081" 2>/dev/null || true
  sleep 2
  sudo -n systemctl start smalltalk-llm || true
  for i in $(seq 1 120); do curl -sf --max-time 3 http://127.0.0.1:8080/health >/dev/null && break; sleep 1; done
  for i in $(seq 1 120); do journalctl -u smalltalk-llm --no-pager --since "3 min ago" | grep -qE "self-test (PASSED|FAILED)" && break; sleep 1; done
  journalctl -u smalltalk-llm --no-pager --since "3 min ago" | grep -E "self-test (PASSED|FAILED)" | tail -1
  systemctl is-active smalltalk-llm smalltalk-stt smalltalk-tts
  curl -sf --max-time 3 http://127.0.0.1:8080/health >/dev/null && echo HEALTHY || echo DOWN
}
trap restore EXIT
sudo -n systemctl stop smalltalk-llm; sleep 2
mkdir -p "$OUT"
"$BIN" -m "$MODEL" -ngl 99 -c 16384 -np 1 -t 6 -fa on -b 1024 -ub 256 \
  -ctk f16 -ctv f16 --host 127.0.0.1 --port 8081 --alias LFM3-1.7B-QAD-Q4_0 \
  --jinja --cache-reuse 256 --metrics --prio 2 -lv 5 \
  --reasoning-budget 160 --reasoning-budget-message "[budget reached — answer briefly in spoken form]" \
  -md "$DRAFT" --spec-type draft-dflash2,ngram-mod --spec-draft-n-max 7 --spec-draft-n-min 0 \
  --spec-ngram-mod-n-max 7 --spec-ngram-mod-n-match 8 --spec-draft-tree-nodes "$NODES" > "$OUT/server.log" 2>&1 &
PID=$!
for i in $(seq 1 180); do curl -sf http://127.0.0.1:8081/health >/dev/null && break; kill -0 $PID 2>/dev/null || break; sleep 1; done
kill -0 $PID 2>/dev/null || { echo "server died at load"; tail -40 "$OUT/server.log"; exit 1; }
timeout 60 curl -s -X POST http://127.0.0.1:8081/v1/chat/completions -H "Content-Type: application/json" \
  -d "{\"model\":\"LFM3-1.7B-QAD-Q4_0\",\"messages\":[{\"role\":\"user\",\"content\":\"Say hello in one short sentence.\"}],\"max_tokens\":48,\"temperature\":0.0}" > "$OUT/resp.json"
echo "curl rc=$? size=$(wc -c < "$OUT/resp.json")"
if kill -0 $PID 2>/dev/null; then echo "server alive"; gdb -p $PID -batch -ex "thread apply all bt 8" 2>/dev/null | head -80; else echo "server dead"; fi
tail -60 "$OUT/server.log"
kill $PID 2>/dev/null || true; wait $PID 2>/dev/null || true

#!/bin/bash
# usage: tree_det.sh <tag> <bin> <nodes> <out>
set -uo pipefail
TAG="${1:?}"; BIN="${2:?}"; NODES="${3:-0}"; OUT="${4:?}"
MODEL=/home/tweedge/models/LFM3-1.7B-QAD-Q4_0-embQ5_K.gguf
DRAFT=/home/tweedge/campaign/p204/LFM3-1.7B-DFlash2-Q4_0-headQ4_0.gguf
mkdir -p "$(dirname "$OUT")"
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
TREE=""
[ "$NODES" != "0" ] && TREE="--spec-draft-tree-nodes $NODES"
"$BIN" -m "$MODEL" -ngl 99 -c 16384 -np 1 -t 6 -fa on -b 1024 -ub 256 \
  -ctk f16 -ctv f16 --host 127.0.0.1 --port 8081 --alias LFM3-1.7B-QAD-Q4_0 \
  --jinja --cache-reuse 256 --metrics --prio 2 \
  --reasoning-budget 160 --reasoning-budget-message "[budget reached — answer briefly in spoken form]" \
  -md "$DRAFT" --spec-type draft-dflash2,ngram-mod --spec-draft-n-max 7 --spec-draft-n-min 0 \
  --spec-ngram-mod-n-max 7 --spec-ngram-mod-n-match 8 $TREE > "${OUT}.server.log" 2>&1 &
PID=$!
for i in $(seq 1 180); do curl -sf http://127.0.0.1:8081/health >/dev/null && break; kill -0 $PID 2>/dev/null || break; sleep 1; done
kill -0 $PID 2>/dev/null || { echo "server died"; tail -20 "${OUT}.server.log"; exit 1; }
python3 /home/tweedge/campaign/det_battery.py http://127.0.0.1:8081 "$OUT" > "${OUT}.out"
kill $PID 2>/dev/null || true; wait $PID 2>/dev/null || true

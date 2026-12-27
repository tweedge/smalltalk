#!/bin/bash
# usage: tree_battery.sh <label> <bin> <nodes> <reps>
set -uo pipefail
LABEL="${1:?}"; BIN="${2:?}"; NODES="${3:-0}"; REPS="${4:-1}"
OUT=/home/tweedge/campaign/results/AD-battery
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
TREE=""
[ "$NODES" != "0" ] && TREE="--spec-draft-tree-nodes $NODES"
export LLAMA_BIN="$BIN" OUT_DIR="$OUT" KV_TYPE=f16 BATTERY=/home/tweedge/bench-v120/ha_real_battery.json THREADS=6 CTX=16384 PORT=8081 RAISE_NICE=0
bash /home/tweedge/bench-v120/profile_battery.sh "$MODEL" LFM3-1.7B-QAD-Q4_0 "$LABEL" "$REPS" -- --reasoning-budget 160 --reasoning-budget-message "[budget reached — answer briefly in spoken form]" -md "$DRAFT" --spec-type draft-dflash2,ngram-mod --spec-draft-n-max 7 --spec-draft-n-min 0 --spec-ngram-mod-n-max 7 --spec-ngram-mod-n-match 8 --prio 2 $TREE

#!/bin/bash
# smalltalk LLM service (native): configure + launch llama-server, self-test, serve.
# One shipped model: LFM3-1.7B QAD-Q4_0 with a derived Q5_K tied embedding
# (token_embd.weight re-quantized from Q6_K at bootstrap) + LiquidAI's
# DFlash2-Q4_0 drafter with a derived draft-only Q4_0 output head, with
# draft-dflash2,ngram-mod speculative decoding. There is no profile switch;
# environment overrides remain a tuning knob but the stack itself is fixed.
set -uo pipefail

log() { echo "[smalltalk-llm] $*"; }

# ---- configuration (env) ----------------------------------------------------
PORT="${PORT:-8080}"
HOST="${HOST:-0.0.0.0}"
SPEC="${SPEC:-auto}"              # auto|on|off
THREADS="${THREADS:-$(nproc)}"
N_BATCH="${N_BATCH:-1024}"        # logical batch (prefill chunk)
UBATCH="${UBATCH:-256}"           # physical batch — bounds CUDA workspace peak
KV_TYPE="${KV_TYPE:-f16}"         # KV cache type (f16 = ~0.5GiB @32k, q8_0 = ~0.25GiB)
CACHE_REUSE="${CACHE_REUSE:-256}"
PRIO="${PRIO:-2}"                  # 2 = high (prio sweep: all levels equal on this box)
LOG_REQUESTS="${LOG_REQUESTS:-off}"      # on = log chat requests for battery sampling
LOG_DIR="${LOG_DIR:-/var/lib/smalltalk/llm-logs}"
LOG_MAX_MB="${LOG_MAX_MB:-50}"
API_KEY="${API_KEY:-}"
API_KEY_FILE="${API_KEY_FILE:-}"
SELF_TEST="${SELF_TEST:-on}"
SELF_TEST_STRICT="${SELF_TEST_STRICT:-off}"
EXTRA_ARGS="${EXTRA_ARGS:-}"
SLOT_SAVE_PATH="${SLOT_SAVE_PATH:-}"
LLAMA_BIN="${LLAMA_BIN:-/opt/smalltalk/llama.cpp/bin/llama-server}"
SELFTEST="${SELFTEST:-/opt/smalltalk/services/2-llm-llama.cpp-smalltalk-managed/selftest.py}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LOG_PROXY="${LOG_PROXY:-${HERE}/llm_log_proxy.py}"
PYTHON="${PYTHON:-python3}"
# required wrap-up, injected before the end-of-thinking tag when the reasoning
# budget force-closes thinking (llama-server --reasoning-budget-message); a
# bare mid-thought cut otherwise dumps the ragged draft tail into the reply
REASONING_BUDGET_MESSAGE="${REASONING_BUDGET_MESSAGE:-[budget reached — answer briefly in spoken form]}"

# ---- model (single shipped configuration) -----------------------------------
# LFM3-1.7B is Liquid's tri-hybrid text model (24 layers: 13 gated short
# convolutions, 5 sliding-window + 6 global attention), reasoning-on by default.
# QAD-Q4_0 is LiquidAI's official quant-aware 4-bit build and measured best on
# the frozen battery among QAD-Q4_0/Q4_K_M/Q5_K_M/Q6_K/Q8_0; F16 does not fit
# with STT+TTS resident. Speculation is draft-dflash2 + ngram-mod:
#   * draft-dflash2 uses LiquidAI's official LFM3-1.7B-DFlash2-Q4_0 drafter
#     (LiquidAI/LFM3-1.7B-DFlash2-GGUF). It drafts a 16-token block at once and
#     accepts ~3.3-3.5 tokens per verify step on the representative battery
#     (~2.4 for the older community DSpark-Q8_0 drafter), and its n_max also
#     widens the LFM3 recurrent rollback snapshot window (n_rs_seq = n_max).
#     The shipped GGUF is derived at bootstrap from the official file by
#     appending a draft-only Q4_0 output head (spliced from a Q4_0 copy of the
#     target's tied embedding): the official file has no output.weight and
#     borrows the target's Q5_K head, which is the draft pass's largest matmul
#     (Q4_0 is ~0.6 ms/draft faster; acceptance within noise, outputs unchanged in quality/rule checks).
# KV_TYPE=f16: the verify step's 8-column attention dequantizes a q8_0 KV
# cache to F16 on every call (~0.9-1.3 ms/step, P2-03 verify_bench), more than
# the ~125 MB extra RAM costs on the phase-2 relaxed-memory budget. Paired
# with the draft-only Q4_0 head it moves the representative battery ~+3.2%
# (+4.1% weighted, -6.2% per verify step) over q8_0 KV + stock DFlash2-Q4_0.
#   * ngram-mod carries HA's templated tool-JSON/phrasing where the drafter
#     drifts, and is quality-neutral.
# SPEC_N_MAX=7: with draft-dflash2, n_max 7 is the measured optimum on the
# representative battery (6/7 ~109-120 tok/s vs n_max 8 ~93; n_max 9/11 slower),
# and the ngram block size 7 paired with it measured better than 4-6. The
# ngram-mod n_min default (48) means only complete 7-token n-gram chains draft.
# SPEC_NGRAM_MATCH=8: ngram-mod's default 24-token hash key rarely matches on
# short HA turns; an 8-token key is the measured optimum on this battery
# (7-8 flat, 3-6 and 10+ regress; bench/results/ha_Q-* and ha_W-*).
# REASONING_BUDGET=160 keeps the thinking pass inside the battery's answer
# budget — LFM3 always thinks first, and a budget at or above the caller's
# max_tokens truncates the answer instead of landing the wrap-up. The LFM3
# short-conv/recurrent state makes llama.cpp disable mid-prompt --cache-reuse
# ("not supported by this context"); plain LCP prefix reuse still works, which
# is what the HA warm path relies on (measured: a follow-up turn reused 749 of
# 1008 prompt tokens, 238 ms prefill).
# Explicit env overrides (MODEL_PATH, DRAFT_PATH, CTX, etc.) still win.
# The shipped target is derived at bootstrap from the pinned upstream
# LFM3-1.7B-QAD-Q4_0.gguf by requantizing only the tied token_embd.weight
# (Q6_K -> Q5_K; all other tensors byte-identical). The API alias stays
# LFM3-1.7B-QAD-Q4_0 so Home Assistant and clients are unaffected.
M=/var/lib/smalltalk/models
MODEL_PATH="${MODEL_PATH:-$M/LFM3-1.7B-QAD-Q4_0-embQ5_K.gguf}"
DRAFT_PATH="${DRAFT_PATH:-$M/LFM3-1.7B-DFlash2-Q4_0-headQ4_0.gguf}"
CTX="${CTX:-16384}"
REASONING_BUDGET="${REASONING_BUDGET:-160}"
SPEC_TYPE="${SPEC_TYPE:-draft-dflash2,ngram-mod}"
SPEC_N_MAX="${SPEC_N_MAX:-7}"
SPEC_NGRAM_MATCH="${SPEC_NGRAM_MATCH:-8}"
SPEC_EXTRA="${SPEC_EXTRA:-}"
ALIAS="${ALIAS:-LFM3-1.7B-QAD-Q4_0}"

if [ ! -x "$LLAMA_BIN" ]; then
    log "ERROR: llama-server not found: $LLAMA_BIN"; exit 1
fi
if [ ! -f "$MODEL_PATH" ]; then
    log "ERROR: model not found: $MODEL_PATH"; exit 1
fi

if [ -n "$API_KEY_FILE" ] && [ -f "$API_KEY_FILE" ]; then
    API_KEY="$(cat "$API_KEY_FILE")"
fi

LLAMA_HOST="$HOST"
LLAMA_PORT="$PORT"
if [ "$LOG_REQUESTS" = "on" ]; then
    if ! [ "$PORT" -gt 1 ] || [ "$PORT" -gt 65000 ]; then
        log "ERROR: cannot pick an internal llama-server port next to PORT=$PORT"; exit 1
    fi
    LLAMA_HOST="127.0.0.1"
    LLAMA_PORT=$((PORT + 1))
    if [ ! -f "$LOG_PROXY" ]; then
        log "ERROR: LOG_REQUESTS=on but log proxy not found: $LOG_PROXY"; exit 1
    fi
    mkdir -p "$LOG_DIR" 2>/dev/null || true
fi

# ---- assemble llama-server command -----------------------------------------
CMD=("$LLAMA_BIN"
    -m "$MODEL_PATH"
    -ngl 99
    -c "$CTX"
    -np 1                     # single slot: required for LFM2 short-conv state (issue #29002)
    -t "$THREADS"
    -fa on
    -b "$N_BATCH"
    -ub "$UBATCH"
    -ctk "$KV_TYPE"
    -ctv "$KV_TYPE"
    --host "$LLAMA_HOST"
    --port "$LLAMA_PORT"
    --alias "$ALIAS"
    --jinja                   # chat template + tool calling
    --cache-reuse "$CACHE_REUSE"
    --metrics
)

# Speculative decoding comes in two shapes:
#   * draft-model modes (draft-dflash2, draft-dflash, ...) need -md DRAFT_PATH
#   * drafter-free modes (ngram-mod, ngram-cache) run without any draft file
# The shipped configuration comma-combines both: draft-dflash2 (LFM3 DFlash2
# drafter) + ngram-mod. --spec-draft-n-max applies to the draft path; the
# ngram block size is passed as --spec-ngram-mod-n-max from SPEC_N_MAX below.
case "${SPEC_TYPE:-draft-dflash2}" in
    *draft-*) SPEC_NEEDS_DRAFT=1 ;;   # draft-dflash2 / draft-dspark / draft-...
    *)        SPEC_NEEDS_DRAFT=0 ;;   # ngram-mod / ngram-cache (drafter-free)
esac
USE_SPEC=0
case "$SPEC" in
    on)  USE_SPEC=1 ;;
    off) USE_SPEC=0 ;;
    auto)
        if [ "$SPEC_NEEDS_DRAFT" = "1" ] && [ -n "$DRAFT_PATH" ] && [ -f "$DRAFT_PATH" ]; then
            USE_SPEC=1
        elif [ "$SPEC_NEEDS_DRAFT" = "0" ] && [ -n "$SPEC_TYPE" ]; then
            USE_SPEC=1
        else
            USE_SPEC=0
        fi ;;
esac
if [ "$USE_SPEC" = "1" ]; then
    if [ "$SPEC_NEEDS_DRAFT" = "1" ]; then
        if [ ! -f "$DRAFT_PATH" ]; then
            log "ERROR: SPEC=$SPEC but draft not found: $DRAFT_PATH"; exit 1
        fi
        CMD+=(-md "$DRAFT_PATH"
              --spec-type "${SPEC_TYPE:-draft-dflash2}"
              --spec-draft-n-max "${SPEC_N_MAX:-7}"
              --spec-draft-n-min 0)
        # comma-combined ngram-mod path shares SPEC_N_MAX as its block size
        case "${SPEC_TYPE:-}" in
            *ngram-mod*)
                CMD+=(--spec-ngram-mod-n-max "$SPEC_N_MAX")
                if [ -n "${SPEC_NGRAM_MATCH:-}" ]; then
                    CMD+=(--spec-ngram-mod-n-match "$SPEC_NGRAM_MATCH")
                fi
                ;;
        esac
    else
        CMD+=(--spec-type "${SPEC_TYPE}")
        if [ -n "${SPEC_N_MAX:-}" ]; then
            CMD+=(--spec-ngram-mod-n-max "$SPEC_N_MAX")
        fi
        case "${SPEC_TYPE:-}" in
            *ngram-mod*)
                if [ -n "${SPEC_NGRAM_MATCH:-}" ]; then
                    CMD+=(--spec-ngram-mod-n-match "$SPEC_NGRAM_MATCH")
                fi
                ;;
        esac
    fi
    if [ -n "${SPEC_EXTRA:-}" ]; then
        # shellcheck disable=SC2206
        SPEC_EXTRA_ARR=($SPEC_EXTRA)
        CMD+=("${SPEC_EXTRA_ARR[@]}")
    fi
    log "speculative decoding: ON (type: ${SPEC_TYPE:-draft-dflash2}${DRAFT_PATH:+, draft: $DRAFT_PATH})"
else
    log "speculative decoding: OFF"
fi

if [ -n "$REASONING_BUDGET" ]; then
    case "$REASONING_BUDGET" in
        off) CMD+=(-rea off) ;;
        auto) CMD+=(-rea auto) ;;
        on) CMD+=(-rea on) ;;
        *)
            CMD+=(--reasoning-budget "$REASONING_BUDGET")
            if [ "$REASONING_BUDGET" -gt 0 ] 2>/dev/null; then
                CMD+=(--reasoning-budget-message "$REASONING_BUDGET_MESSAGE")
            fi
            ;;
    esac
fi

if [ -n "${TEMPLATE_FILE:-}" ]; then
    if [ -f "$TEMPLATE_FILE" ]; then
        CMD+=(--chat-template-file "$TEMPLATE_FILE")
        log "chat template override: $TEMPLATE_FILE"
    else
        log "ERROR: TEMPLATE_FILE not found: $TEMPLATE_FILE"; exit 1
    fi
fi
if [ -n "${REASONING_FORMAT:-}" ]; then CMD+=(--reasoning-format "$REASONING_FORMAT"); fi

if [ -n "$PRIO" ]; then CMD+=(--prio "$PRIO"); fi
if [ -n "$API_KEY" ]; then CMD+=(--api-key "$API_KEY"); fi
if [ -n "$SLOT_SAVE_PATH" ]; then CMD+=(--slot-save-path "$SLOT_SAVE_PATH"); fi
if [ -n "$EXTRA_ARGS" ]; then
    # shellcheck disable=SC2206
    EXTRA_ARR=($EXTRA_ARGS)
    CMD+=("${EXTRA_ARR[@]}")
fi

log "model:  $MODEL_PATH"
log "ctx:    $CTX  threads: $THREADS  port: $PORT"
log "cmd:    ${CMD[*]}"

# ---- launch -----------------------------------------------------------------
"${CMD[@]}" &
SERVER_PID=$!
PROXY_PID=""
CLEANED_UP=0
cleanup() {
    [ "$CLEANED_UP" = "1" ] && return 0
    CLEANED_UP=1
    log "shutting down"
    kill ${PROXY_PID:+"$PROXY_PID"} "$SERVER_PID" 2>/dev/null
}
trap cleanup EXIT
trap 'cleanup; exit 0' TERM INT

# wait for /health
log "waiting for server health..."
HEALTH_OK=0
for i in $(seq 1 600); do
    if curl -sf "http://127.0.0.1:${LLAMA_PORT}/health" >/dev/null 2>&1; then
        log "server healthy after ${i}s"
        HEALTH_OK=1
        break
    fi
    if ! kill -0 $SERVER_PID 2>/dev/null; then
        log "ERROR: llama-server exited during startup"; exit 1
    fi
    sleep 1
done
if [ "$HEALTH_OK" != "1" ]; then
    log "ERROR: llama-server not healthy after 600s"
    kill "$SERVER_PID" 2>/dev/null
    exit 1
fi

if [ "$LOG_REQUESTS" = "on" ]; then
    log "request logging ON -> ${LOG_DIR}/requests.jsonl (llama-server on ${LLAMA_HOST}:${LLAMA_PORT})"
    "$PYTHON" "$LOG_PROXY" --listen-host "$HOST" --listen-port "$PORT" \
        --upstream-host "$LLAMA_HOST" --upstream-port "$LLAMA_PORT" \
        --log-dir "$LOG_DIR" --max-mb "$LOG_MAX_MB" &
    PROXY_PID=$!
    PROBE_HOST="$HOST"
    case "$PROBE_HOST" in
        0.0.0.0|::|"") PROBE_HOST="127.0.0.1" ;;
    esac
    case "$PROBE_HOST" in
        *:*) PROBE_HOST="[${PROBE_HOST}]" ;;
    esac
    PROXY_OK=0
    for i in $(seq 1 60); do
        if ! kill -0 "$PROXY_PID" 2>/dev/null; then
            log "ERROR: log proxy exited during startup"
            kill "$SERVER_PID" 2>/dev/null
            exit 1
        fi
        if curl -sf "http://${PROBE_HOST}:${PORT}/health" >/dev/null 2>&1; then
            PROXY_OK=1
            break
        fi
        sleep 1
    done
    if [ "$PROXY_OK" != "1" ]; then
        log "ERROR: log proxy not ready within 60s"
        kill "$PROXY_PID" "$SERVER_PID" 2>/dev/null
        exit 1
    fi
fi

# ---- self-test --------------------------------------------------------------
if [ "$SELF_TEST" = "on" ]; then
    log "running end-to-end self-test..."
    if python3 "$SELFTEST" --base-url "http://127.0.0.1:${PORT}" \
            --model "$ALIAS" --out /tmp/smalltalk-llm-selftest.json; then
        log "self-test PASSED"
    else
        log "self-test FAILED"
        if [ "$SELF_TEST_STRICT" = "on" ]; then
            log "SELF_TEST_STRICT=on -> exiting"
            exit 1
        fi
    fi
else
    log "self-test disabled (SELF_TEST=$SELF_TEST)"
fi

log "ready — OpenAI-compatible API on http://${HOST}:${PORT}/v1"
RC=1
while kill -0 "$SERVER_PID" 2>/dev/null; do
    if [ -n "$PROXY_PID" ] && ! kill -0 "$PROXY_PID" 2>/dev/null; then
        log "ERROR: log proxy exited; stopping llama-server"
        kill "$SERVER_PID" 2>/dev/null
        break
    fi
    sleep 1
done
cleanup
wait 2>/dev/null
exit "$RC"
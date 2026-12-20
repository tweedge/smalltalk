#!/bin/bash
# smalltalk STT service (native): whisper.cpp tiny.en (CUDA) behind a thin
# stdlib Python Wyoming adapter. whisper-server listens on localhost only;
# the adapter exposes Wyoming on tcp/10300.
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
log() { echo "[smalltalk-stt] $*"; }

PORT="${PORT:-10300}"
HOST="${HOST:-0.0.0.0}"
WHISPER_HOST="${WHISPER_HOST:-127.0.0.1}"
WHISPER_PORT="${WHISPER_PORT:-10301}"
MODEL_PATH="${MODEL_PATH:-/var/lib/smalltalk/stt/ggml-tiny.en.bin}"
MODEL_NAME="${MODEL_NAME:-tiny.en}"
LANGUAGE="${LANGUAGE:-en}"
BEAM_SIZE="${BEAM_SIZE:-5}"
THREADS="${THREADS:-$(nproc)}"
INITIAL_PROMPT="${INITIAL_PROMPT:-}"
REQUEST_TIMEOUT="${REQUEST_TIMEOUT:-120}"
SELF_TEST="${SELF_TEST:-on}"
SELF_TEST_STRICT="${SELF_TEST_STRICT:-off}"
WARMUP_RUNS="${WARMUP_RUNS:-2}"
WHISPER_BIN="${WHISPER_BIN:-/opt/smalltalk/whisper.cpp/bin/whisper-server}"
WHISPER_LIB="${WHISPER_LIB:-/opt/smalltalk/whisper.cpp/lib}"
SELFTEST="${SELFTEST:-${HERE}/selftest.py}"
WARMUP="${WARMUP:-${HERE}/warmup.py}"
SERVICE="${SERVICE:-${HERE}/stt_service.py}"
PYTHON="${PYTHON:-python3}"

export LD_LIBRARY_PATH="${WHISPER_LIB}:${LD_LIBRARY_PATH:-}"

if [ ! -x "${WHISPER_BIN}" ]; then
    log "ERROR: whisper-server not found: ${WHISPER_BIN}"
    exit 1
fi
if [ ! -f "${MODEL_PATH}" ]; then
    log "ERROR: model not found: ${MODEL_PATH}"
    exit 1
fi

WHISPER_ARGS=(
    -m "${MODEL_PATH}"
    -l "${LANGUAGE}"
    -t "${THREADS}"
    -bs "${BEAM_SIZE}"
    --host "${WHISPER_HOST}"
    --port "${WHISPER_PORT}"
)
if [ -n "${INITIAL_PROMPT}" ]; then
    WHISPER_ARGS+=(--prompt "${INITIAL_PROMPT}")
fi

log "model=${MODEL_PATH} language=${LANGUAGE} beam=${BEAM_SIZE} threads=${THREADS} port=${PORT}"
"${WHISPER_BIN}" "${WHISPER_ARGS[@]}" &
WHISPER_PID=$!
trap 'log "shutting down"; kill ${ADAPTER_PID:-} ${WHISPER_PID:-} 2>/dev/null; exit 0' TERM INT

# wait for whisper-server /health
TIMEOUT=180
ELAPSED=0
while ! curl -sf --connect-timeout 2 --max-time 5 "http://${WHISPER_HOST}:${WHISPER_PORT}/health" >/dev/null 2>&1; do
    if ! kill -0 "${WHISPER_PID}" 2>/dev/null; then
        log "ERROR: whisper-server exited before becoming ready"
        exit 1
    fi
    if [ "${ELAPSED}" -ge "${TIMEOUT}" ]; then
        log "ERROR: whisper-server not ready within ${TIMEOUT}s"
        kill "${WHISPER_PID}" 2>/dev/null
        exit 1
    fi
    sleep 1
    ELAPSED=$((ELAPSED + 1))
done
log "whisper-server ready on http://${WHISPER_HOST}:${WHISPER_PORT}"

"${PYTHON}" "${SERVICE}" --wait-whisper 0 &
ADAPTER_PID=$!

# wait for Wyoming port
ELAPSED=0
while ! (echo > /dev/tcp/127.0.0.1/"${PORT}") 2>/dev/null; do
    if ! kill -0 "${ADAPTER_PID}" 2>/dev/null; then
        log "ERROR: adapter exited before becoming ready"
        kill "${WHISPER_PID}" 2>/dev/null
        exit 1
    fi
    if [ "$ELAPSED" -ge 60 ]; then
        log "ERROR: adapter not ready within 60s"
        kill "${ADAPTER_PID}" "${WHISPER_PID}" 2>/dev/null
        exit 1
    fi
    sleep 1
    ELAPSED=$((ELAPSED + 1))
done
log "server ready - warming CUDA with ${WARMUP_RUNS} transcription(s)..."
"${PYTHON}" "${WARMUP}" --host 127.0.0.1 --port "${PORT}" --runs "${WARMUP_RUNS}"

if [ "${SELF_TEST}" = "on" ]; then
    log "running end-to-end self-test..."
    if "${PYTHON}" "${SELFTEST}" --host 127.0.0.1 --port "${PORT}"; then
        log "self-test PASSED"
    else
        log "self-test FAILED"
        if [ "${SELF_TEST_STRICT}" = "on" ]; then
            kill "${ADAPTER_PID}" "${WHISPER_PID}" 2>/dev/null
            exit 1
        fi
    fi
fi

log "ready - Wyoming STT (whisper.cpp) on tcp://${HOST}:${PORT}"
# supervise: if either child exits, bring the other down and fail the unit.
# (bash 5.1's `wait -n PID...` errors out with "no such job" if a child was
# reaped before the call, so poll instead.)
while kill -0 "${WHISPER_PID}" 2>/dev/null && kill -0 "${ADAPTER_PID}" 2>/dev/null; do
    sleep 1
done
log "a child exited; shutting down"
kill "${ADAPTER_PID}" "${WHISPER_PID}" 2>/dev/null
wait 2>/dev/null
exit 1

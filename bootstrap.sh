#!/usr/bin/env bash
# =============================================================================
# smalltalk bootstrap.sh — provision a bare NVIDIA Jetson (L4T r36.x) into a
# running three-service voice stack:
#
#   1-stt-wyoming-whisper-tiny      Wyoming STT  tcp/10300  (whisper.cpp tiny.en)
#   2-llm-llama.cpp-smalltalk-managed
#                                   OpenAI API   tcp/8080  (LFM3-1.7B + DFlash2)
#   3-tts-wyoming-kokoro-82m        Wyoming TTS  tcp/10210
#
# Everything is built locally at pinned versions and installed natively (no
# Docker): one shared toolchain in /opt/smalltalk, models in
# /var/lib/smalltalk, three systemd services that start on boot, power
# mode set to MAXN_SUPER (clocks boost under load, scale down at idle —
# nothing is pinned).
#
# There is one shipped LLM configuration (LFM3-1.7B QAD-Q4_0 with a derived
# Q5_K tied embedding/output head + LiquidAI's official LFM3-1.7B DFlash2-Q4_0
# drafter with a derived draft-only Q4_0 output head, draft-dflash2 + ngram-mod
# speculation, f16 KV cache). No profile switch: a single option is simpler to
# run and maintain, and it is the best fit measured today.
#
# Usage:  sudo ./bootstrap.sh [--skip-build] [--no-reboot] [--force-jobs]
#   --skip-build   reuse wheels/binaries already in /opt/smalltalk/cache
#   --no-reboot    do not reboot at the end (services start anyway)
#   --force-jobs   allow JOBS>2 (dangerous on 8 GB devices — see below)
# Build parallelism is RAM-critical: the compilers (especially nvcc for ONNX
# Runtime) peak at several GB per thread on an 8 GB Orin Nano Super. JOBS=1 is
# the safe default and the build takes a WHILE (1-2 h); JOBS=2 is the tested
# maximum here. JOBS>2 is refused unless --force-jobs is given and is only
# sensible on 16 GB devices (e.g. Jetson Orin NX).
#
# This script is for NEW nodes only. It is safe to re-run (idempotent).
# Optional desktop removal lives in clean.sh and is NOT invoked from here.
# =============================================================================
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INSTALL_ROOT="/opt/smalltalk"
CACHE_DIR="${INSTALL_ROOT}/cache"
MODEL_DIR="/var/lib/smalltalk/models"
STT_DIR="/var/lib/smalltalk/stt"
TTS_DIR="/var/lib/smalltalk/tts"
SERVICE_USER="smalltalk"

SKIP_BUILD=0
DO_REBOOT=1
FORCE_JOBS=0
# required wrap-up, injected before the end-of-thinking tag when the reasoning
# budget force-closes thinking (llama-server --reasoning-budget-message)
REASONING_BUDGET_MESSAGE="[budget reached — answer briefly in spoken form]"

log() { echo -e "\n[bootstrap] $*"; }
die() { echo "[bootstrap] ERROR: $*" >&2; exit 1; }

while [ $# -gt 0 ]; do
    case "$1" in
        --skip-build)  SKIP_BUILD=1 ;;
        --no-reboot)   DO_REBOOT=0 ;;
        --force-jobs)  FORCE_JOBS=1 ;;
        *) echo "unknown argument: $1" >&2; exit 2 ;;
    esac
    shift
done

# 1 compile thread by default; >2 needs --force-jobs (deps/limit-jobs.sh).
JOBS="${JOBS:-1}"
export JOBS
if [ "${FORCE_JOBS}" = "1" ]; then
    export FORCE=1
fi

[ "$(id -u)" -eq 0 ] || die "run as root: sudo $0"

# ---- 0. platform sanity ----------------------------------------------------
log "checking platform"
if [ -f /etc/nv_tegra_release ]; then
    grep -qE "R[0-9]+.*REVISION" /etc/nv_tegra_release || \
        die "/etc/nv_tegra_release present but not parseable"
else
    grep -qiE "jetson|orin" /proc/device-tree/model 2>/dev/null || \
        die "this does not look like a Jetson (no /etc/nv_tegra_release, no Jetson device-tree model)"
fi
L4T="$(grep -oE 'R[0-9]+[^,]*, REVISION: [0-9.]+' /etc/nv_tegra_release 2>/dev/null | head -1)"
echo "  L4T release: ${L4T:-unknown (device-tree: $(tr -d '\0' < /proc/device-tree/model 2>/dev/null || echo '?'))}"
ARCH="$(uname -m)"
[ "$ARCH" = "aarch64" ] || die "expected aarch64, got ${ARCH}"
. /etc/os-release
[ "${ID:-}" = "ubuntu" ] || die "expected Ubuntu, got ${ID:-unknown}"

# ---- 1. apt dependencies ---------------------------------------------------
log "installing apt packages (build toolchain, CUDA 12.6, cuDNN, espeak)"
apt-get update
DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    build-essential cmake ninja-build git pkg-config wget curl ca-certificates \
    python3 python3-venv python3-dev python3-pip pybind11-dev \
    cuda-nvcc-12-6 cuda-cudart-dev-12-6 cuda-nvml-dev-12-6 \
    libcublas-dev-12-6 libcurand-dev-12-6 \
    libcufft-dev-12-6 libcusparse-dev-12-6 cuda-nvrtc-dev-12-6 \
    libcudnn9-cuda-12 libcudnn9-dev-cuda-12 \
    libgomp1 espeak-ng alsa-utils
# ORT needs cmake >= 3.28 (system cmake is 3.22 on Ubuntu 22.04)
if ! cmake --version | head -1 | awk '{exit !($3>="3.28.0")}'; then
    log "installing cmake >= 3.28 via pip (for onnxruntime build)"
    pip3 install --no-cache-dir "cmake==3.31.6"
fi

# ---- 2. service user + directories ----------------------------------------
log "creating ${SERVICE_USER} user and directory layout"
id -u "${SERVICE_USER}" >/dev/null 2>&1 || \
    useradd --system --create-home --home-dir /var/lib/smalltalk \
        --shell /usr/sbin/nologin "${SERVICE_USER}"
# GPU access on L4T r36 needs TWO groups:
#   video  — /dev/nvhost-* and /dev/nvgpu/igpu0/* device nodes
#   render — /dev/dri/renderD128, which libcuda probes during device
#            enumeration; without it CUDA silently reports 0 devices and
#            every later call fails with "operation not supported"
usermod -aG video,render "${SERVICE_USER}" 2>/dev/null || true

mkdir -p "${INSTALL_ROOT}" "${CACHE_DIR}" "${MODEL_DIR}" "${STT_DIR}" "${TTS_DIR}"
mkdir -p /etc/smalltalk
chown -R "${SERVICE_USER}:${SERVICE_USER}" /var/lib/smalltalk

# ---- 3. pinned native builds ----------------------------------------------
if [ "${SKIP_BUILD}" = "1" ]; then
    log "--skip-build: reusing ${CACHE_DIR}"
else
    log "building llama.cpp (pinned v1.2.0 / 7b923e60af), whisper.cpp (pinned v1.9.6), ONNX Runtime 1.22.0"
    log "  JOBS=${JOBS} — this takes a WHILE at 1-2 threads (1-2 h total); it is"
    log "  RAM-critical on the 8 GB box, so do not raise JOBS past 2 without"
    log "  --force-jobs on a 16 GB device (see deps/limit-jobs.sh)"
    bash "${REPO_DIR}/deps/build-llamacpp.sh"
    bash "${REPO_DIR}/deps/build-whispercpp.sh"
    bash "${REPO_DIR}/deps/build-onnxruntime.sh"
fi

ORT_WHEEL="$(ls -t "${CACHE_DIR}"/onnxruntime_gpu-*.whl | head -1)" || die "no onnxruntime wheel in ${CACHE_DIR}"
[ -x "${INSTALL_ROOT}/llama.cpp/bin/llama-server" ] || die "llama-server missing (build first)"
[ -x "${INSTALL_ROOT}/llama.cpp/bin/llama-quantize" ] || die "llama-quantize missing (build first)"
[ -x "${INSTALL_ROOT}/whisper.cpp/bin/whisper-server" ] || die "whisper-server missing (build first)"
echo "  onnxruntime wheel: $(basename "${ORT_WHEEL}")"

# ---- 4. Python environment (pinned) ---------------------------------------
# STT is a stdlib-only Python adapter over whisper-server (no venv needed).
log "creating the TTS service venv with pinned Python packages"

log "  TTS venv (kokoro-onnx 0.5.0 + CUDA onnxruntime)"
python3 -m venv "${INSTALL_ROOT}/venv-tts"
"${INSTALL_ROOT}/venv-tts/bin/pip" install --no-cache-dir -q --upgrade pip setuptools wheel
"${INSTALL_ROOT}/venv-tts/bin/pip" install --no-cache-dir -q \
    "kokoro-onnx==0.5.0" "espeakng-loader==0.2.4" "phonemizer-fork==3.3.2" \
    "numpy==2.2.6" "soundfile==0.13.1" "wyoming==1.8.0"
# kokoro-onnx drags in the CPU onnxruntime (a *different* distribution name,
# so pip keeps both); uninstall it or the CPU files shadow our CUDA build
"${INSTALL_ROOT}/venv-tts/bin/pip" uninstall -y onnxruntime >/dev/null 2>&1 || true
# force the CUDA wheel over whatever onnxruntime files remain
"${INSTALL_ROOT}/venv-tts/bin/pip" install --no-cache-dir -q --force-reinstall --no-deps "${ORT_WHEEL}"

# verify GPU providers are actually present
"${INSTALL_ROOT}/venv-tts/bin/python3" - <<'EOF'
import onnxruntime as rt
p = rt.get_available_providers()
assert "CUDAExecutionProvider" in p, f"CUDAExecutionProvider missing: {p}"
print("  onnxruntime", rt.__version__, "providers:", p)
EOF

# ---- 5. models (pinned URLs + sha256) -------------------------------------
log "fetching models (skipped if present and hash-verified)"
fetch() {
    # fetch <url> <dest> <sha256>
    local url="$1" dest="$2" sha="$3"
    if [ -f "${dest}" ] && echo "${sha}  ${dest}" | sha256sum -c --quiet 2>/dev/null; then
        echo "  have $(basename "${dest}")"
        return 0
    fi
    echo "  downloading $(basename "${dest}")"
    wget -q --show-progress -c -O "${dest}.part" "${url}"
    echo "${sha}  ${dest}.part" | sha256sum -c --quiet || {
        rm -f "${dest}.part"; die "checksum mismatch for ${dest}"; }
    mv "${dest}.part" "${dest}"
}

# Derive the shipped target GGUF from the pinned upstream QAD-Q4_0 file by
# requantizing only its tied token_embd.weight (input embedding + output head)
# from Q6_K to Q5_K. Every other tensor stays byte-identical; llama-quantize
# output is deterministic across thread counts (2 and 6 threads produce the
# same SHA-256), and the derived file is hash-verified like a downloaded model.
quantize_embedding() {
    # quantize_embedding <src> <dest> <embedding-type> -- rewrites only token_embd.weight
    local src="$1" dest="$2" emb="$3"
    [ -x "${INSTALL_ROOT}/llama.cpp/bin/llama-quantize" ] || die "llama-quantize missing (build first)"
    [ -f "${src}" ] || die "source model missing: ${src}"
    local part="${dest}.part"
    rm -f "${part}"
    if ! "${INSTALL_ROOT}/llama.cpp/bin/llama-quantize" \
            --allow-requantize --token-embedding-type "${emb}" \
            --max-buffer-size 64 "${src}" "${part}" Q4_0 6 >/dev/null; then
        rm -f "${part}"; die "llama-quantize failed for ${dest}"
    fi
    mv "${part}" "${dest}"
}
derive_model() {
    # derive_model <src> <dest> <sha256> <embedding-type>
    local src="$1" dest="$2" sha="$3" emb="$4"
    if [ -f "${dest}" ] && echo "${sha}  ${dest}" | sha256sum -c --quiet 2>/dev/null; then
        echo "  have $(basename "${dest}")"
        return 0
    fi
    echo "  deriving $(basename "${dest}") from $(basename "${src}") (token_embd=${emb})"
    local part="${dest}.part"
    quantize_embedding "${src}" "${part}" "${emb}"
    echo "${sha}  ${part}" | sha256sum -c --quiet || {
        rm -f "${part}"; die "checksum mismatch for derived ${dest}"; }
    mv "${part}" "${dest}"
}
# Derive the shipped drafter from LiquidAI's official DFlash2-Q4_0 file by
# appending a draft-only Q4_0 output head. The official GGUF has no
# output.weight and borrows the target's tied Q5_K head for the draft pass;
# that head is the draft pass's largest matmul (Q5_K 2.80 ms vs Q4_0 2.19 ms at
# N=8 on Orin). The Q4_0 head is spliced from a throwaway Q4_0 requantization
# of the pinned upstream QAD-Q4_0 file's tied token_embd.weight (the upstream
# Q6_K -> Q4_0 requantization, byte-identical to the ha_V embQ4_0 candidate;
# NOT the same bytes as requantizing the shipped embQ5_K copy, which measured
# 302.10 tok/s vs 308.87 on the hot-cache probe). Output is deterministic and
# verified by SHA-256 of the derived drafter.
derive_draft_head() {
    # derive_draft_head <official-draft> <upstream-target> <dest> <sha256>
    local draft="$1" target="$2" dest="$3" sha="$4"
    if [ -f "${dest}" ] && echo "${sha}  ${dest}" | sha256sum -c --quiet 2>/dev/null; then
        echo "  have $(basename "${dest}")"
        return 0
    fi
    [ -f "${draft}" ] || die "draft model missing: ${draft}"
    [ -f "${target}" ] || die "source model missing: ${target}"
    echo "  deriving $(basename "${dest}") from $(basename "${draft}") (draft-only Q4_0 output head)"
    local head="${dest}.head.tmp" part="${dest}.part"
    rm -f "${head}" "${part}"
    quantize_embedding "${target}" "${head}" "Q4_0"
    if ! python3 "${REPO_DIR}/deps/derive-draft-head.py" "${draft}" "${head}" "${part}"; then
        rm -f "${head}" "${part}"; die "derive-draft-head failed for ${dest}"
    fi
    rm -f "${head}"
    echo "${sha}  ${part}" | sha256sum -c --quiet || {
        rm -f "${part}"; die "checksum mismatch for derived ${dest}"; }
    mv "${part}" "${dest}"
}

# effective model: there is exactly one shipped configuration.
log "  LLM: LFM3-1.7B QAD-Q4_0 (Q5_K embedding) + DFlash2-Q4_0 drafter (Q4_0 draft head)"
# LFM3-1.7B is Liquid's tri-hybrid text model (24 layers: 13 gated short
# convs, 5 sliding-window + 6 global attention), 256K-context capable and
# reasoning-on by default. QAD-Q4_0 is LiquidAI's official quant-aware 4-bit
# build and measured best on the frozen battery; F16 does not fit with
# STT+TTS resident. The shipped target requantizes only the tied
# token_embd.weight (Q6_K -> Q5_K): the smallest output-head change that cleared
# the speed bar without shifting the model distribution like Q4_0/Q4_K did (see
# docs/PERFORMANCE.md and bench/results/ha_V-report.md). The drafter is
# LiquidAI's official DFlash2-Q4_0 GGUF for LFM3 (LiquidAI/LFM3-1.7B-DFlash2-
# GGUF), the matched pair that loads on v1.2.0 and measured ~+20% on the
# representative battery over the earlier community DSpark-Q8_0 drafter
# (draft-dflash2,ngram-mod, SPEC_N_MAX=7; see bench/results/ha_W-report.md).
# The shipped drafter is derived from the official file by appending a
# draft-only Q4_0 output head (the official DFlash2 GGUF has none and borrows
# the target's Q5_K tied head; the Q4_0 head is faster on the draft pass and
# is spliced from a Q4_0 copy of the target's tied embedding - see
# bench/results/ha_AB-report.md).
fetch "https://huggingface.co/LiquidAI/LFM3-1.7B-GGUF/resolve/main/LFM3-1.7B-QAD-Q4_0.gguf" \
      "${MODEL_DIR}/LFM3-1.7B-QAD-Q4_0.gguf" \
      "43a7d09a0e9cba91b63eb7052488b9564569bddfd65754d2e426465e572a7452"
derive_model "${MODEL_DIR}/LFM3-1.7B-QAD-Q4_0.gguf" \
      "${MODEL_DIR}/LFM3-1.7B-QAD-Q4_0-embQ5_K.gguf" \
      "8054bd0df3454a45de09b8f019000ece42bf9dc3eb799eac3dc7ab4e33e7f0c9" "Q5_K"
fetch "https://huggingface.co/LiquidAI/LFM3-1.7B-DFlash2-GGUF/resolve/main/LFM3-1.7B-DFlash2-Q4_0.gguf" \
      "${MODEL_DIR}/LFM3-1.7B-DFlash2-Q4_0.gguf" \
      "21f902addbb3c402f022a63fc2b06f94393eccc091de3c9da7f61451ddd63707"
derive_draft_head "${MODEL_DIR}/LFM3-1.7B-DFlash2-Q4_0.gguf" \
      "${MODEL_DIR}/LFM3-1.7B-QAD-Q4_0.gguf" \
      "${MODEL_DIR}/LFM3-1.7B-DFlash2-Q4_0-headQ4_0.gguf" \
      "173872429b78143b449bfdd8f926ba6e17783be4b71d72ce0a1159ca76029bc2"
fetch "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.fp16.onnx" \
      "${TTS_DIR}/kokoro-v1.0.fp16.onnx" \
      "c1610a859f3bdea01107e73e50100685af38fff88f5cd8e5c56df109ec880204"
fetch "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin" \
      "${TTS_DIR}/voices-v1.0.bin" \
      "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d"
# kokoro-onnx expects voices.npy; the release ships the same npy blob as .bin
[ -f "${TTS_DIR}/voices.npy" ] || cp "${TTS_DIR}/voices-v1.0.bin" "${TTS_DIR}/voices.npy"

fetch "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-tiny.en.bin" \
      "${STT_DIR}/ggml-tiny.en.bin" \
      "921e4cf8686fdd993dcd081a5da5b6c365bfde1162e72b08d75ac75289920b1f"

chown -R "${SERVICE_USER}:${SERVICE_USER}" /var/lib/smalltalk

# ---- 6. install service code + config -------------------------------------
log "installing service code into ${INSTALL_ROOT}/services"
mkdir -p "${INSTALL_ROOT}/services" "${INSTALL_ROOT}/deps"
cp -a "${REPO_DIR}/services/." "${INSTALL_ROOT}/services/"
cp -a "${REPO_DIR}/deps/." "${INSTALL_ROOT}/deps/"
chmod +x "${INSTALL_ROOT}"/services/*/serve.sh "${INSTALL_ROOT}"/deps/*.sh
# legacy CTranslate2 STT bits from older installs are no longer used
rm -rf "${INSTALL_ROOT}/venv-stt" "${INSTALL_ROOT}/ctranslate2" "${INSTALL_ROOT}/deps/build-ctranslate2.sh"
rm -f "${CACHE_DIR}"/ctranslate2-*.whl
# service dirs renamed/removed in the repo must not linger on installed nodes
for d in "${INSTALL_ROOT}/services"/*/; do
    name="$(basename "$d")"
    if [ ! -d "${REPO_DIR}/services/${name}" ]; then
        log "  removing stale service dir ${name}"
        rm -rf "$d"
    fi
done

# env files: written once; edits are preserved on re-run
write_env() {
    local file="$1"; shift
    if [ -f "${file}" ]; then
        echo "  keeping existing ${file}"
    else
        printf '%s\n' "$@" > "${file}"
        echo "  wrote ${file}"
    fi
}
# llm.env holds the single shipped configuration. It is written once and
# preserved on re-run. A file from the old multi-profile days still carries
# LLM_MODEL= and a per-profile REASONING_BUDGET — both wrong for LFM3, where 0
# disables thinking and a budget at/above the battery's max_tokens (200)
# truncates mid-thought. So a legacy file is rewritten wholesale to restore the
# validated budget (160) rather than patched. REASONING_BUDGET_MESSAGE is also
# healed into env files that predate it, LOG_REQUESTS=off is appended to files
# that predate the proxy, and a legacy KV_TYPE=q8_0 line is healed to the
# shipped f16 (the verify step's q8_0->F16 attention dequant cost ~0.9-1.3 ms
# per step; f16 KV is the measured default now that phase-2 memory headroom is
# ~1.5 GB; see bench/results/ha_AB-report.md). No model/profile switch exists.
LLM_ENV=/etc/smalltalk/llm.env
if [ -f "$LLM_ENV" ] && grep -q "^LLM_MODEL=" "$LLM_ENV"; then
    echo "  legacy multi-profile $LLM_ENV detected; rewriting for the fixed model"
    rm -f "$LLM_ENV"
fi
if [ -f "$LLM_ENV" ] && ! grep -q "^REASONING_BUDGET_MESSAGE=" "$LLM_ENV"; then
    echo "  healing required REASONING_BUDGET_MESSAGE into $LLM_ENV"
    rm -f "$LLM_ENV"
fi
if [ -f "$LLM_ENV" ] && ! grep -q "^LOG_REQUESTS=" "$LLM_ENV"; then
    echo "  adding LOG_REQUESTS=off to $LLM_ENV"
    printf '\n# LOG_REQUESTS=on starts the optional request logging proxy for sampling\nLOG_REQUESTS=off\n' >> "$LLM_ENV"
fi
if [ -f "$LLM_ENV" ] && grep -q "^KV_TYPE=q8_0$" "$LLM_ENV"; then
    echo "  healing legacy KV_TYPE=q8_0 into KV_TYPE=f16 in $LLM_ENV"
    sed -i 's/^KV_TYPE=q8_0$/KV_TYPE=f16/' "$LLM_ENV"
fi
write_env "$LLM_ENV" \
    "# smalltalk LLM tuning (see docs/PERFORMANCE.md)" \
    "# One fixed model: LFM3-1.7B QAD-Q4_0 (Q5_K embedding) + DFlash2-Q4_0" \
    "# (derived Q4_0 draft head), draft-dflash2+ngram-mod, f16 KV." \
    "PORT=8080" "N_BATCH=1024" "UBATCH=256" "KV_TYPE=f16" \
    "SPEC=auto" "CACHE_REUSE=256" "PRIO=2" \
    "LOG_REQUESTS=off" \
    "SELF_TEST=on" \
    "REASONING_BUDGET=160" \
    "REASONING_BUDGET_MESSAGE=\"$REASONING_BUDGET_MESSAGE\"" \
    "# model paths, CTX and spec mode are fixed in serve.sh; explicit env" \
    "# overrides (MODEL_PATH, DRAFT_PATH, CTX, ...) still win if you edit this." \
    "# LOG_REQUESTS=on starts a local HTTP proxy in front of llama-server and" \
    "# appends chat requests/responses to /var/lib/smalltalk/llm-logs/requests.jsonl" \
    "# for sampling real Home Assistant queries. Keep it off outside sampling." \
    "# REASONING_BUDGET caps thinking at N tokens: 160 lands LFM3's wrap-up" \
    "# inside a voice-length answer (0/off disables, on always thinks)." \
    "# REASONING_BUDGET_MESSAGE is required: injected before the end-of-" \
    "# thinking tag when the budget force-closes a draft." \
    "#CTX=32768"
STT_ENV=/etc/smalltalk/stt.env
if [ -f "$STT_ENV" ] && grep -qE "^COMPUTE_TYPE=|^MODEL=tiny$" "$STT_ENV"; then
    echo "  legacy CTranslate2 $STT_ENV detected; rewriting for whisper.cpp"
    rm -f "$STT_ENV"
fi
write_env "$STT_ENV" \
    "# smalltalk STT tuning (whisper.cpp behind the Wyoming adapter)" \
    "PORT=10300" "MODEL_PATH=/var/lib/smalltalk/stt/ggml-tiny.en.bin" \
    "MODEL_NAME=tiny.en" "LANGUAGE=en" "BEAM_SIZE=5" "SELF_TEST=on"
write_env /etc/smalltalk/tts.env \
    "# smalltalk TTS tuning" \
    "WYOMING_PORT=10210" "KOKORO_QUANTIZATION=fp16" "KOKORO_VOICE=af_heart" \
    "KOKORO_SPEED=1.0" "KOKORO_GPU_MEM_MB=1024" \
    "KOKORO_MODEL_DIR=/var/lib/smalltalk/tts" "SELF_TEST=on"

# ---- 7. system config: no service pages in swap, MAXN_SUPER power mode -----
log "applying system configuration (swap policy, power mode)"
cat > /etc/sysctl.d/90-smalltalk.conf <<'EOF'
# smalltalk: keep voice-stack latency deterministic.
# Services are also pinned with MemorySwapMax=0; this discourages the kernel
# from pushing anything anonymous (incl. the LLM) to zram under pressure.
vm.swappiness=10
EOF
sysctl --system >/dev/null

# Power mode: MAXN_SUPER raises the frequency ceilings (CPU/GPU/EMC boost to
# their max under load). Nothing is pinned: idle DVFS scales clocks down.
# (jetson_clocks pinning was deliberately removed 2026-10-14 — it cost ~1.15 W
# constant idle power on an always-on box. nvpmodel MAXN_SUPER does NOT lock
# clocks; it only raises the ceilings.) The mode persists in
# /var/lib/nvpmodel and NVIDIA's stock nvpmodel.service re-applies it on
# every boot — no smalltalk unit involved.
MODE_ID="$(awk -F'[= >]' '/POWER_MODEL/ && /NAME=MAXN_SUPER/ {for(i=1;i<=NF;i++) if($i=="ID") print $(i+1)}' /etc/nvpmodel.conf | head -1)"
if [ -z "${MODE_ID}" ]; then
    # fall back to whatever mode is the highest-power one currently set
    MODE_ID="$(nvpmodel -q | awk '/NV Power Mode/{getline; print; exit}')"
    log "MAXN_SUPER not found in nvpmodel.conf; keeping mode ${MODE_ID}"
else
    log "nvpmodel -m ${MODE_ID} (MAXN_SUPER)"
    nvpmodel -m "${MODE_ID}"
fi

cp "${REPO_DIR}/systemd/smalltalk-stt.service" /etc/systemd/system/
cp "${REPO_DIR}/systemd/smalltalk-llm.service" /etc/systemd/system/
cp "${REPO_DIR}/systemd/smalltalk-tts.service" /etc/systemd/system/
# the old clock-lock unit/script are gone: purge them from installed nodes
if [ -f /etc/systemd/system/smalltalk-clocks.service ]; then
    log "removing stale unit smalltalk-clocks.service (clock pinning removed)"
    systemctl disable --now smalltalk-clocks.service >/dev/null 2>&1 || true
    rm -f /etc/systemd/system/smalltalk-clocks.service
fi
rm -f "${INSTALL_ROOT}/deps/lock-clocks.sh"
systemctl daemon-reload
systemctl enable smalltalk-llm.service \
                  smalltalk-stt.service \
                  smalltalk-tts.service

log "starting services"
systemctl restart smalltalk-llm.service
systemctl restart smalltalk-stt.service
systemctl restart smalltalk-tts.service

# ---- 8. wait for healthy + self-tests -------------------------------------
log "waiting for services to pass their built-in self-tests"
fail=0
for svc in llm stt tts; do
    echo -n "  ${svc}: "
    for i in $(seq 1 240); do
        state="$(systemctl is-active "smalltalk-${svc}.service" || true)"
        if [ "${state}" = "active" ]; then
            # Avoid journalctl | grep -q: grep exits on first match and pipefail
            # turns the resulting SIGPIPE (141) into a failed check.
            svc_log="$(journalctl -u "smalltalk-${svc}.service" --since "-10 min" -q 2>/dev/null || true)"
            case "${svc_log}" in
                *"self-test PASSED"*)
                    echo "OK"
                    break
                    ;;
            esac
        fi
        if [ "$i" = "240" ]; then
            echo "FAILED (see: journalctl -u smalltalk-${svc})"
            fail=1
        fi
        sleep 2
    done
done
[ "${fail}" = "0" ] || die "one or more services failed self-test"

# ---- 9. summary -----------------------------------------------------------
log "done — service status"
systemctl --no-pager --type=service status "smalltalk-*" 2>/dev/null | \
    grep -E "^●|Active:|MemorySwapMax" || true
free -h | head -3
cat <<'EOF'

[bootstrap] stack ready:
  STT  wyoming   tcp://<host>:10300   (1-stt-wyoming-whisper-tiny)
  LLM  OpenAI    http://<host>:8080   (2-llm-llama.cpp-smalltalk-managed)
  TTS  wyoming   tcp://<host>:10210   (3-tts-wyoming-kokoro-82m)

  logs:   journalctl -u smalltalk-{stt,llm,tts} -f
  tests:  /opt/smalltalk/services/*/selftest.py
  RAM:    all three services pinned with MemorySwapMax=0 (never swapped)
EOF

if [ "${DO_REBOOT}" = "1" ]; then
    log "rebooting in 5s (services enabled to start on boot)"
    sleep 5
    reboot
else
    log "--no-reboot given; reboot when convenient"
fi
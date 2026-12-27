#!/usr/bin/env bash
# deps/build-llamacpp.sh — build llama.cpp (CUDA, SM 87) at a pinned tag.
#
# Pin: v1.2.0 (7b923e60af) — includes upstream Orin single-column MMVQ tuning
# (#31268, +34-38% pure Q4_0 decode on Orin Nano Super). Upstream #33019
# (small-k gate/up read splitting, merged after v1.2.0) is applied as a local
# backport patch. v0.9.0 was the first tag with LFM3 support (#31252, needs
# >= b11960) and the LFM3 spec-decode plumbing (#31598).
# This is the build validated by the smalltalk self-test/bench for the shipped
# LFM3-1.7B configuration. llama-quantize is built alongside llama-server:
# bootstrap.sh derives the shipped target GGUF from the official QAD-Q4_0 file
# by requantizing only its tied token embedding/output head (Q6_K -> Q5_K).
# Flags mirror the original Dockerfile: FA_ALL_QUANTS + GRAPHS on, GGML_CUDA_NO_VMM=ON
# (Jetson iGPU VMM crash workaround, llama.cpp #29142).
#
# Output: /opt/smalltalk/llama.cpp/{bin,lib,include}
set -euo pipefail

LLAMA_TAG="${LLAMA_TAG:-v1.2.0}"
LLAMA_COMMIT="7b923e60af99239b876f33c192b736623ab573cf"   # pinned: v1.2.0
CUDA_ARCH="${CUDA_ARCH:-87}"
SRC_ROOT="${SRC_ROOT:-/opt/smalltalk/build}"
PREFIX="${PREFIX:-/opt/smalltalk/llama.cpp}"
. "$(dirname "${BASH_SOURCE[0]}")/limit-jobs.sh"   # JOBS guard: 1 default, 2 max, >2 needs --force

# nvcc is not on the default PATH on L4T — point CMake at it explicitly.
if [ -z "${CUDACXX:-}" ]; then
    if [ -x /usr/local/cuda/bin/nvcc ]; then
        export CUDACXX=/usr/local/cuda/bin/nvcc
    else
        echo "ERROR: nvcc not found (install cuda-nvcc-12-6)" >&2
        exit 1
    fi
fi

mkdir -p "${SRC_ROOT}" "${PREFIX}"

if [ ! -d "${SRC_ROOT}/llama.cpp/.git" ]; then
    git clone https://github.com/ggml-org/llama.cpp.git "${SRC_ROOT}/llama.cpp"
fi
cd "${SRC_ROOT}/llama.cpp"
git fetch origin --tags --force
git checkout --force "${LLAMA_COMMIT}"
git submodule update --init --recursive

# smalltalk local patches (idempotent):
#   1. Orin (SM 8.7) MMVQ->MMQ crossover for IQ/simple quants (upstream PR
#      #28285 covered K-quants only).
#   2. Backport of upstream #33019 (split gate/up weight reads for small-k
#      MMVQ) plus its threshold change; merged upstream after v1.2.0. Worth
#      ~11-12% decode on the shipped Q4_0 config.
#   3. Q4_0 support in the few-row MMQ verify kernel (v1.2.0 supports
#      Q8_0/Q3_K/Q4_K/Q5_K/Q6_K/IQ3_S/IQ4_NL/IQ4_XS but not Q4_0), worth
#      ~10-11% speculative decode on the shipped Q4_0 config.
#   4. CPU penalties sampler index fast path: with the default sampler order
#      the full vocabulary is still in token-ID order when penalties runs, so
#      update only the tokens in the penalty history instead of hashing every
#      candidate (upstream PR #33509). The model GGUF embeds
#      general.sampling.penalty_repeat=1.1, so this runs on every sample;
#      ~2.4 ms -> 0.005 ms per 128k sample, worth ~20% representative-battery
#      decode on the shipped config.
#   5. Backport of upstream PR #35740 (DFlash2 inject/draft graph arenas and a
#      lazily created child scheduler that keeps the draft context's graphs
#      reusable across the alternating inject and draft passes). On v1.2.0 the
#      DFlash2 draft context rebuilt its graph every pass and never reused its
#      CUDA graphs because inject (embd_row batch) and draft (token batch) both
#      map to gf_res_prev[0]; worth ~+6% paired representative-battery decode
#      on the shipped DFlash2 config.
#   6. Sampler fast path + dead verify-clone gate: when the default chain's
#      first active samplers are penalties (optional) and top-k, take the top-k
#      candidates straight from the raw 128k logits (applying the penalty
#      history window on the fly, falling back to the full path on ties, NaNs,
#      grammar-first, or reasoning-budget forcing) instead of building and
#      partially sorting the whole candidate array (upstream PR #32458 extended
#      to leading penalties), and skip the per-verify-step sampler clone when
#      no target checkpoint restore can happen (n_draft <= n_rs_seq). Worth
#      ~+7-8% paired representative-battery decode and ~+14% hot-cache spec probe.
PATCH_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/patches" && pwd)"
PATCH_FILE="${PATCH_DIR}/mmvq-orin-crossover.patch"
if [ -f "$PATCH_FILE" ] && ! grep -q "SMALLTALK_ORIN_PATCH" ggml/src/ggml-cuda/mmvq.cu; then
    git apply "$PATCH_FILE" || { echo "ERROR: mmvq patch failed to apply" >&2; exit 1; }
fi
PATCH_FILE="${PATCH_DIR}/mmvq-smallk-split-gateup.patch"
if [ -f "$PATCH_FILE" ] && ! grep -q "With several rows per block (small_k)" ggml/src/ggml-cuda/mmvq.cu; then
    git apply "$PATCH_FILE" || { echo "ERROR: mmvq small-k split patch failed to apply" >&2; exit 1; }
fi
PATCH_FILE="${PATCH_DIR}/mmq-few-q4_0.patch"
if [ -f "$PATCH_FILE" ] && ! grep -q "mmq_few_vec_dot_q4_0" ggml/src/ggml-cuda/mmq-few.cu; then
    git apply "$PATCH_FILE" || { echo "ERROR: mmq-few q4_0 patch failed to apply" >&2; exit 1; }
fi
PATCH_FILE="${PATCH_DIR}/sampler-penalties-index.patch"
if [ -f "$PATCH_FILE" ] && ! grep -q "SMALLTALK_CPU_PENALTY_INDEX" src/llama-sampler.cpp; then
    git apply "$PATCH_FILE" || { echo "ERROR: sampler penalties index patch failed to apply" >&2; exit 1; }
fi
PATCH_FILE="${PATCH_DIR}/dflash2-arena-reuse.patch"
if [ -f "$PATCH_FILE" ] && ! grep -q "sched_no_out" src/llama-context.cpp; then
    git apply "$PATCH_FILE" || { echo "ERROR: dflash2 arena reuse patch failed to apply" >&2; exit 1; }
fi
PATCH_FILE="${PATCH_DIR}/sampler-topk-fastpath.patch"
if [ -f "$PATCH_FILE" ] && ! grep -q "common_sampler_top_k_logits" common/sampling.cpp; then
    git apply "$PATCH_FILE" || { echo "ERROR: sampler top-k fast path patch failed to apply" >&2; exit 1; }
fi

cmake -S . -B build \
    -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_CUDA_COMPILER="${CUDACXX}" \
    -DGGML_CUDA=ON \
    -DCMAKE_CUDA_ARCHITECTURES="${CUDA_ARCH}" \
    -DGGML_CUDA_FA_ALL_QUANTS=ON \
    -DGGML_CUDA_GRAPHS=ON \
    -DGGML_CUDA_NO_VMM=ON \
    -DLLAMA_USE_PREBUILT_UI=OFF \
    -DLLAMA_BUILD_TESTS=OFF \
    -DLLAMA_BUILD_EXAMPLES=OFF \
    -DLLAMA_BUILD_TOOLS=ON \
    -DBUILD_SHARED_LIBS=OFF
cmake --build build --parallel "${JOBS}" --target llama-server llama-quantize

# Install just the server and quantizer (cmake --install would try to ship
# unbuilt side targets like batched-bench and fail).
mkdir -p "${PREFIX}/bin"
cp -f build/bin/llama-server "${PREFIX}/bin/"
cp -f build/bin/llama-quantize "${PREFIX}/bin/"

echo "OK: ${PREFIX}/bin/llama-server, ${PREFIX}/bin/llama-quantize"
"${PREFIX}/bin/llama-server" --version | head -2
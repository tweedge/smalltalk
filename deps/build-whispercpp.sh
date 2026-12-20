#!/usr/bin/env bash
# deps/build-whispercpp.sh — build whisper.cpp (CUDA, SM 87) at a pinned tag.
#
# Pin: v1.9.6 (96ec4d98). Builds whisper-server only; the smalltalk STT
# service runs it on localhost behind a thin Wyoming adapter
# (services/1-stt-wyoming-whisper-tiny). CUDA flags mirror the llama.cpp
# build where they apply: CUDA offload, flash attention (default quant set
# covers the f16 model), and NO_VMM (Jetson iGPU VMM crash workaround).
#
# Output: /opt/smalltalk/whisper.cpp/{bin,lib}
set -euo pipefail

WHISPER_TAG="${WHISPER_TAG:-v1.9.6}"
WHISPER_COMMIT="96ec4d9823e9d0211944172da35f9f29134af990"   # pinned: v1.9.6
CUDA_ARCH="${CUDA_ARCH:-87}"
SRC_ROOT="${SRC_ROOT:-/opt/smalltalk/build}"
PREFIX="${PREFIX:-/opt/smalltalk/whisper.cpp}"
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

if [ ! -d "${SRC_ROOT}/whisper.cpp/.git" ]; then
    git clone https://github.com/ggml-org/whisper.cpp.git "${SRC_ROOT}/whisper.cpp"
fi
cd "${SRC_ROOT}/whisper.cpp"
git fetch origin --tags --force
git checkout --force "${WHISPER_COMMIT}"
git submodule update --init --recursive

# Shared libraries (default) keep the link step small on an 8 GB box.
cmake -S . -B build \
    -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_CUDA_COMPILER="${CUDACXX}" \
    -DGGML_CUDA=ON \
    -DCMAKE_CUDA_ARCHITECTURES="${CUDA_ARCH}" \
    -DGGML_CUDA_NO_VMM=ON \
    -DWHISPER_BUILD_TESTS=OFF \
    -DWHISPER_BUILD_EXAMPLES=ON \
    -DWHISPER_BUILD_SERVER=ON
cmake --build build --parallel "${JOBS}" --target whisper-server

mkdir -p "${PREFIX}/bin" "${PREFIX}/lib"
cp -f build/bin/whisper-server "${PREFIX}/bin/"
cp -f build/bin/libwhisper*.so* build/bin/libggml*.so* "${PREFIX}/lib/"
LDD_OUT="$(LD_LIBRARY_PATH="${PREFIX}/lib" ldd "${PREFIX}/bin/whisper-server" 2>&1 || true)"
case "${LDD_OUT}" in
    *"not found"*)
        echo "ERROR: whisper-server has unresolved shared libraries:" >&2
        printf '%s\n' "${LDD_OUT}" | grep "not found" >&2
        exit 1
        ;;
esac

echo "OK: ${PREFIX}/bin/whisper-server"
LD_LIBRARY_PATH="${PREFIX}/lib" "${PREFIX}/bin/whisper-server" --help 2>&1 | head -2 || true

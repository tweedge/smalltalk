#!/bin/bash
# Fetch extra GGUF weights from Hugging Face for bench sweeps.
# (bootstrap.sh already fetches and hash-verifies the upstream LFM3-1.7B
# QAD-Q4_0 file, derives the shipped LFM3-1.7B-QAD-Q4_0-embQ5_K.gguf from it
# with llama-quantize, and fetches the shipped DFlash2-Q4_0 drafter; this is
# for additional quant variants used by bench/sweep_frontier.sh.)
#
# Usage:
#   ./scripts/fetch-models.sh LFM3-1.7B-Q6_K.gguf LFM3-1.7B-DFlash2-Q8_0.gguf
#
# Files resolve against these repos (first hit wins):
#   LiquidAI/LFM3-1.7B-GGUF
#   LiquidAI/LFM3-1.7B-DFlash2-GGUF
#   rasyosef/LFM3-1.7B-DSpark-GGUF
set -euo pipefail

MODELS_DIR="${MODELS_DIR:-/var/lib/smalltalk/models}"
REPOS=(
    "https://huggingface.co/LiquidAI/LFM3-1.7B-GGUF/resolve/main"
    "https://huggingface.co/LiquidAI/LFM3-1.7B-DFlash2-GGUF/resolve/main"
    "https://huggingface.co/rasyosef/LFM3-1.7B-DSpark-GGUF/resolve/main"
)

mkdir -p "$MODELS_DIR"

download() {
    local name="$1" out="$MODELS_DIR/$1"
    if [ -f "$out" ] && [ -s "$out" ]; then
        echo "have $out"
        return 0
    fi
    for base in "${REPOS[@]}"; do
        echo "downloading $name"
        if curl -fL --retry 5 --retry-delay 3 -C - -o "$out.part" "$base/$name"; then
            mv "$out.part" "$out"
            return 0
        fi
    done
    echo "ERROR: could not fetch $name from any known GGUF repo" >&2
    return 1
}

if [ $# -eq 0 ]; then
    set -- LFM3-1.7B-QAD-Q4_0.gguf LFM3-1.7B-DFlash2-Q4_0.gguf
fi
for f in "$@"; do download "$f"; done
echo "done -> $MODELS_DIR"
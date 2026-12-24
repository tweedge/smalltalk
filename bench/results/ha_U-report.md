# Few-row Q4_0 MMQ verify-kernel tuning on Orin (2026-12-24, experiment 05)

Goal: tune llama.cpp v1.2.0's few-row MMQ verify kernel (`ggml/src/ggml-cuda/mmq-few.cu`, Q4_0 decoder added by `deps/patches/mmq-few-q4_0.patch`) for the Jetson Orin Nano Super, on the shipped LFM3-1.7B QAD-Q4_0 + DSpark-Q8_0 config, without changing the target, drafter, reasoning budget, CTX, KV, system prompt or spec flags. **No candidate cleared the >=5% merge gate**, so `deps/patches/`, `deps/build-llamacpp.sh`, `serve.sh` and `bootstrap.sh` are unchanged and the shipped binary stays md5 `52dc9c9ed40969619748623def30ba9a`. Raw results are in `bench/results/ha_U-*`, `mem_U-*.json`, and `ha_U-manifest.json`.

## TL;DR

- **The shipped Q4_0 few-row MMQ kernel is already memory-bound at ~78 GB/s on Orin** (weight-equivalent, 2048x7680 N=4 shapes). The board's measured read ceiling is ~65-87 GB/s (prior campaign recorded ~87 GB/s achievable). Removing the Q4_0 shared loads or the MMAs entirely changes the kernel time by only 0.5-3.5% (largest on the small 2048x2048 shape), so there is essentially no decode or launch latency headroom left in the Q4_0 decoder; only fewer weight bytes (a smaller quant) would move it.
- **The one probe-positive candidate (`nunits_stage=1` for Q4_0) is a mirage.** The candidate patch makes `mmq_few_nunits_stage` return 1 for `GGML_TYPE_Q4_0`, so each ring stage holds one 256-value unit with 2-stage double buffering instead of one 2-unit blocking stage; shared-memory stride drops 288 -> 144 B, registers 168 -> 110, and the fixed warm deterministic probe moved 174.6 -> 184.8 tok/s (+5.6%). But that probe gain was an acceptance artifact on the fixed prompt (acceptance 0.918 -> 0.967, mean len 3.75 -> 3.90): on the interleaved paired representative battery over 3x5-rep blocks it is **+0.9%** (89.9 ± 10.0 -> 90.7 ± 9.4 tok/s; paired block deltas -3.0, +1.9, +3.5), total flat (35.1 -> 35.0 s), accuracy within wobble (87.2% vs 86.2%), acceptance/mean len flat. The stable kernel microbenchmark (distinct matrices, min of 8x50-iteration rounds) shows `nunits_stage=1` is actually **~9% slower** on the real target shapes (7680x2048 N=4: 113.7 -> 123.9 us). It also changes FP accumulation order, so the deterministic 14-case replay is no longer byte-identical (3/14 identical).
- **All other kernel variants were neutral or worse**: `nwarps` 2/8, `launch_bounds` minBlocks 4/5/6, `nstages` 3/4, ksplit-off row-split, shared-memory stride padding, `cp.async` L2 prefetch 128/256 B, Q4_0 XOR decoder (replaces `__vsub4` with a single XOR per byte; exact same signed values, +1.5% on the microbench, 0.1 ms on the full 4-token forward), Q6_K lm_head routing to MMQ (`min_ncols` 0: 41.8 -> 49.0 GB/s, 3.54 -> 3.01 ms/launch, but the full 4-token forward is unchanged at 19.7 ms), Q6_K `nstages=2`, Q8_0 `min_ncols=2` (few-row for the 4-column drafter blocks; 42.4 -> 43.7 GB/s, but the full forward is 0.8 ms slower).
- **No applicable upstream backport exists**: the only commits touching `mmq-few.cu` after v1.2.0 are MXFP4 support (#34768) and the DP4A MMA layout refactor (#35431); neither targets Q4_0 or Orin.
- **Control**: disabling the few-row Q4_0 path (`min_ncols=0`) drops the warm probe to 150.1 tok/s (-14%) and the 4-token forward from 19.7 to 23.2 ms (-18%), confirming the existing `mmq-few-q4_0.patch` is load-bearing.

## Representative battery (paired)

Interleaved paired A/B, 5 reps per block, 3 blocks per side (`U-base-blk1`, `U-nu1-blk1`, `U-nu1-blk2`, `U-base-blk2`, `U-base-blk3`, `U-nu1-blk3`), fresh server per block, shipped spec flags (`draft-dspark,ngram-mod`, `n_max=3`, `n_match=8`), CTX 16384 q8_0 KV, reasoning budget 160.

| config | blocks / reps | tok/s | total s | pooled acc | acceptance | mean len | mean TTFT s | peak MB | VmSwap kB |
|---|---|---|---|---|---|---|---|---|---|
| shipped baseline (`U-base-blk*`) | 3 / 15 | 89.9 ± 10.0 | 35.1 | 87.2% (170/195) | 0.431 | 2.407 | 0.242 | 5693-5793 | 0 |
| `nunits_stage=1` Q4_0 (`U-nu1-blk*`) | 3 / 15 | 90.7 ± 9.4 | 35.0 | 86.2% (168/195) | 0.438 | 2.425 | 0.239 | 5698-5741 | 0 |

Per-rep values: baseline 75.5 88.1 96.0 96.5 110.7 / 74.9 97.8 90.8 95.2 82.5 / 74.7 90.8 94.4 95.3 84.7; candidate 76.5 87.6 89.3 93.9 104.8 / 76.0 92.8 86.9 90.9 104.0 / 74.8 92.5 94.3 94.8 101.0. Block means: base 93.4 / 88.2 / 88.0, candidate 90.4 / 90.1 / 91.5. Recurring failures are the known cases (`forecast_followup_call/answer`, `temperature_weather_call`, occasional `timer_*`).

## Warm deterministic probe

`fast_bench.py`, prompt "Write a short paragraph about the history of home automation.", temperature 0, max_tokens 200, 2 warmups + 5 reps, port 8081, shipped spec flags including `n_match=8`, `smalltalk-llm` stopped.

| config | probe tok/s (two runs each) | acceptance / mean len |
|---|---|---|
| shipped baseline | 174.6 / 175.4 (174.6 ± 0.5) | 0.91824 (146/159), 3.75 |
| `nunits_stage=1` Q4_0 | 184.8 / 185.0 (184.8 ± 0.4) | 0.96732 (148/153), 3.90 |
| contiguous-range split (same order as base) | 182.8 | |
| `nunits_stage=1` + `nstages=3` | 180.6 | |
| `nunits_stage=1` + `launch_bounds` minBlocks 5 | 183.8 | |
| `nunits_stage=1` + `launch_bounds` minBlocks 6 | 182.0 | |
| `nunits_stage=1`, ksplit off (row-split) | 184.5 | |
| `nunits_stage=1` for Q4_0 + Q8_0 | 183.7 | |
| Q4_0 few-row disabled (`min_ncols=0`) control | 150.1 | |

The probe delta is caused by the candidate's slightly different logits changing the fixed prompt's acceptance (0.918 -> 0.967), not by faster steps; the real-traffic battery shows no such acceptance change.

## Kernel microbenchmarks and the 4-token forward pass

A standalone `bench_few` harness (linking `libggml-cuda.a`) times the same kernel entry `ggml_mul_mat` uses, with 16 distinct weight matrices so the working set exceeds the 2 MB L2, 8 rounds x 50 iterations, min us/launch and weight-equivalent GB/s:

| shape (M x K, N=4) | baseline GB/s | `nunits_stage=1` GB/s |
|---|---|---|
| 7680 x 2048 | 77.8 | 71.4 |
| 6144 x 2048 | 76.3 | 70.0 |
| 2048 x 7680 | 77.0 | 70.9 |
| 2048 x 2048 | 62.8 | 65.7 (noise) |

Sensitivity on the baseline kernel (7680x2048 / 2048x7680 / 2048x2048): no Q4_0 loads 78.4 / 77.8 / 62.8; no MMA 79.0 / 78.2 / 65.0; smem stride padding 73.9 / 73.0 / 61.8; cp.async L2 prefetch 128 B 78.2 / 82.1 / 63.5; 256 B 77.8 / 79.2 / 63.1; XOR decoder 79.0 / 77.2 / 63.8; `nwarps=2` 77.1 / 71.7 / 66.7; `nstages=3` 65.5 / 69.6 / 54.4; no ksplit 78.1 / 73.8 / 72.0; `launch_bounds` minBlocks 4 78.5 / 74.2 / 68.4. None beats baseline consistently.

A full 4-token target forward (`fwd4`: `llama_decode` of 4 tokens with all 4 outputs, warm context, 20 blocks x 100 batches, min ms/decode): baseline 19.7, XOR decoder 19.6, Q6_K-to-MMQ 19.7, Q6_K nstages 2 19.7, Q8_0 min_ncols 2 20.5, Q4_0 few-row disabled 23.2.

Kernel correctness (`check_correct.cpp`, GPU vs CPU F32 accumulation over 512x2048 N=2..5, 7680x2048, 2048x7680, 128000x2048): deterministic run-to-run, max relative diff ~1-5% from FP16 src1 quantization, no unexpected NaNs. The candidate `nunits_stage=1` changes FP accumulation order (warp unit assignment changes from adjacent pairs to strided units), which is why the deterministic replay diverges (3/14 identical).

## Rejected / not-actionable

- `nunits_stage=1` for Q4_0 (probe +5.6% artifact, battery +0.9%, kernel -9% on target shapes).
- `nunits_stage=1` + `nstages=3`, contiguous-range split, `launch_bounds` 4/5/6, `nwarps` 2/8, ksplit-off row-split, smem padding, `cp.async` L2 prefetch 128/256 B, Q4_0 XOR decoder, Q6_K lm_head MMQ / `nstages=2`, Q8_0 `min_ncols=2`.
- Upstream few-row MMQ commits after v1.2.0 (MXFP4 #34768, DP4A MMA layout #35431) are not applicable to Q4_0/Orin.

## Provenance and maintainability

No code, patch, build script, or env default changed; the shipped binary remains v1.2.0 + the 4 local patches md5 `52dc9c9ed40969619748623def30ba9a`. The microbenchmark harness and candidate builds live outside the repo (`/home/tweedge/exp05`, `/home/tweedge/hill/bin/llama-server-U-*`); `bench/results/ha_U-*` contains the battery JSONs, memory samples, manifest, and this report.

**Host incident:** the Jetson became unreachable (100% packet loss, SSH timeouts) while the Q8_0 microbenchmark sweep was running with the full voice stack resident; it has not returned during this session. The last source state left in `/home/tweedge/llama120/ggml/src/ggml-cuda/mmq-few.cu` was the rejected Q8_0 `min_ncols=2` candidate patch and its rebuilt object; `/opt/smalltalk/llama.cpp/bin/llama-server` (deployed binary) and the running service were not touched after the paired battery finished, so the deployed stack remains the shipped binary. On recovery: restore `/home/tweedge/llama120` from `/home/tweedge/hill/mmq-few.cu.4patch-base`, rebuild the archive consistent with the deployed binary, and verify `llm_service.sh status` (all three services active + HEALTHY). No stray test servers were left holding 8080/8081 at last check (`llm_service.sh` starts/stops the service and `slot_battery.sh` restarts it after each battery).

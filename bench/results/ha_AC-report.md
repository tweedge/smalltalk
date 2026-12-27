# Phase-2 P2-05: fresh profile on the f16 KV + draft-head baseline, remaining medium candidates (2026-12-26/27)

Goal: re-profile the shipped verify step on the current 6-patch llama.cpp v1.2.0 (md5 `fd1164669114847bbd7092c1cdc11ff0`) + `KV_TYPE=f16` + derived Q4_0-head DFlash2-Q4_0 + Q5_K-embedding target configuration (the P2-04 shipped stack), then find a quality-preserving, reproducible **>= +2.5%** paired representative-battery speedup among the remaining medium ideas from the lateral-research list (graph shape keying, draft-head quant, top-k radix tuning) and the fresh-profile targets.

**Outcome: no candidate clears the gate; nothing ships.** Three candidates were tested and rejected: upstream PR #31004 CUDA-graph shape keying (+0.8-0.9% warm probe, **flat** on 4x5-rep paired battery: +0.26% mean, -0.28% weighted); a derived draft-only Q3_K output head (-1.1% probe, slower per byte than Q4_0 on Orin); and a top-k radix `blocks_per_row` tune (flat). The fresh profile confirms the step is dominated by GPU weights bandwidth: target verify GPU sync 17.1 ms, DFlash2 draft 5.9 ms, all host-side pieces are sub-ms or hide behind GPU sync. `deps/patches/`, `deps/build-llamacpp.sh`, `serve.sh`, `bootstrap.sh`, docs defaults and the deployed binary are unchanged (`fd116466...`, deployed on jetson-voice.lan).

## TL;DR

- **Fresh profile (temporary env-gated `T_PROF` scratch build, not committed; 2 representative-battery reps, 1292 target verify steps + 1087 draft steps):**

| component | ms/step | calls/step | note |
|---|---:|---:|---|
| target verify GPU sync + launch | **18.6** | 1.0 | `dec.total_tgt` 1.212 ms launch + `server.tgt_sync_small` 17.10 ms sync (per call); the GPU-side verify launch is ~1.2 ms host, sync 17.1 ms; total ~18.3-18.6 |
| DFlash2 draft pass (`server.draft`) | **5.86** | 1.0 | `dflash2.draft_process` 0.70 + `dflash2.get_nextn` 5.91 (per call); `dflash2.lattice_walk` 0.003 |
| inject (`server.spec_process_small`) | 0.37 | 1.0 | `inject.process_small` 0.365; large prefill inject 25 calls × 54-82 ms is prompt processing, not decode |
| CPU post (`server.post_total`) | 0.81 | 1.0 | `server.spec_verify` 0.74: `sampl.total` 0.71 (set_logits 0.61, apply 0.04), `token_out` 0.03, accept 0.001; `spec_clone` 0 (clone gate active) |
| host decode overhead (inside launch) | ~2.7 | — | `dec.total_tgt` 1.21 + `dec.total_dft` 0.50 + `dec.total_inj` 0.31; `sched.split_prep` 0.25, `sched.backend_compute` 1.16; `cuda.path_direct_eval` 0.78 (177 direct CUDA evals per 2 reps, from 51 graph warmup resets) |
| prefill (out of decode) | ~4.0 ms/step-equivalent | — | 25 `tgt_launch_large` 63.7 ms each + 25 inject large 76-82 ms; one 3649-token cold prefix 2.21 s at 1650 tok/s; warm prompt eval ~0.8-1.05 ms/token |

  Measured per-step sum ≈ 25.6 ms (host + decodes), vs the battery's per-case decode ~8-10 ms/token at ~3.3 accepted tokens/step (~0.30 acceptance) → ~26-28 ms/step; the accounting matches the uninstrumented 133 tok/s mean. Sampling `set_logits` is the only remaining >=0.5 ms CPU piece (0.61 ms/step, the top-k scan over 128k logits); a NEON variant microbench showed ~25% off the standalone scan (~0.05 ms/step, ~0.2% — not worth a patch). Graph shape keying (below) cuts the 177 direct evals but they hide behind GPU sync on the battery.

- **Candidate 1, upstream PR #31004 (CUDA-graph cache keyed by first-node shape + frequency-bounded eviction): rejected.** Backport in `ggml/src/ggml-cuda/common-context.cuh` / `ggml-cuda.cu` (244 lines; `ggml_cuda_graph_key` = first-node pointer + `ne[4]`, `cuda_graph_admit()` LRU/frequency bound, graph frequency/history maps) applied cleanly to v1.2.0 + 6 patches. `GGML_CUDA_GRAPH_DEBUG=1` on one battery rep: baseline 51 `warmup reset`, candidate 36 (steady verify graph stays captured; remaining resets are prefill/prompt-boundary shape changes). Warm deterministic probe: baseline 309.58 ± 0.69 / 309.02 ± 0.76 → candidate **312.22 ± 0.66 / 312.06 ± 0.72 tok/s (+0.8-0.9%)**. But the **paired 4x5-rep representative battery is flat**: pooled 136.11 ± 4.27 → 136.47 ± 7.41 tok/s (+0.26% pooled, **+0.21% ± 2.37% paired**; weighted 124.69 → 124.34, **-0.28%**; total 24.98 → 24.84 s, -0.56%; TTFT 0.232 → 0.231 s; accuracy 223/260 → 229/260; peak 6033-6048 → 6076-6088 MB; VmSwap 0). The PR's multi-GPU DFlash2-7 gains came from eliminating device-to-device copies per step; on this single-GPU Orin the captured verify graph replay is already ~0.026 ms/call, and the direct-eval host time hides behind the 17 ms GPU verify sync, so the probe gain is a pure steady-state graph-reuse effect that doesn't translate to battery throughput. Not shipped.

- **Candidate 2, derived draft-only Q3_K output head (344,588,096 B; embQ3_K from pinned upstream QAD-Q4_0 via `llama-quantize --allow-requantize --token-embedding-type Q3_K` + `derive-draft-head.py`): rejected.** The derived Q4_0 head is 147.5 MB (49% of the draft pass's ~300 MB weight reads); a Q3_K head is 112.6 MB. Warm probe **305.72 ± 0.54 tok/s (3 reps)** vs 309.4 baseline: slower per byte because Q3_K lands in the K-quant few-row MMQ path on Orin (the same reason Q5_0/Q4_K didn't beat Q4_0 in P2-04). Not shipped. (The streaming derive script cracked the 1.2 GB memory ceiling of the original byte-array rewriter; the Q3_K artifact and the streamed script are in `/home/tweedge/campaign/p205/` on the Jetson, not committed.)

- **Candidate 3, top-k radix `blocks_per_row` 16 (env-gated override in a scratch build): flat (309.06 ± 0.30 vs 309.58/309.02).** Standalone, the DFlash2 selector's `ggml_top_k` on 128000×8 (k=16) measured **0.74 ms/call** through the real backend and 0.88 ms at 64 blocks/row vs ~0.45 ms at 16 in an isolated radix bench (the default for `ncols=128000` is `min((ncols+1023)/1024, 64)` = 64 blocks/row). On the real model the top-k sits behind the verify/draft GPU sync so the 0.3 ms never reaches the battery. Not shipped.

- **Microbenchmarks and analysis (no code change):** LFM3 short-conv chain (13 layers × MUL/transpose/CONCAT/SSM_CONV/MUL) in-graph on the Orin measured **0.612 ms** for the whole 13-layer chain (serialized per-node share of ~1.1 ms in P2-03 included event overhead); 24× GLU in-graph 0.570 ms; D2H copy of the 4 MB verify logits 0.668 ms pinned (hidden inside the 17 ms sync); draft-selector `top_k` 0.74 ms; standalone sampler scan 0.08-0.12 ms/call (0.61 ms/step with 2.66 samples/step + cache misses). Small potential wins (short-conv fusion ~0.3 ms, fused gate/up in mmq-few ~0.2-0.4 ms, grouped/small-K MMVQ ~0.05-0.2 ms) each estimated ≤1-1.5% — none reach the gate individually, and all are complex kernel work.

- **Phase-2 read:** the remaining step time is target verify GPU GEMMs at Orin bandwidth (~17.1 ms sync), the DFlash2 draft pass (~5.9 ms), and prefill (out of the decode score). No config-only or small-patch lever left on the shipped stack reaches +2.5%; the remaining levers are structural (tree verification +20-40% potential, multi-day high-risk architecture; or lower-bit target/drafter with quality revalidation).

## Method

- Baseline: shipped configuration at `00b86b2` (main, P2-04 merged): 6-patch v1.2.0 binary md5 `fd1164669114847bbd7092c1cdc11ff0`, `KV_TYPE=f16`, derived `LFM3-1.7B-DFlash2-Q4_0-headQ4_0.gguf` (sha256 17387242…29bc2), target `LFM3-1.7B-QAD-Q4_0-embQ5_K.gguf` (sha256 8054bd0d…f0c9), CTX 16384, `-fa on -b 1024 -ub 256 -t 6`, `--cache-reuse 256`, `--reasoning-budget 160` + budget message, `--prio 2`, spec flags `-md <drafter> --spec-type draft-dflash2,ngram-mod --spec-draft-n-max 7 --spec-draft-n-min 0 --spec-ngram-mod-n-max 7 --spec-ngram-mod-n-match 8`.
- Battery: frozen `/home/tweedge/bench-v120/ha_real_battery.json` via `bench/profile_battery.sh` (`KV_TYPE=f16`) + `bench/ha_benchmark.py`; 5 reps per fresh-server block; interleaved A/B/B/A block pairs (`AC-pair-A1..A4`, `AC-pair-B1..B4`); `smalltalk-llm` stopped for every slot and restored in a trap; one heavy job at a time. Screen blocks `AC-screen-A1/B1` (1 pair) preceded the 4-pair confirm.
- Profile: temporary env-gated `T_PROF` scratch instrumentation (`common/tprof.h` + timers in `tools/server/server-context.cpp`, `common/sampling.cpp`, `common/speculative.cpp`, `src/llama-context.cpp`, `ggml/src/ggml-backend.cpp`, `ggml/src/ggml-cuda/ggml-cuda.cu`); built as `/home/tweedge/hill/bin/llama-server-AC-tprof2`; source restored and clean-baseline binary rebuilt (md5 e8cad1f1b81e04ac39ea1d5fc2e6db8b ≠ deployed) afterwards. `GGML_CUDA_GRAPH_DEBUG=1 -lv 5` one battery rep each for baseline vs grkeyed.
- Probes: `/home/tweedge/hill/fast_bench.py`, temp 0, 200 tokens, 2 warmups + 5 reps, fresh server on 8081 with the stack stopped.
- Microbenchmarks: standalone CUDA top-k radix variants (`topk_variants.cu`), ggml in-graph short-conv + GLU (`conv_bench.cpp`), D2H copy (`d2h_bench.cu`), sampler scan (`scan_neon.cpp`), all on the Orin.
- Stress: not re-run because no RAM-changing candidate shipped (deployed stack untouched; stress evidence from P2-04 `ha_AB-stress/` remains valid: 0 errors, MemAvailable min 1.34 GB, VmSwap 0).

## Variants screened

Paired 5-rep representative-battery blocks (`AC-pair-*`, interleaved A1 B1 B2 A2 A3 B3 B4 A4):

| block pair | base tok/s | cand tok/s | meanΔ | weightedΔ | totalΔ |
|---|---:|---:|---:|---:|---:|
| 1 | 141.36 ± 14.30 | 145.58 ± 24.79 | +2.99% | +2.36% | -2.09% |
| 2 | 132.04 ± 16.21 | 128.44 ± 11.08 | -2.73% | -2.81% | +0.55% |
| 3 | 137.74 ± 13.06 | 138.82 ± 15.52 | +0.78% | -0.19% | -1.28% |
| 4 | 133.30 ± 14.41 | 133.04 ± 15.89 | -0.20% | -0.61% | +0.48% |
| **pooled** | **136.11 ± 4.27** | **136.47 ± 7.41** | **+0.26% pooled / +0.21% ± 2.37% paired** | **-0.28% weighted** | **-0.56%** |

Accuracy 223/260 (85.8%) vs 229/260 (88.1%); TTFT 0.232 vs 0.231 s; peak 6033-6048 vs 6076-6088 MB; VmSwap 0. Probe: 309.58/309.02 → 312.22/312.06 tok/s (+0.8-0.9%). Screen block (1 pair): 123.74 ± 10.41 → 128.32 ± 9.56 (+3.70% tok/s, +2.57% weighted) — the effect shrank toward zero over the 4-pair confirm, i.e. noise. Verdict: rejected (probe-only win, battery flat).

| probe (warm deterministic spec, 200 tok, temp 0) | mean ± sd tok/s | Δ vs base |
|---|---:|---:|
| baseline (llama-server-6patch) | 309.58 ± 0.69 / 309.02 ± 0.76 | — |
| PR #31004 shape-keyed graph cache | 312.22 ± 0.66 / 312.06 ± 0.72 | +0.8-0.9% |
| derived Q3_K draft head (344,588,096 B) | 305.72 ± 0.54 (3 reps) | -1.1% |
| top-k radix bpr 16 (env override) | 309.06 ± 0.30 | flat |
| control: `GGML_CUDA_DISABLE_GRAPHS=1` | 276.34 ± 0.28 | -10.7% |

## Fresh profile (T_PROF scratch build, 2 battery reps)

Per-target-verify-step accounting (1292 target steps; 1087 draft steps in the same window; host timers are wall-clock around the same calls):

| component | ms/step | note |
|---|---:|---|
| target verify GPU sync (`server.tgt_sync_small`) | 17.10 ms/call (× ~1.0/step) | dominates; 1420 calls for 1386 verify steps |
| target verify launch (`dec.total_tgt`) | 1.21 | includes decode prep + scheduler + CUDA graph dispatch; `cuda.path_reuse` 0.069/step, `cuda.path_direct_eval` 0.776/step (177 calls over 2 reps), `cuda.path_capture` 0.192/step |
| DFlash2 draft (`server.draft`) | 5.86 | `dflash2.draft_process` 0.70 + `get_nextn` 5.91 (CPU get_nextn includes sync); `server.draft` per call 5.86 |
| inject (`server.spec_process_small`) | 0.37 | 1 per step; 34-45 large prefill inject calls excluded (~2.0 ms/step-equivalent is prompt chunk processing) |
| CPU post (`server.post_total`) | 0.81 | sampling 0.71 (set_logits 0.61, apply 0.04), token_out 0.03, clone 0 (gate) |
| host decode overhead in target/draft/inject decode (`dec.total_*`) | 1.21 + 0.50 + 0.31 | scheduler: `sched.split_prep` 0.245, `sched.backend_compute` 1.155 (of which CUDA graph launch ~0.069/step reused, direct eval 0.776) |
| prefill (outside decode) | `tgt_launch_large` 25 × 63.7 ms + inject large 25 × 76-82 ms per 2 reps | 1 cold 3649-token prefix 2.21 s (1650 tok/s); warm prompt 0.8-1.05 ms/token |

The 21.6/6.71/2.42/2.14 ms P2-02 breakdown moved: f16 KV removed the q8→F16 attention conversion (~0.9-1.3 ms/step) and the topk fast path cut sampling 1.64 → 0.71 ms/step and clone 0.33 → 0; target launch dropped from 3.32 → ~1.2 ms/step (P2-03 showed ~0.4 ms/step steady host decode; the extra is scheduler/CUDA graph dispatch + graph reset churn). Remaining non-GPU work is ~2.7 ms/step host, mostly hidden behind GPU sync.

## Rejected / not pursued

- **#31004 graph shape keying/frequency bound** (flat battery; see above). Its remaining `warmup_reset` events are prompt-boundary/prefill shape changes; no graph-thrash left in steady decode.
- **Derived Q3_K draft head** (slower per byte). Q4_0 head stays.
- **Top-k radix `blocks_per_row` 16** (flat on the battery despite a 0.3 ms standalone gain).
- **NEON-vectorized `common_sampler_top_k_logits` scan** (microbench 0.08 → 0.06 ms/call, ~0.05 ms/step = ~0.2%; not worth a patch).
- **LFM3 short-conv fusion / fused gate+up in mmq-few / #34307 grouped MMVQ / #34747 small-K MMVQ:** in-graph microbenches put the whole 13-layer short-conv chain at 0.61 ms and GLU 24× at 0.57 ms; each candidate kernel idea is ≤~1-1.5% and several are complex CUDA changes. Not pursued given the gate.
- **DFlash2 tree verification** (Liquid 15-node tree ~5-6 accepted tokens/step vs our 3.35): multi-day llama.cpp architecture work with LFM3 short-conv state; not a phase-2 medium item.
- **Other post-v1.2.0 upstream PRs checked:** #35918 DFlash2 selector top-k gather on lm-head device (multi-device copy, no-op single GPU); #35956 keep DFlash selector/conv_proj unquantized at quantize time (our drafter is the official Q4_0 file, no requant); #34368 skip per-step prompt copy (O(n_ctx) ~0.13 ms at 128k, our ctx 16k single slot); #34631 keep 4 graph executables per chunk (multi-GPU topology switches); #34702 skip warmup if replayed ≥3 times (conditional on VMM, which is disabled on Jetson); #34734 skip anchor token in selector (closed, not merged; draft-block restructure); #35095 acceptance traversal refactor (no single-slot win).

## Shipping changes and provenance

None. `deps/patches/` (6 patches), `deps/build-llamacpp.sh`, `serve.sh`, `bootstrap.sh`, docs defaults and the deployed binary (`/opt/smalltalk/llama.cpp/bin/llama-server`, md5 `fd1164669114847bbd7092c1cdc11ff0`) are unchanged. `/home/tweedge/llama120` is restored to the clean 6-patch v1.2.0 baseline (clean git tree; local binary rebuilt md5 `e8cad1f1b81e04ac39ea1d5fc2e6db8b`; deployed binary untouched). Jetson stack verified active + HEALTHY, VmSwap 0 for all three services, no stray port-8081 servers.

## Archive

`bench/results/ha_AC-*`: `ha_AC-pair-{A1..A4,B1..B4}` (four interleaved paired 5-rep blocks + mem), `ha_AC-screen-{A1,B1}` (screen pair), `ha_AC-prof-v2/` (`T_PROF` v2 server log + `tprof-lines.txt` + 2 battery reps), `ha_AC-probes/` (warm probe outputs incl. `probe-results.txt` summary, headQ3K stats, graph-debug probe log), `ha_AC-graphdbg/summary.txt` (warmup reset/reuse counts baseline vs grkeyed), `ha_AC-manifest.json`, `ha_AC-report.md`. Scratch scripts and build remnants live in `/home/tweedge/campaign/p205/` on the Jetson (`tprof_patch*.py`, `pr31004_backport.py`, `derive_draft_head_stream.py`, `probe.sh`, `slot205.sh`, `quality_ac.sh`, `det_ac.sh`).

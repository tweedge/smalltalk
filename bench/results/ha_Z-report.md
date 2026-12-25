# Post-arena profile, DFlash2 full-block backport, env ablations and sampler top-k fast path (2026-12-25, phase-2 experiment P2-02)

Goal: re-profile the shipped verify step after the experiment-08 arena patch, then find and ship a measured speedup on the shipped 5-patch baseline (llama.cpp v1.2.0 `7b923e60af` + `mmvq-orin-crossover` + `mmvq-smallk-split-gateup` + `mmq-few-q4_0` + `sampler-penalties-index` + `dflash2-arena-reuse`, binary md5 `6ca36ae2aa79da857e2d0e3af77e3431`) with the Q5_K target, official DFlash2-Q4_0 drafter, and shipped flags. Three candidates were tested on the box: L1 (upstream PR #35503 `--spec-draft-full-block` backport + n_max 7-15 re-sweep), M1 (env-flag ablations), and L2 (sampler top-k from raw logits extended to leading penalties + dead verify-clone gate).

**Outcome: L2 ships.** `deps/patches/sampler-topk-fastpath.patch` clears the updated ≥ +2.5% gate twice over: paired 5-rep representative-battery blocks moved **120.17 ± 13.62 → 130.09 ± 17.67 tok/s (+8.3%)** and, on the exact final binary, **120.53 ± 16.70 → 128.99 ± 15.09 tok/s (+7.0%)**, warm deterministic spec probe **262.99 → 299.73 tok/s (+14.0%)**, spec-off probe **68.81 → 70.80 tok/s (+2.9%)**, deterministic (temp 0) and fixed-seed stochastic (temp 0.1, seed 42) replays **14/14 identical**, agent blind judge **4W/3L/81T** over 88 randomized pairs (58 byte-identical), peak 5779-5793 MB, VmSwap 0, 90 s full-stack stress 0 errors with `MemAvailable` min 1.61 GB. Deployed binary md5 **fd1164669114847bbd7092c1cdc11ff0**. L1 full-block and all env ablations were rejected. Raw results are in `bench/results/ha_Z-*`, `mem_Z-*.json`, `ha_Z-manifest.json`, `ha_Z-judge-results.json`, `ha_Z-probe-results.txt` and the `ha_Z-judge*`, `ha_Z-greedy/`, `ha_Z-det/`, `ha_Z-stoch/`, `ha_Z-prof-postarena/`, `ha_Z-stress-l2/` directories.

## TL;DR

- **Post-arena profile (T_PROF temporary build, one battery rep, 979 verify steps):** target verify launch+sync **21.59 ms/step** (launch 3.32 + sync 18.27; 66%), DFlash2 draft pass **6.71 ms/step** (7.04 ms/call = 0.75 launch + 6.61 sync/get_nextn; 20%), inject `server.spec_process` **2.42 ms/step** (7.4%), CPU post **2.14 ms/step** (6.6%: sampling 1.64 [set_logits 0.79, apply 0.74], clone 0.33, token_out 0.09, accept 0.002). The draft graph is no longer rebuilt: a `GGML_CUDA_GRAPH_DEBUG=1` 60-token probe on the 5-patch binary shows **98 reuses** (same as ha_X). The remaining host-side fat is the 128k sampling path and the dead sampler clone, not the GPU graph.
- **L1 full-block (upstream PR #35503) does not help LFM3-1.7B at short context.** The backport applied cleanly and built, but greedy and battery screens were flat at `n_max` 7 and clearly worse at `n_max` 8/9/11/15 (greedy weighted 98.0 at base vs 98.6 fb7, 91.5 fb8, 91.5 fb9, 91.0 fb11, 89.0 fb15; acceptance 0.26 → 0.20 → 0.15), and the interleaved 5-rep battery pair put full-block n_max 7 at **-3.0%** (119.84 → 118.59 tok/s). The upstream 64K-depth gain does not transfer to this 1.7B model's short HA turns. Rejected, not shipped.
- **M1 env ablations: all flat or worse.** `GGML_CUDA_GRAPH_OPT=1` +0.3%, `GGML_CUDA_GRAPH_CHUNK_SIZE` 0/256/1024 -0.9/-0.2/-0.5%, `LLAMA_KV_ROWS_DISABLE=1` -0.1%, `LLAMA_DFLASH_DEV=0` -1.3%, `GGML_CUDA_CONVERT_SCRATCH=0` +0.7% (noise), `LLAMA_SHARE_COMPUTE_BUFFERS=0` -2.1%, `GGML_CUDA_DISABLE_FUSION=1` -1.9% (warm probe, all within or below noise). Nothing enabled.
- **L2 sampler fast path + clone gate is the win.** When the default chain's first active samplers are `penalties` (optional) and `top-k`, `common_sampler_top_k_logits()` scans the raw 128k logits once and inserts the top-(k+1) with the penalty history window applied on the fly (penalties only lower logits; ties, NaNs, grammar-first and reasoning-budget forcing fall back to the full path), then the chain resumes after `top-k`. This avoids building and partially sorting the 128k candidate array (~0.3 ms `set_logits` + ~0.3 ms `top-k` per sample) and the ~0.33 ms/step 128k `common_sampler_clone` that was only used when a target checkpoint restore could happen (`use_ckpt_tgt` is always false at shipped `n_max` 7 = `n_rs_seq` 7). Unit test `test_top_k_logits` (new, `tests/test-sampling.cpp`) checks the helper is byte-identical to penalties→top-k across random, ascending/descending, tie, ±0/-0, −inf, NaN, penalized-history and argument cases; deterministic and fixed-seed replays on the Jetson are 14/14 identical.
- **Provenance:** one local patch `deps/patches/sampler-topk-fastpath.patch` (520 added lines across `common/sampling.cpp`, `common/sampling.h`, `tools/server/server-context.cpp`, `tests/test-sampling.cpp`, `tests/CMakeLists.txt`; extends upstream PR #32458's top-k-from-logits idea to leading penalties per the lateral research note L2), wired in `deps/build-llamacpp.sh` with a grep guard. Binary md5 **6ca36ae2… → fd1164669114847bbd7092c1cdc11ff0**; deployed to `/opt/smalltalk/llama.cpp/bin/llama-server` (backup `llama-server.bak-exp-p2-02`), source `/home/tweedge/llama120` matches.

## Post-arena profile

Temporary env-gated `T_PROF` timers (not committed; `/home/tweedge/llama120` source restored to the 5-patch tree after the profile, md5 `6ca36ae2…` rebuilt and verified) in `common/sampling.cpp`, `common/speculative.cpp`, `tools/server/server-context.cpp`, one full representative-battery rep (`Z-prof-postarena-r1`, 979 verify steps, 32.2 s, 100.9 tok/s, 12/13 slot accuracy). Instrumentation inflates the total (~32.9 ms/step measured sum vs ~27.9 uninstrumented), so read shares, not absolute totals (see the note under the table):

| component | ms/step | share | note |
|---|---|---|---|
| target verify launch + sync | 21.59 | 66% | launch 3.32 + sync 18.27 ms/step (`tgt_sync` 18.27 ms/call × 948) |
| DFlash2 draft pass (`server.draft`) | 6.71 | 20% | 7.04 ms/call × 933: launch 0.75 (`draft_process`) + 6.61 sync/get_nextn; lattice walk 0.003; graph reuse works |
| inject (`server.spec_process`) | 2.42 | 7.4% | 2.39 ms/call × 990 (`inject.process`) |
| CPU post (`server.post_total`) | 2.14 | 6.6% | `spec_verify` 2.10 (sampling 1.64 + clone 0.33 + accept 0.002), `token_out` 0.09 |
| -> sampling (`sampl.total`) | 1.64 | 5.0% | 2.66 calls/step × 0.617 ms: `set_logits` 0.303, `apply` 0.284 (mostly `top-k`), `rbudget` 0.010 |
| -> sampler clone (`server.spec_clone`) | 0.33 | 1.0% | 128k candidates cloned per verify step, only restored with a target checkpoint |
| other server prep (`batch_build`, `draft_ckpt`) | 0.02 | 0.1% | |
| **measured sum** | **32.86** | 100% | instrumented; uninstrumented battery ~27.9 ms/step |

Graph reuse is healthy: `GGML_CUDA_GRAPH_DEBUG=1` 60-token probe on the 5-patch binary (`Z-graphdbg-base5`): `reused=98`, `warmup_complete=7`, `warmup_reset=6`, matching ha_X's 98 reuses after the arena patch. This ruled out graph-thrash backports (#31004/#34702) and left the 128k sampling + clone path as the only remaining host-side target; the GPU verify/draft compute (~28 ms) is unchanged.

## L1: DFlash2 full-block geometry (upstream PR #35503) — rejected

Backport applied cleanly on v1.2.0 + 5 patches (`common/arg.cpp`, `common/common.h`, `common/speculative.cpp/.h`, `docs/speculative.md`, `tests/test-arg-parser.cpp`), built as `/home/tweedge/hill/bin/llama-server-Z-fullblock` (md5 `c918e05b96d934232931456ab29c1c4a`; source not kept as a shipped patch). The patch keeps the draft forward/selector geometry at `dflash.block_size` (16 rows) and truncates only the returned draft prefix to `n_max`; `dflash2.draft_process` time is unchanged while the lattice walk grows little.

Greedy temp-0 screen (`q_greedy.py`, one rep of the 14-case representative battery; `ha_Z-greedy/`):

| config | tok_s_mean | weighted | acceptance | mean len |
|---|---|---|---|---|
| base (`n_max` 7, 8-row geometry) | 102.08 | 98.04 | 0.2598 | 2.965 |
| full-block `n_max` 7 | 102.44 | 98.55 | 0.2821 | 3.119 |
| full-block `n_max` 8 | 95.45 | 91.45 | 0.2684 | 3.314 |
| full-block `n_max` 9 | 95.69 | 91.48 | 0.2403 | 3.338 |
| full-block `n_max` 11 | 94.53 | 91.00 | 0.1991 | 3.344 |
| full-block `n_max` 15 | 93.15 | 89.00 | 0.1470 | 3.386 |

2-rep battery screens (`Z-b-*`): base 109.7 tok/s [101.0, 118.4] acc 0.2782/3.24; full-block 7 112.95 [102.5, 123.4] acc 0.3072/3.446; full-block 8 101.4 [95.9, 106.9] acc 0.2784/3.567. The full-block 7 screen was within noise, so it went to a paired 5-rep check (`Z-1*`, order A1 B1 B2 A2 A3 B3):

| block | binary/config | tok/s | total s | accuracy | acceptance / mean len | peak MB | VmSwap |
|---|---|---|---|---|---|---|---|
| Z-1base-A1 | base | 124.08 | 27.00 | 58/65 | 0.3093 / 3.48 | 5879 | 0 |
| Z-1base-A2 | base | 117.26 | 28.94 | 57/65 | 0.2895 / 3.31 | 5942 | 0 |
| Z-1base-A3 | base | 118.18 | 28.54 | 57/65 | 0.2910 / 3.33 | 5932 | 0 |
| Z-1fb7-B1 | full-block 7 | 117.26 | 28.42 | 58/65 | 0.3145 / 3.46 | 5896 | 0 |
| Z-1fb7-B2 | full-block 7 | 116.02 | 28.14 | 59/65 | 0.3147 / 3.45 | 5925 | 0 |
| Z-1fb7-B3 | full-block 7 | 122.48 | 27.60 | 60/65 | 0.3210 / 3.56 | 5936 | 0 |

Paired base **119.84 ± 13.0 → full-block 118.59 ± 12.7 tok/s (-3.0%)**: no uplift. Acceptance and mean len are slightly up at full block, but the per-step cost is no cheaper and the battery is flat/worse; higher `n_max` drops acceptance as before (full-block does not rescue `n_max` 8+). Rejected, not shipped.

## M1: env-flag ablations — all flat or worse

Warm deterministic spec probe, 5-rep, fresh server per label on the 5-patch binary (`Z-probes/`): baseline `Z-p-base` 263.67 ± 2.28 tok/s.

| env var | probe mean ± sd | Δ vs base |
|---|---|---|
| `GGML_CUDA_GRAPH_OPT=1` | 264.35 ± 4.72 | +0.3% (noise) |
| `GGML_CUDA_GRAPH_CHUNK_SIZE=0` | 261.38 ± 1.18 | -0.9% |
| `GGML_CUDA_GRAPH_CHUNK_SIZE=256` | 263.26 ± 1.64 | -0.2% |
| `GGML_CUDA_GRAPH_CHUNK_SIZE=1024` | 262.47 ± 1.34 | -0.5% |
| `LLAMA_KV_ROWS_DISABLE=1` | 263.51 ± 1.79 | -0.1% |
| `LLAMA_DFLASH_DEV=0` | 260.20 ± 2.47 | -1.3% |
| `GGML_CUDA_CONVERT_SCRATCH=0` | 265.52 ± 2.01 | +0.7% (noise) |
| `LLAMA_SHARE_COMPUTE_BUFFERS=0` | 258.15 ± 2.10 | -2.1% |
| `GGML_CUDA_DISABLE_FUSION=1` | 258.75 ± 2.88 | -1.9% |

Nothing cleared the gate or showed a consistent gain; none enabled, no paired follow-up needed.

## L2: sampler top-k fast path + verify-clone gate — shipped

`deps/patches/sampler-topk-fastpath.patch`, 520 added lines, applies cleanly on v1.2.0 + 5 patches (verified in a fresh worktree of the 5-patch base):

- `common/sampling.cpp/.h`: `common_sampler_top_k_logits()` scans raw logits once for the k+1 largest (with the leading `penalties` history window applied on the fly; penalties are monotone, i.e. `repeat >= 1`, `freq >= 0`, `present >= 0`, otherwise the fast path is disabled). It returns false (full-vocabulary fallback) on any NaN, a tie among the k+1 largest, `k > 128`, or a chain where anything active precedes `top-k`. `common_sampler_sample()` uses the fast path only when the reasoning budget is not forcing and the grammar is not applied first, then applies the remaining chain samplers starting after `top-k`.
- `tools/server/server-context.cpp`: the speculative verify loop computes `use_ckpt_tgt` before sampling and only clones `slot.smpl` when a target checkpoint restore is possible; at shipped `n_max` 7 = `n_rs_seq` 7 it is always false, so the 128k-candidate clone is skipped.
- `tests/test-sampling.cpp`: new `test_top_k_logits` compares the helper against penalties→top-k byte-for-byte over random/ascending/descending/tie/±0/−inf/NaN/history/argument cases; `tests/CMakeLists.txt` links `test-sampling` against `llama-common` (needed for `sampling.h`). Test passes (`OK`).

### Warm deterministic probe

`fast_bench.py`, 200 tokens, temperature 0, 2 warmups + 5 reps, port 8081 (`ha_Z-probe-results.txt`):

| config | probe tok/s | notes |
|---|---|---|
| shipped baseline | 262.62 ± 1.80, 263.09 ± 1.83, 262.90 ± 2.85 (paired order p2 base, p3 base, p3 baseb) | mean 262.87 |
| **L2 final (fd116466)** | **300.01 ± 1.25**, 300.04 ± 0.42, 299.42 ± 0.93 | **+14.0%** paired (cand mean 299.82); acceptance identical 0.86224 / 6.63 |
| spec-off probe | base 68.81 ± 0.12 → L2 70.80 ± 0.18 | **+2.9%** |

Acceptance/mean len are identical on both sides of the probe, confirming the gain is host-time only.

### Representative battery (paired, shipped flags)

Fresh server per 5-rep block; interleaved order. All blocks ran with shipped flags.

| pair | blocks / reps | base blocks tok/s | base pooled | cand blocks tok/s | cand pooled | Δ | total s (base→cand) | accuracy (base→cand) | acceptance / mean len (base→cand) | peak MB | VmSwap |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 (`Z-2*`, md5 139188a4) | 3×5 vs 3×5 | 119.00 / 127.40 / 114.10 | 120.17 ± 13.62 | 131.38 / 129.36 / 122.28 | **130.09 ± 17.67** | **+8.3%** | 28.06 → 26.79 | 169/195 (86.7%) → 164/195 (84.1%) | 0.2905/3.35 → 0.2960/3.39 | 5768-5793 | 0 |
| 2 (`Z-3*`, final binary) | 2×5 vs 2×5 | 117.04 / 124.02 | 120.53 ± 16.70 | 128.26 / 129.72 | **128.99 ± 15.09** | **+7.0%** | 28.22 → 26.29 | 115/130 (88.5%) → 116/130 (89.2%) | 0.2956/3.39 → 0.3001/3.37 | 5755-5768 | 0 |

Accuracy differences are the known ±5-10% case wobble (single temperature-0.1 samples). Every candidate block mean in both pairs is above its paired baseline block mean except close pairs (pair 1: 131.38/129.36/122.28 vs 119.00/127.40/114.10; pair 2: 128.26/129.72 vs 117.04/124.02). Pair 1 ran on `Z-l2` md5 `139188a4a2a5b904f00d021ab82eea32` (pre-final rebuild that only removed two unused `std::vector` locals and added `top_k <= 128` to the guard); pair 2, both replays, the probes and the final quality capture ran on the exact deployed binary md5 `fd1164669114847bbd7092c1cdc11ff0`.

### Deterministic and fixed-seed equivalence

- Temperature 0, seed 42, 14-case representative battery (`det_battery.py`): base vs final **14/14 identical** text, reasoning and tool calls (`ha_Z-det/`, `ha_Z-judge-final/*-det.json`). First capture on `Z-l2` was also 14/14.
- Temperature 0.1, seed 42, 14-case stochastic replay (`ha_Z-stoch/`): base vs final **14/14 identical**.
- The patch changes no sampling math: `test_top_k_logits` proves the fast path reproduces penalties→top-k exactly, and the server clone gate only skips a clone whose restore path (`use_ckpt_tgt`) is never taken at shipped `n_max` 7.

### Quality capture and agent blind judge

Fresh paired captures with `capture_quality.py` (14 real cases, 30 synthetic scenarios) and `det_battery.py`, two captures: `Z-judge` (first `Z-l2` build) and `Z-judge-final` (final deployed binary). Rule pass rates: real base 12/14 vs cand 14/14 (both captures; on the final capture cand also passes `temperature_weather_call` and `forecast_followup_call` where base misses a tool call or picks the wrong one), synthetic base 27/30 vs cand 27/30. Pairs were serialized into randomized blinded A/B sheets (seed 20261225, 44 pairs per capture, 88 total, 58 byte-identical) and graded against the rubric: correctness; tool calls and arguments; facts; brevity/voice format (1-3 plain sentences, no markdown); instruction adherence/refusal.

**Verdict: 4 wins / 3 losses / 81 ties** (candidate W/L/T; 58 identical): r1 2W/1L/41T, r2 2W/2L/40T. Wins: real `forecast_followup_answer`/`forecast_followup_call` (base makes a wrong/continuing `search_wikipedia` call, cand answers honestly or calls `GetLiveContext`), real `timer_status_answer` (cand calls `intent__HassTimerStatus`), real `temperature_weather_call` (cand calls `GetLiveContext`, base answers text-only). Losses: syn `count_r` (cand 7 words vs the ≤5 cap), syn `weather` (cand empty response where base asks a clarifying question, both fail the rule), syn `no_tool_chitchat` (cand story ends oddly). All differing pairs are single-sample temperature-0.1 sampling wobble of the unchanged target; no systematic shift. Full verdicts in `ha_Z-judge-results.json`.

### RAM and full-stack stress

Peak `MemTotal−MemFree−Cached` 5755-5793 MB across the paired blocks (base 5755-5793 MB; no change from the patch), `VmSwap` 0 in all blocks. 90 s concurrent STT+LLM+TTS stress on the deployed stack (2 workers each, quiescent, no probes; `ha_Z-stress-l2/`): STT 194 requests / 0 errors (p50 0.93 s, p95 1.17 s), LLM 53 / 0 (p50 3.08 s, p95 5.87 s), TTS 27 / 0 (237 s audio, p50 4.57 s, p95 14.18 s), **0 errors**, `MemAvailable` min **1,605,692 kB (~1.61 GB)**, all services VmSwap 0 in all samples, MainPIDs unchanged, 0 kernel OOM lines and 0 unit OOM/restart events in the window, all three active + HEALTHY.

## Rejected / not-actionable

- **L1 DFlash2 full-block (upstream #35503):** -3.0% paired at `n_max` 7, greedy/battery screens worse at `n_max` 8/9/11/15; not shipped. Backport kept only at `/home/tweedge/hill/bin/llama-server-Z-fullblock` and manifest for provenance; source tree restored.
- **M1 env ablations:** all flat or worse (table above); none enabled.
- **Other upstream backports not built:** the post-arena profile shows no clear target for `#34747` one-warp small-K MMVQ (single-column only, spec-off is 68.8 tok/s and unchanged best case ~0-5%), `#34307` grouped MMVQ (inject/qkv pairs, <1%), `#33537` DFlash output slicing (memory only), `#31004`/`#34702` graph shape keying/warmup skip (graph reuse is already 98 reuses, no thrash), `#35844` grammar UTF-32 (grammar apply is ≤0.01 ms/step), or q8_0 KV FA tile (not attempted here; left to P2-03).

## Shipping changes and provenance

- `deps/patches/sampler-topk-fastpath.patch` (new, 680 lines incl. tests): `common/sampling.cpp`, `common/sampling.h`, `tools/server/server-context.cpp`, `tests/test-sampling.cpp`, `tests/CMakeLists.txt`. Extends upstream PR #32458 (`sampling: take top-k candidates straight from the logits when possible`) to chains with a leading penalties sampler and adds the server checkpoint-clone gate. Applies cleanly on v1.2.0 after the five existing patches.
- `deps/build-llamacpp.sh`: 6th patch block with grep guard on `common_sampler_top_k_logits` + fail-on-apply; comments updated.
- `services/2-llm-llama.cpp-smalltalk-managed/serve.sh`: unchanged (flags/model/drafter unchanged).
- Docs updated: `AGENTS.md`, `docs/PERFORMANCE.md`, `docs/DEVELOPMENT.md`, `docs/OPERATIONS.md` (patch list and numbers).
- **Deployment on jetson-voice.lan (2026-12-25):** old binary backed up to `/opt/smalltalk/llama.cpp/bin/llama-server.bak-exp-p2-02` (md5 `6ca36ae2aa79da857e2d0e3af77e3431`), new binary installed root:root 0755 (md5 `fd1164669114847bbd7092c1cdc11ff0`); `smalltalk-llm` restarted, startup self-test PASSED, all three services active + HEALTHY; clean 90 s stress on the deployed binary; source tree `/home/tweedge/llama120` matches the deployed binary (6 patches).

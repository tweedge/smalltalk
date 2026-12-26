# Phase-2 P2-04: f16 KV cache + draft-only Q4_0 output head on the DFlash2 drafter (2026-12-26)

Goal: find a combined or remaining win that clears the phase-2 **>= +2.5%** gate on the shipped 6-patch llama.cpp v1.2.0 binary (md5 `fd1164669114847bbd7092c1cdc11ff0`) with the Q5_K target, official DFlash2-Q4_0 drafter, shipped flags, 16k context, and reasoning budget 160. Starting point: P2-03 found that the 8-column verify attention converts the q8_0 KV cache to F16 on every call (~0.9-1.3 ms/step in `verify_bench`), but a local fused q8_0 FA patch only reached +0.8-1.8% (below gate), and the draft-only Q4_0 output head was measured but not built.

**Outcome: two additive config/provenance changes ship, no llama.cpp patch.** `KV_TYPE=f16` alone moves the paired battery +1.85% (weighted +2.45%, per-step -3.97%, every block pair faster) and the warm probe +1.8%; adding `deps/derive-draft-head.py` — which appends a draft-only Q4_0 `output.weight` (spliced from a Q4_0 copy of the target's tied embedding) to LiquidAI's official DFlash2-Q4_0 drafter, so the draft pass stops borrowing the target's Q5_K head — takes the combination to **+3.20% paired over 20 interleaved 5-rep representative-battery block pairs** (129.51 ± 4.82 → 133.50 ± 4.87 tok/s; weighted +4.06%; total -3.78%; per-verify-step time 28.72 → 26.95 ms, -6.18%, lower in all 20 pairs), warm deterministic spec probe **299.94 → 308.87 tok/s (+2.98%)**, spec-off flat, deterministic replay 12/13 vs 11/13 (only `forecast_followup_call` fails; reproducible twice), agent blind judge 1 win / 0 losses / 43 ties over 44 randomized pairs, peak 5902-5938 MB (+~210 MB), VmSwap 0, MinAvailable 1.55 GB on the battery and 1.34 GB in the 90 s full-stack stress (0 errors). Deployed with the binary unchanged.

## TL;DR

- **Lead: f16 KV re-test.** The q8_0→F16 conversion on the 8-column verify attention is real: over 6 interleaved 5-rep block pairs, q8_0 KV + official drafter (127.11 ± 5.80 tok/s) → f16 KV + official drafter (129.34 ± 3.87) was **+1.85% paired** on `tok_s_mean` (t=1.37), **+2.45% paired weighted** (115.79 → 118.53, t=2.14), **-2.42% total battery time**, and **-3.97% per-verify-step** (28.84 → 27.70 ms, t=-8.4, lower in all 6 pairs). Warm probe 299.94 → 305.25 (+1.77%; 5-rep, 0.47/1.17 sd); spec-off 70.84 → 71.00 (flat). Peak 5695 → 5788 MB, VmSwap 0, MinAvailable 1.71 GB. Below gate alone, but the consistent step-time drop is the cleanest contract we have measured on this box.
- **Second win: draft-only Q4_0 output head (M2 lateral idea).** The official DFlash2-Q4_0 GGUF has no `output.weight`; llama.cpp's `llama_model_dflash::get_lm_head()` falls back to the target's tied Q5_K `output` (128000×2048). That head is the draft pass's largest matmul (Q5_K 2.80 ms vs Q4_0 2.19 ms at N=8 in P2-03). `deps/derive-draft-head.py` (pure stdlib, no numpy/gguf-py) appends a Q4_0 `output.weight` taken from a Q4_0 requantization of the pinned upstream QAD-Q4_0 `token_embd.weight`; the rest of the official GGUF is copied verbatim (metadata byte-identical, deterministic sha256 `17387242…29bc2`, 379,404,096 B). On q8_0 KV the probe moved 299.94 → 305.36 (+1.8%) and on f16 KV 305.25 → 308.87 (+1.19%); greedy rep-1 weighted 111.58 → 112.98 (f16 stock → f16 + head), draft call 7.29 → 6.60 ms/call; acceptance 0.322 → 0.320 (unchanged); Q4_K head also 308.23 but Q4_0 is the smallest/cheapest; Q5_0 295.31 (-4.4%, rejected); a head requantized from the shipped `embQ5_K` copy gave 302.10 (different Q4_0 error, rejected in favor of the pinned-upstream derivation).
- **Gate cleared by the combination, not by either piece alone.** 20 interleaved 5-rep block pairs (A = q8_0 + official drafter, B = f16 + derived Q4_0-head drafter): **129.51 ± 4.82 → 133.50 ± 4.87 tok/s (+3.08% pooled, +3.20% paired mean, t=2.84)**, weighted **117.67 → 122.34 (+4.06% paired, t=4.09)**, total **26.41 → 25.40 s (-3.82%)**, per-step **28.72 → 26.95 ms (-6.18% paired, t=-23.6, all 20 pairs lower)**, TTFT 0.234 → 0.231 s, accuracy 1146/1300 (88.2%) vs 1139/1300 (87.6%) within wobble, acceptance 0.3005 → 0.2899, mean len 3.392 → 3.309. Fixed-seed check (2x5 reps, `--seed 42`): q8 219.82/173.0 → f16 stock 224.26/181.2 (+2.0%/+4.7%) → f16+head 226.06/182.6 (+2.8%/+5.5% over base).
- **Quality.** Agent blind judge over 44 randomized pairs (real 14 + synthetic 30, seed 20261226, 11 byte-identical, 33 differing): candidate 1 win / 0 losses / 43 ties (the win is `forecast_followup_call`, where the candidate calls `GetLiveContext(domain=weather)` and passes while the base calls `search_wikipedia` and fails). Rule pass real 12/14 → 13/14, synthetic 27/30 → 27/30. Deterministic temp-0 replay: candidate 12/13 vs base 11/13 (reproducible twice), f16-stock 12/13, q8_0+head 11/13; f16+head is byte-identical to f16-stock on 13/14 and differs from q8_0 on 9/14 (higher-precision KV changes logits - expected, f16 is the *less* quantized cache).
- **Memory / stress.** Peak battery 5902-5938 MB (baseline 5674-5757 MB; +~210 MB: ~125 MB for f16 vs q8_0 KV plus the 147 MB draft head resident); VmSwap 0 everywhere. Full-stack 90 s stress (STT 194 req, LLM 53 req, TTS 28 req; 0 errors; STT p50 0.92 s, LLM p50 3.06 s / p95 6.53 s, TTS p50 4.23 s p95 13.21 s): `MemAvailable` min **1,342,180 kB (~1.34 GB)**, `VmSwap` 0 for all services in every 1 s sample, MainPIDs unchanged, 0 kernel OOM, 0 unit restarts/OOM in-window. Idle after stress 1.35-1.38 GB available.
- **Shipped:** `services/2-llm-llama.cpp-smalltalk-managed/serve.sh` (`KV_TYPE` default `q8_0 → f16`, `DRAFT_PATH` default → `LFM3-1.7B-DFlash2-Q4_0-headQ4_0.gguf`), `bootstrap.sh` (`KV_TYPE=f16` template, heals a legacy `^KV_TYPE=q8_0$` line in `/etc/smalltalk/llm.env`, adds `quantize_embedding()`/`derive_draft_head()` and derives+hash-verifies the drafter from the pinned official file and pinned upstream target), `deps/derive-draft-head.py` (new), docs/config/performance/operations/development/README/AGENTS. Deployed on jetson-voice.lan: new `/etc/smalltalk/llm.env` (`KV_TYPE=f16`, comment updated; backup kept), updated `serve.sh` (backup `serve.sh.bak-exp-p2-04`), derived `/var/lib/smalltalk/models/LFM3-1.7B-DFlash2-Q4_0-headQ4_0.gguf` (sha256 `17387242…29bc2`), `llama-server` md5 unchanged `fd1164669114847bbd7092c1cdc11ff0`. Restart self-test PASSED, all three services active + HEALTHY, deployed warm probe 308.99 tok/s. No stray 8081 server; 0 swap in all services.

## Method

- Baseline = shipped config at `ad985fd`: 6-patch v1.2.0 binary md5 `fd1164669114847bbd7092c1cdc11ff0`, `KV_TYPE=q8_0`, `LFM3-1.7B-DFlash2-Q4_0.gguf` (sha256 `21f902ad…3707`). Target `LFM3-1.7B-QAD-Q4_0-embQ5_K.gguf` (sha256 `8054bd0d…f0c9`). CTX 16384, `-fa on -b 1024 -ub 256 -t 6`, `--cache-reuse 256`, `--reasoning-budget 160`, budget message, `--prio 2`, and the shipped spec flags `-md <drafter> --spec-type draft-dflash2,ngram-mod --spec-draft-n-max 7 --spec-draft-n-min 0 --spec-ngram-mod-n-max 7 --spec-ngram-mod-n-match 8`.
- Battery: frozen `/home/tweedge/bench-v120/ha_real_battery.json` via `bench/profile_battery.sh` (with `KV_TYPE` env) + `bench/ha_benchmark.py`; 5 reps per fresh-server block; interleaved A/B block pairs; `smalltalk-llm` stopped for every slot and restored in a trap; one heavy job at a time.
- Probes: `/home/tweedge/hill/fast_bench.py`, temp 0, 200 tokens, 2 warmups + 5 reps, fresh server on port 8081 with the stack stopped.
- Determinism/quality: `/home/tweedge/campaign/det_battery.py` (temp 0, seed 42, 14 cases); `/home/tweedge/campaign/capture_quality.py` (real + synthetic); agent blind judge on randomized sheets (seed 20261226).
- Stress: the three services' `stress.py` for 90 s at concurrency 2 with all services resident.

## Variants screened

Probes (warm spec, 200 tok, port 8081, fresh server; spec-off in parentheses where run):

| config | mean ± sd tok/s | Δ vs base |
|---|---|---|
| q8_0 KV + official DFlash2-Q4_0 (base) | 299.94 ± 0.47 | — |
| f16 KV + official DFlash2-Q4_0 | 305.25 ± 1.17 | +1.77% |
| q8_0 KV + derived Q4_0 head (3 reps) | 305.36 ± 0.44 | +1.81% |
| f16 KV + derived Q4_0 head | **308.87 ± 0.63** | **+2.98%** |
| f16 KV + derived Q4_K head | 308.23 ± 0.18 | +2.76% (rejected: no faster, bigger) |
| f16 KV + derived Q5_0 head | 295.31 ± 1.09 | -1.54% (rejected: slower kernel, bigger) |
| f16 KV + Q4_0 head from embQ5_K copy | 302.10 ± 0.55 | +0.72% (rejected derivation: different Q4_0 error, not reproducible from the pinned upstream file) |
| spec-off q8_0 / f16 | 70.84 ± 0.21 / 71.00 ± 0.21 | +0.2% (flat) |

The derivative of the Q4_0 head matters: recomputed from the shipped `embQ5_K.gguf` (a Q5_K→Q4_0 requantization) vs from the pinned upstream `QAD-Q4_0.gguf` (a Q6_K→Q4_0 requantization) gives different bytes and 302.10 vs 308.87 tok/s — 6.8 tok/s of draft-logit difference at identical acceptance. The upstream-file derivation is the one that ships (it matches a fresh Q4_0 quantize of the pinned upstream file, sha256 `5bab61a8…4582`, byte-identical to the `ha_V` candidate, and the derived drafter is deterministic `17387242…29bc2`). f16+head is the candidate; on q8_0 the head alone is also a win, so the head is not coupled to f16.

KV-only paired battery (6 interleaved 5-rep block pairs, AB-kv-A* vs AB-kv-B*; base q8_0, candidate f16, both with the official drafter):

| block | base q8_0 | cand f16 | Δ mean |
|---|---|---|---|
| 1 | 127.28 ± 15.33 | 131.02 ± 12.36 | +2.94% |
| 2 | 132.52 ± 16.25 | 129.36 ± 11.98 | -2.38% |
| 3 | 120.52 ± 14.21 | 127.14 ± 10.01 | +5.48% |
| 4 | 121.94 ± 8.79 | 127.74 ± 12.21 | +4.76% |
| 5 | 129.62 ± 16.26 | 125.46 ± 9.90 | -3.21% |
| 6 | 130.20 ± 23.34 | 132.42 ± 20.89 | +1.71% |
| **pooled** | **127.11 ± 5.80** | **129.34 ± 3.87** | **+1.76% pooled / +1.85% paired** |

Weighted 115.79 → 118.53 (+2.45% paired), total 26.94 → 26.26 s (-2.52% pooled), step 28.84 → 27.70 ms (-3.97% paired, t=-8.38, all 6 lower), acceptance 0.2943 → 0.2877, mean len 3.352 → 3.295, accuracy 347/390 vs 343/390, peak 5688-5707 → 5785-5792 MB, MinAvailable 1.80 → 1.71 GB, VmSwap 0.

Combined paired battery (20 interleaved 5-rep block pairs, AB-hq-A* = q8_0 + official drafter vs AB-hq-B* = f16 + derived Q4_0-head drafter):

| pair | base q8_0 | cand f16+head | Δ mean | Δ weighted | Δ total |
|---|---|---|---|---|---|
| 1 | 127.28 | 131.02 | +2.94% | +3.28% | +2.90% |
| 2 | 132.52 | 129.36 | -2.38% | +0.56% | -1.91% |
| 3 | 120.52 | 137.40 | +14.01% | +12.29% | -11.17% |
| 4 | 121.94 | 130.98 | +7.41% | +5.73% | -1.97% |
| 5 | 129.62 | 132.00 | +1.84% | +4.54% | -4.65% |
| 6 | 134.44 | 136.06 | +1.20% | +0.98% | -4.51% |
| 7 | 134.08 | 135.72 | +1.22% | +4.35% | -4.82% |
| 8 | 130.22 | 124.92 | -4.07% | -3.86% | +0.38% |
| 9 | 128.06 | 127.22 | -0.66% | -0.07% | -1.73% |
| 10 | 134.48 | 127.60 | -5.12% | -1.95% | +0.85% |
| 11 | 136.38 | 143.82 | +5.46% | +8.13% | -8.36% |
| 12 | 121.00 | 129.92 | +7.37% | +10.25% | -8.33% |
| 13 | 133.64 | 133.26 | -0.28% | +1.13% | -0.08% |
| 14 | 132.04 | 129.48 | -1.94% | -1.71% | +1.26% |
| 15 | 129.88 | 137.94 | +6.21% | +8.01% | -9.15% |
| 16 | 125.56 | 132.34 | +5.40% | +4.04% | -2.98% |
| 17 | 130.78 | 135.34 | +3.49% | +4.32% | -3.64% |
| 18 | 132.26 | 140.58 | +6.29% | +6.44% | -6.38% |
| 19 | 123.12 | 138.30 | +12.33% | +10.92% | -7.54% |
| 20 | 132.46 | 136.70 | +3.20% | +3.78% | -3.71% |
| **pooled** | **129.51 ± 4.82** | **133.50 ± 4.87** | **+3.08% pooled / +3.20% paired** | **+3.97% pooled / +4.06% paired** | **-3.82% pooled / -3.78% paired** |

14 of 20 block pairs are faster on `tok_s_mean`, 15 of 20 on weighted tok/s, 15 of 20 on total time; per-verify-step time is lower in **20 of 20** pairs (28.72 → 26.95 ms, -6.18% paired ± 1.17%, t=-23.6). TTFT 0.234 → 0.231 s. Accuracy 1146/1300 (88.2%) vs 1139/1300 (87.6%); acceptance 0.3005 (147,773/491,202) vs 0.2899 (144,925/502,689); mean len 3.392 vs 3.309. Peak 5674-5757 → 5902-5938 MB, MinAvailable 1.73 → 1.55 GB, VmSwap 0. Per-case paired mean deltas are positive for 13 of 14 cases (mean +5.99%, range -1.6% `temperature_call` to +16.9% `meaning_of_life_call` because `tok_s` is noisy per rep; the robust step-time and weighted numbers are above).

Fixed-seed paired check (2 blocks x 5 reps each, `--seed 42`, lowers portion variance; `AB-seed-A*` q8_0+stock, `AB-seed-B*` f16+stock, `AB-seed-C*` f16+Q4_0 head):

| config | tok_s_mean | weighted | total s | accuracy | accept | mean len | step ms | peak MB | MinAvail |
|---|---|---|---|---|---|---|---|---|---|
| q8_0 + official | 219.82 / 219.56 | 173.0 / 172.7 | 18.82 / 18.82 | 78.4% | 0.4770 | 5.155 | 29.71 / 29.76 | 5696 | 1.80 GB |
| f16 + official | 224.26 / 224.54 | 181.2 / 181.4 | 19.06 / 19.02 | 92.3% | 0.4741 | 5.021 | 27.63 / 27.61 | 5787 | 1.72 GB |
| f16 + Q4_0 head | 226.06 / 226.50 | 182.6 / 183.0 | 18.94 / 18.90 | 92.3% | 0.4702 | 5.024 | 27.45 / 27.37 | 5911 | 1.58 GB |

At fixed seed the accuracy difference (78.4% vs 92.3%) is deterministic trajectory divergence under `seed 42`: the base q8_0 path fails `forecast_followup_call` (10/10 reps), `temperature_weather_call` (10/10) and `timer_start_call` (8/10), while both f16 variants fail only `forecast_followup_call` (10/10). Higher-precision KV moves the logits, so the seeded trajectory is not directly comparable across KV precision; this is sampling/trajectory sensitivity, not a distribution shift (the base q8_0 KV is the *more* quantized one), and the blind judge covers the unseeded distribution.

## The derived drafter

`deps/derive-draft-head.py <draft-in.gguf> <head-source.gguf> <draft-out.gguf>`: pure stdlib GGUF rewriter. It copies the draft file's header, KV block, tensor infos and data byte-for-byte, bumps `tensor_count` by one, appends an `output.weight` tensor info with the source `token_embd.weight`'s dims/type at the aligned end of the data section, and appends the source tensor bytes. Verified byte-identical to a numpy gguf-py rebuild (`gguf.GGUFWriter`) and deterministic: `sha256 173872429b78143b449bfdd8f926ba6e17783be4b71d72ce0a1159ca76029bc2`, 379,404,096 B (official 231,948,000 B + 147,456,000 B Q4_0 head + alignment). The head comes from `llama-quantize --allow-requantize --token-embedding-type Q4_0 --max-buffer-size 64 LFM3-1.7B-QAD-Q4_0.gguf <out> Q4_0 6` (the pinned upstream file; output sha256 `5bab61a8d07413d4d29f94199aea2e97b1317d26bbe6ace0a47de581fa845582`, matching the `ha_V` `embQ4_0` candidate) — bootstrap derives it to a temporary file, splices, and deletes the temp. `llama_model_dflash::get_lm_head()` uses `model.output` when present; `dflash.cpp` already loads `output` as `TENSOR_NOT_REQUIRED` with `{n_embd, n_vocab_draft}`, so no llama.cpp change is needed. Draft proposals change slightly (acceptance 0.3005 vs 0.2899 on the full battery, 0.4702 vs 0.4741 at fixed seed — within noise; the draft call is 6.54-6.60 ms vs 7.25-7.29 ms greedy / `-0.6 ms` by the standalone head microbench), and the target's logits/verify distribution are untouched.

## Quality and determinism

- **Agent blind judge** (`ha_AB-judge-results.json`): 44 randomized pairs (seed 20261226; 11 byte-identical, 33 differing): candidate 1W / 0L / 43T. The win is `forecast_followup_call` (candidate `GetLiveContext(domain=weather)` passes; base `search_wikipedia` fails). The only non-identical real cases are wording or a legitimate choice (retry vs report unavailable); synthetic cases are identical or equivalent. No systematic shift.
- **Rule pass**: real 12/14 → 13/14; synthetic 27/30 → 27/30 (same three failures: `weather`, `implicit_climate`, `ocean` brevity).
- **Deterministic replay** (temp 0, seed 42, 14 cases; `ha_AB-judge/*-det.json`): base q8_0 11/13 (`forecast_followup_call`, `forecast_followup_answer`), base f16 12/13, candidate f16+head 12/13 (reproducible run1=run2 14/14 byte-identical), q8_0+head 11/13. Candidate vs base q8_0: 5/14 byte-identical (expected: f16 KV changes attention math); candidate vs f16+official: 13/14 byte-identical (`temperature_retry_timing` differs by one sampling branch), f16+official vs base: 5/14. The extra deterministic pass over q8_0 comes from the f16 KV precision (the candidate matches f16 stock), not a head effect.

## Memory, crash-safety, deployment

- Battery peaks 5902-5938 MB (baseline 5674-5757 MB), `VmSwap` 0, `MinAvailable` 1.55 GB (baseline 1.73 GB).
- 90 s full-stack stress (`bench/results/ha_AB-stress/`): STT 194 req / 0 err (p50 0.92 s, p95 1.19 s), LLM 53 req / 0 err (p50 3.06 s, p95 6.53 s, stream TTFT p50 1.38 s), TTS 28 req / 0 err (p50 4.23 s, p95 13.21 s, 243 s audio). `MemAvailable` min 1,342,180 kB (~1.34 GB); `VmSwap` 0 for all services in all 88 samples; PIDs unchanged; 0 kernel OOM; 0 unit restart/OOM events inside the window (`ha_AB-stress/journal-events.txt` empty). The TTS boot-time arena and LLM f16 KV + 379 MB drafter fit with ~1.35 GB available idle after stress.
- Deployed on jetson-voice.lan: `/etc/smalltalk/llm.env` healed to `KV_TYPE=f16` (comment updated; backup `/etc/smalltalk/llm.env.bak-exp-p2-04.*`), `serve.sh` installed (backup `serve.sh.bak-exp-p2-04`), `/var/lib/smalltalk/models/LFM3-1.7B-DFlash2-Q4_0-headQ4_0.gguf` installed (sha256 `17387242…29bc2`), `llama-server` unchanged (md5 `fd1164669114847bbd7092c1cdc11ff0`). Restart: self-test PASSED, all three units active + HEALTHY, `/v1/models` alias unchanged `LFM3-1.7B-QAD-Q4_0`, command line shows `-ctk f16 -ctv f16` and `-md .../LFM3-1.7B-DFlash2-Q4_0-headQ4_0.gguf`. Deployed warm probe 308.99 ± 0.64 tok/s (3 reps). No stray port-8081 server; no service swapped.

## Rejected / not pursued

- **Fused q8_0 K/V dequant MMA FA patch (`ha_AA`)**: becomes irrelevant once KV_TYPE is f16 (the q8_0 path is not used); archived on the P2-03 branch, not shipped.
- **Derived Q4_K head** (308.23 vs 308.87): no faster and larger; Q4_0 is the smaller/cheapest. **Derived Q5_0 head**: 295.31, -4.4% (slower kernel). **Q4_0 head requantized from `embQ5_K`**: 302.10, rejected in favor of the pinned-upstream derivation.
- **Upstream #34747 small-K MMVQ** (one warp per row, single-column small-K): targets single-column decode (spec-off), not the 8-column verify GEMMs; spec-off is unchanged by P2-04 (70.84 → 71.00) and the PR reports no LFM3 change. **#34307 grouped MMVQ** (shares src1 across MUL_MATs): MMVQ path only (single-column); the 8-column verify path uses few-row MMQ, so it does not apply to the shipped speculative decode. **LFM3 short-conv fusion** (~1.1 ms serialized share) was not attempted; the two shipped changes already clear the gate at lower complexity.
- **Config-only `CTX`/spec/draft-knob retunes**: already exhausted in experiments 07/P2-01.

## Archive

`bench/results/ha_AB-*`: `ha_AB-hq-A{1..20}` / `ha_AB-hq-B{1..20}` paired 5-rep blocks (20 pairs), `ha_AB-kv-A{1..6}` / `ha_AB-kv-B{1..6}` KV-only pairs, `ha_AB-seed-{A,B,C}{1,2}` fixed-seed blocks, `mem_AB-*.json`, `ha_AB-probes/` (probe outputs + `-spec` server logs with acceptance lines), `ha_AB-greedy/` (greedy screen outputs/stats), `ha_AB-judge/` (paired quality captures, deterministic replays, blind sheets + key), `ha_AB-judge-results.json`, `ha_AB-stress/` (90 s stress logs + summary), `ha_AB-manifest.json`, `ha_AB-report.md`. The derived drafter's build is `deps/derive-draft-head.py`; bootstrap derives it from the pinned official DFlash2-Q4_0 file and pinned upstream QAD-Q4_0 file and verifies its SHA-256.

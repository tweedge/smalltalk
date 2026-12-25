# Remaining non-spec/verify bandwidth gap and DFlash2 draft-context graph reuse (2026-12-25, experiment 08)

Goal: close the remaining single-column / verify-step gap on the shipped config (LFM3-1.7B-QAD-Q4_0-embQ5_K.gguf + official DFlash2-Q4_0 drafter, llama.cpp v1.2.0 + 4 local patches), without changing the target model, drafter, reasoning budget, CTX, KV type, system prompt, or spec flags. Profiled the verify step and single-column decode, then shipped **upstream PR #35740's DFlash2 inject/draft graph-arena backport** (`deps/patches/dflash2-arena-reuse.patch`) — the draft context was rebuilding its graph on every pass and never reusing CUDA graphs; fixing it clears the updated ≥ +2.5% gate: paired 6x5-rep blocks **113.29 ± 13.09 → 120.54 ± 13.23 tok/s (+6.4% pooled; the pair against the exact deployed prior binary +8.94%, the first pair +3.96%)**, warm deterministic spec probe **249.2 → 264.6 tok/s (+6.2%)**, spec-off probe unchanged **68.82 tok/s**, deterministic replay **14/14 identical**, peak 5641-5650 MB, VmSwap 0, full-stack stress 0 errors.

## TL;DR

- **Where the time goes (shipped verify step, 955 steps / rep, T_PROF instrumented build, not committed):** `server.pre_decode` 9.08 ms/step (of which `server.draft` 8.77 ms/step = DFlash2 draft pass), target verify launch 3.43 + sync 18.24 ms/step, inject `server.spec_process` 2.69 ms/step, `server.post_total` 2.22 ms/step (CPU sampling 1.73 ms/step: set_logits 0.84, top_k 0.77, penalties 0.01, sampler clone 0.33). The non-spec single-token path is 14.5 ms/token (`tgt_sync` 13.64 + launch 0.46 + post 0.65 + sampling 0.62) → 68.8 tok/s, unchanged.
- **The big hidden cost was not a kernel:** the DFlash2 draft context alternated an **inject** graph (batch of target-feature rows via `embd_row`) and a **draft** graph (token block) on every verify step, and both have `n_outputs == 0`, so both used `gf_res_prev[0]`: the draft graph was **rebuilt every draft call** (~257 µs build + 1.31 ms launch + 5.86 ms sync) and **CUDA graphs were never reused** for the draft context (0 reuses in a 60-token probe; the target graph reused 9 times). Upstream PR #35740 ("llama : separate DFlash2 inject/draft arenas and reuse schedulers across output modes") gives inject and draft separate `gf_res_prev` slots and a lazily created scheduler sharing the parent's compute buffers. Backported to v1.2.0 as `deps/patches/dflash2-arena-reuse.patch`, CUDA graph reuse jumped to **98 reuses** in the same probe, and the draft graphs stay cached.
- **Paired representative-battery result (updated ≥ +2.5% gate):** two interleaved 6-block pairs (order ABBAAB each, 5 reps per block, fresh server per block; s6 vs `/home/tweedge/hill/bin/llama-server-X-base`, s9 vs the exact prior deployed binary `llama-server-step-penalty`): pooled block means **113.29 ± 13.09 → 120.54 ± 13.23 tok/s (+6.4%)**, s6 **+3.96%**, s9 **+8.94%**. Total battery time **29.45 → 27.85 s**; TTFT 0.235 s both; acceptance 0.3005 → 0.2998, mean len 3.368 → 3.383 (flat); accuracy 350/390 (89.7%) vs 345/390 (88.5%) — within the known ±5-10% wobble. Every candidate block mean (122.18, 116.92, 121.34, 114.76, 122.88, 125.16) is at or above its paired baseline block mean (114.16, 116.42, 116.14, 103.72, 112.16, 117.14).
- **Probe:** warm deterministic spec probe (fast_bench, 200 tokens) paired runs base 246.88, 251.48 (mean 249.18) vs candidate 268.34, 261.32 (mean 264.83) = **+6.2%**; single candidate run 262.25 ± 2.01; spec-off probe 68.82 ± 0.23 (unchanged vs shipped 68.67-68.83).
- **Quality:** no arithmetic change (graph/scheduler bookkeeping only). Deterministic 14-case replay (temperature 0, seed 42) **14/14 identical** content, reasoning and tool calls. Fresh paired captures: rule pass base real 13/14, 13/14 vs cand 12/14, 12/14 (sampling wobble, same recurring cases); syn base 26/30, 27/30 vs cand 26/30, 26/30. Agent blind judge (88 randomized A/B pairs, 53/88 byte-identical): **3W / 7L / 78T**; losses are single-sample sampling wobble (markdown bullet answers on `meaning_of_life`, wrong-tool `search_wikipedia` on `forecast_followup`), wins are tool-call correctness (`temperature_weather_call`, `light_off_named`) and a cleaner story.
- **RAM / stress:** peak 5641-5650 MB (baseline 5641-5648 MB), VmSwap 0 in the stress run, 90 s concurrent STT+LLM+TTS stress (2 workers each): 195 STT / 46 LLM / 28 TTS requests, **0 errors**, `MemAvailable` min **1,516,136 kB (~1.52 GB)**, VmSwap 0 throughout, MainPIDs unchanged, no OOM/restart events; all three active + HEALTHY.
- **Other candidates tested and rejected:** see "Rejected / not-actionable".
- **Provenance:** one focused backport of upstream PR #35740 (open, authored by the same approach: separate arenas + child scheduler), adapted to v1.2.0's `sched_params`/`sched_shared_parent` and `gf_res_prev_active` naming; applies cleanly after the four existing patches on pinned v1.2.0 (`7b923e60af`), wired in `deps/build-llamacpp.sh` with a grep guard. Binary md5 **52dc9c9ed40969619748623def30ba9a → 6eb19256a0e46ab92caf245094d63870**.

## Profile: where the remaining bandwidth goes

Temporary env-gated timers (not committed): `T_PROF` build (`/home/tweedge/hill/bin/llama-server-step-prof-pen`, md5 314c9581…) and a separate `LLAMA_XPROF` build timing `build_graph`/`graph_compute`/`synchronize` per context, on the shipped 4-patch binary, one representative-battery rep (pb1, 955 verify steps) plus a 200-token warm probe (nospec, 1000 steps). Battery per-step totals (955 steps):

| component | ms/step | share | note |
|---|---|---|---|
| `server.pre_decode` | 9.08 | 42% | includes draft pass |
| -> `server.draft` (DFlash2 block) | 8.77 | 40% | DFlash2 8-token noise block + selector per verify step |
| target verify launch + sync | 21.67 | — | launch 3.43 (includes 2.0 ms of host work) + sync 18.24 for the 4-8 column verify GEMMs |
| `server.spec_process` (inject) | 2.69 | 12% | target features -> draft KV cache, 1 row/step |
| `server.post_total` | 2.22 | 10% | CPU sampling 1.73 + accept/clone |
| -> sampler clone | 0.33 | 1.5% | copies the 128k candidate vector per verify step |
| -> `set_logits` 0.84, `top_k` 0.77, penalties 0.01 | 1.62 | 7% | |

Nonspec (200-token probe): 14.5 ms/token = target sync 13.64 + launch 0.46 + post 0.65 + sampling 0.62. That is ~69 GB/s weight traffic (~79% of the 86-89 GB/s achievable read ceiling on this board), the same ceiling the exp-05 microbenchmarks measured for the Q4_0 few-row verify kernel (~77 GB/s) and Q5_K lm_head (~73 GB/s at N=1, ~67 GB/s at N=8) — the remaining gap is bandwidth efficiency, not a fixable kernel path (see rejected list).

Graph instrumentation (`LLAMA_XPROF`) exposed the draft context bug: in a 120-token spec probe the target context reused its CUDA graph on every step (sync 682 µs/call), while the **draft context ran 194 graph builds** (257 µs each), 1.31 ms launch and 5.86 ms sync per call, concluding `CUDA graph warmup reset` repeatedly. Cause: `process_ubatch` picks `gf_res_prev[n_outputs > 0]`; DFlash2's inject batch (`embd_row`, no output) and draft batch (tokens, `t_h_nextn`, no logits) both map to slot 0 and alternate, so `res->can_reuse()` fails every time. The arena backport puts them in separate slots and gives the no-output path a child scheduler, so both graphs are reused (98 graph reuses in a 60-token `GGML_CUDA_GRAPH_DEBUG=1` probe vs 9 before and 0 draft reuses).

## Representative battery (paired, shipped flags)

Interleaved paired 5-rep blocks (fresh server per block, order A1 B2 B3 A4 A5 B6 for each pair), shipped model/drafter/flags above. s6: A=`/home/tweedge/hill/bin/llama-server-X-base` (same as `llama-server-step-penalty`), B=`llama-server-X-arena`. s9: A=`llama-server-step-penalty` (prior deployed binary, md5 52dc9c9e…), B=`llama-server-X-arena-final` (same patch, md5 6eb19256…). All results in `ha_X-*`, `mem_X-*.json`, `ha_X-manifest.json`.

| config | blocks / reps | tok/s (block means) | pooled ± stdev | Δ | total s | accuracy | acceptance | mean len | TTFT s | peak MB | VmSwap |
|---|---|---|---|---|---|---|---|---|---|---|---|
| shipped baseline (4 patches) | 6 / 30 | 114.16 / 116.42 / 116.14 / 103.72 / 112.16 / 117.14 | 113.29 ± 13.09 | — | 29.45 | 350/390 (89.7%) | 0.3005 | 3.368 | 0.235 | 5641-5648 | 0 (2 transient samples 80/16 kB) |
| **arena backport** | 6 / 30 | 122.18 / 116.92 / 121.34 / 114.76 / 122.88 / 125.16 | **120.54 ± 13.23** | **+6.4%** | **27.85** | 345/390 (88.5%) | 0.2998 | 3.383 | 0.235 | 5641-5650 | 0 (1 transient 292 kB) |

Pair-wise: s6 +3.96%, s9 +8.94%. Pooled s6+s9 +6.4%; block means all above the same-pair baseline (only s6 B3 116.92 vs its A4 116.42 is a near tie). Acceptance/mean len flat, as expected (the patch changes scheduling only).

## Warm deterministic probe

`fast_bench.py`, prompt "Write a short paragraph about the history of home automation.", temperature 0, max_tokens 200, 2 warmups + 5 reps, port 8081, shipped flags, Q5_K target. Paired order base1, cand1, cand2, base2 (`ha_X-probe-results.txt`):

| config | probe tok/s | probe (no spec) tok/s |
|---|---|---|
| shipped baseline (4 patches) | 246.88, 251.48 (mean 249.18) | 68.82 (arena; shipped 68.67-68.83) |
| **arena backport** | **268.34, 261.32 (mean 264.83, +6.2%)**; single run 262.25 ± 2.01 | **68.82 ± 0.23** (unchanged) |

## Deterministic equivalence

`det_battery.py` (14-case representative battery, temperature 0, seed 42, max_tokens 256): base vs arena backport **14/14 identical** text, reasoning, and tool calls (`bench/results/ha_X-judge/base-det.json` and `cand-det.json`). The patch changes no arithmetic or sampling order: inject and draft graphs only get separate graph-result arenas and a child scheduler sharing the parent's compute buffers; the compute graph per pass is identical.

## Quality judge (agent, blind, no external LLM judge)

Fresh paired captures on port 8081 with the shipped flags: base = `llama-server-step-penalty`, candidate = arena backport; 2 runs of the 14-case representative battery and 2 runs of the 30-scenario synthetic battery (`bench/results/ha_X-judge/base-*`, `cand-*`). Rule pass: real base 13/14, 13/14 vs cand 12/14, 12/14 (`forecast_followup_*` on the cand side, `temperature_weather_call` on one base and one cand run); synthetic base 26/30, 27/30 vs cand 26/30, 26/30 (same ambiguous `weather`/`implicit_climate` scenarios, plus occasional `ocean`/`leap_year` brevity). Note run-to-run baseline self-diff is 8/14 real and 7/30 syn, candidate self-diff 11/14 and 9/30, so the sample-to-sample variation is larger than the cross-side difference.

Pairs were serialized into randomized blinded A/B sheets (seed 20261225, 88 pairs; 53/88 byte-identical in content+calls), graded against the rubric: correctness; tool calls and arguments; instruction and voice-format adherence (1-3 plain sentences, no markdown); coherence/completeness; appropriate refusal. **Verdict: 3W / 7L / 78T** (candidate W/L/T). Full per-pair verdicts are in `bench/results/ha_X-judge-results.json`.

- Wins (candidate better): real r1 `temperature_weather_call` (candidate calls `homeassistant__GetLiveContext(domain=weather)`, base text-only), syn r1 `light_off_named` (candidate calls `HassTurnOff`, base no tool call), syn r1 `no_tool_chitchat` (both pass, candidate's story has no grammar slips).
- Losses: real r1/r2 `meaning_of_life_call`/`_answer` (candidate returned markdown bullet lists, violating the plain-spoken/no-markdown rule, and once skipped `search_wikipedia`; base answered plain text), real r1/r2 `forecast_followup_call` (candidate called `search_wikipedia` where base called `GetLiveContext`; r1 answer also kept calling), syn r1/r2 `count_r`/`ocean` brevity (candidate added a clause over the word cap in r2).
- Pattern: all differing pairs are single-sample sampling wobble of the same target model; no systematic shift. Tool-call and rule outcomes vary on both sides (base also fails `temperature_weather_call` r1/r2 and the ambiguous weather scenarios). Quality preserved.

## Rejected / not-actionable

- **DFlash2 view/repeat removal (upstream #35371):** applies cleanly, improved the DFlash2-only probe ~+1.1% (82.0 → 82.9 tok/s) but on top of the arena backport paired battery delta was **-1.25%** (X-s8 blocks 119.32 → 117.83) and -2.1% in X-s4; neutral. Not shipped (`/home/tweedge/hill/bin/llama-server-X-arena-view`).
- **Q4_0 tall (32-row) tile path in mmq-few:** enabling `mmq_few_tall_supported(Q4_0)` slightly helped 6144×2048 and 2048×2048 microbench shapes but was neutral-to-worse on 7680×2048, 2048×7680, 512×2048 across 3 interleaved rounds; warm probe 249.57 vs 256.54 baseline (-2.7%). Rejected.
- **Q5_K lm_head routed to standard MMQ instead of few-row MMQ:** microbench M=128000 K=2048 N=8 2710 vs 2677 µs (slightly slower); N=1 2459 vs 2483 µs (noise). Rejected.
- **Q5_K few-row high-bit decode removed (sensitivity test):** only ~4% faster on the isolated ls LM head microbench (2688 → 2588 µs at N=8), i.e. the decoder is memory-bound; no actionable kernel win.
- **MMVQ `rows_per_block`/nwarps tuning for Q5_K single-column:** previous campaign already measured the 4-row/4-warp ORIN table as best (see docs/PERFORMANCE.md); Q5_K at N=1 runs 73.3 GB/s vs 84-88 ceiling and removing decode work saves only ~4%, so it is bandwidth-limited.
- **CPU top_k (std::partial_sort) and `set_logits` copy:** standalone microbench of partial_sort(128k, 50) 399 µs, bucket variant slower (554 µs), nth_element+sort 1427 µs; the profiled 0.77 ms/step top_k and 0.84 ms/step set_logits across ~2.9 samples/step are already close to the stdlib floor. Not worth a patch.
- **Sampling backend offload (`--backend-sampling`):** not compatible with reasoning budget (llama-server disables it; common_sampler_init falls back with warning) so not usable on this stack.
- **Graph/inject microbenchmarks:** target Q5_K lm_head at N=8 67.4 GB/s vs Q4_0 60.4 and Q8_0 84.1 GB/s — a weighted bandwidth ceiling, no kernel fix.
- **Q4_0 tall path and Q5_K MMQ tests above** were temp edits in `/home/tweedge/llama120`, restored; source tree matches the shipped 4-patch baseline + the arena patch.

## Full-stack stress test (deployed arena backport, all three services resident)

`bench/results/ha_X-stress/`: 90 s concurrent stress, STT+LLM+TTS at concurrency 2 each:

| service | requests | duration | errors | p50 / p95 |
|---|---|---|---|---|
| STT | 195 | 90.7 s | 0 | 0.91 / 1.16 s |
| LLM | 46 | 95.1 s | 0 | 3.92 / 6.76 s (stream TTFT p50 1.60 s) |
| TTS | 28 | 94.7 s (243 s audio) | 0 | 4.20 / 13.91 s |
| **combined** | 269 | 96 s | **0** | — |

`MemAvailable` bottomed at **1,516,136 kB (~1.52 GB)**; all three services' VmSwap 0 throughout; MainPIDs unchanged (llm 798579, stt 755, tts 609135); no OOM/restart journal events in the window; all three active and `/health` ok afterward.

## Shipping changes and provenance

- `deps/patches/dflash2-arena-reuse.patch` (408 lines, sha256 `980da75c…a163`) backports upstream PR #35740 (`llama : separate DFlash2 inject/draft arenas and reuse schedulers across output modes`, head `c3cc7ca84715`) adapted to v1.2.0: `gf_res_prev_active` → `gf_res_prev_valid[2]`, separate `res_idx` for output vs no-output/nextn batches, lazily created `sched_no_out` child scheduler with `sched_cur`, `sched_shareable()`, and `get_sched_cur()` at tensor-extraction sites. No `ggml-*` interface change needed (v1.2.0 already has `ggml_backend_sched_new_child`, `ggml_gallocr_new_child`, `ggml_backend_sched_synchronize`).
- `deps/build-llamacpp.sh`: 5th patch block with grep guard on `sched_no_out` + fail-on-apply, comments updated; applies cleanly on v1.2.0 after the four existing patches (verified in a fresh v1.2.0 clone with all five `git apply`d).
- `services/2-llm-llama.cpp-smalltalk-managed/serve.sh`: unchanged (flags/model/drafter unchanged).
- Docs updated: `AGENTS.md`, `docs/PERFORMANCE.md`, `docs/DEVELOPMENT.md`, `docs/OPERATIONS.md`, `README.md` (patch list, measured numbers, report pointer, rejected candidates).
- **Deployment on jetson-voice.lan (2026-12-25):** old binary backed up to `/opt/smalltalk/llama.cpp/bin/llama-server.bak-exp07` (md5 `52dc9c9ed40969619748623def30ba9a`), new binary installed root:root 0755 (md5 `6eb19256a0e46ab92caf245094d63870`); `smalltalk-llm` restarted, startup self-test PASSED, all three services active + HEALTHY, `/health` ok. Source tree `/home/tweedge/llama120` matches the deployed binary (4 patches + arena patch, md5 of `build/bin/llama-server` `6eb19256…`).
- Raw archives: `bench/results/ha_X-*` (final paired blocks s6/s9), `ha_X-probe-results.txt`, `ha_X-judge-results.json`, `ha_X-judge/` captures, `ha_X-stress/`; other paired/screening runs referenced in `ha_X-manifest.json` `other_pairs`.

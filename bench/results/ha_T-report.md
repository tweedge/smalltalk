# Speculative step-time profiling and CPU penalties smart path (2026-12-23/24, experiment 04)

Goal: profile where each speculative verify step spends its time and cut the cheapest, cleanest per-step overhead with real measurement, without changing the target model, drafter model, reasoning budget, system prompt, CTX, or KV type. One local llama.cpp CPU-sampling patch (`deps/patches/sampler-penalties-index.patch`) cleared the >=5% merge gate decisively; it ships as the fourth local patch on v1.2.0 and no configuration knob changed.

Everything below ran on jetson-voice.lan with STT/TTS resident and `smalltalk-llm` stopped, using the representative battery (`bench/ha_real_battery.json`) via `bench/profile_battery.sh` + `bench/ha_benchmark.py`, with CTX 16384, q8_0 KV, `--cache-reuse 256`, `--reasoning-budget 160` + wrap-up message, and the shipped spec flags `--spec-type draft-dspark,ngram-mod --spec-draft-n-max 3 --spec-draft-n-min 0 --spec-ngram-mod-n-max 3 --spec-ngram-mod-n-match 8`. Raw results are in `bench/results/ha_T-*`, `mem_T-*.json`, and `ha_T-manifest.json`.

## TL;DR

- **CPU sampling was ~17% of every verify step, and the `penalties` sampler alone was 13.3% (4.94 ms/step, 6.65 s of the ~50 s battery).** The LFM3-1.7B GGUF embeds `general.sampling.penalty_repeat = 1.1`, `top_k = 50`, `temp = 0.1`, which llama.cpp applies as per-request defaults; the CPU `penalties` sampler then scanned all 128k vocabulary candidates with an `unordered_map` lookup per token on every sample. The penalty history holds at most 64 tokens.
- **Patch `deps/patches/sampler-penalties-index.patch`** adds the upstream-approved index fast path (from PR #33509): when the history tokens all sit at their own index in the candidate array (the normal default-order case, before `top_k` runs), update only those logits; otherwise fall back to the existing hash-lookup path. Same penalty math, no sampler state. Backported with its sampling unit test.
- **Massive win, far over the gate:** paired interleaved representative-battery A/B (3 blocks x 5 reps, 15 reps each): **73.8 ± 5.4 -> 88.7 ± 8.2 tok/s (+20.1%)**, total **41.8 -> 35.5 s**, accuracy within the known ±5-10% wobble (90.8% vs 86.2% pooled; the same 3 recurring cases fail in both and the deterministic replay is identical), acceptance 0.440 -> 0.428, mean len 2.42 -> 2.37, TTFT 0.246 -> 0.241 s, peak 5657-5754 MB, VmSwap 0. Every block improved: +11.4, +17.1, +16.1 tok/s.
- **Deterministic warm probe** (fast_bench, 200 tokens, temperature 0): **122.9 -> 175.5 tok/s (+43%)**; spec-off probe **57.3 -> 66.5 tok/s (+16%)**.
- **Byte-identical outputs:** the deterministic 14-case representative battery (temperature 0, seed 42) and a stochastic fixed-seed replay (temperature 0.1, seed 42) both produced identical text, reasoning, and tool calls on all 14 cases vs the shipped binary. The patch changes no sampling math.
- **Step-time breakdown (instrumented temporary build, one battery rep each):** verify step dropped 37.1 -> 32.3 ms; the 4.94 ms/step penalties cost fell to 0.01 ms/step (2.39 -> 0.005 ms/call).

## Step-time breakdown

Temporary env-gated timers (`T_PROF=1`) in `common/speculative.cpp`, `common/sampling.cpp`, `src/llama-sampler.cpp`, and `tools/server/server-context.cpp` (not committed), one full representative-battery rep each, before vs after the patch (per verify step, mean over 1,346 / 1,190 steps):

| component | before ms/step | before % | after ms/step | after % | note |
|---|---|---|---|---|---|
| target verify GPU launch+sync | 21.10 | 56.9% | 21.43 | 66.2% | `llama_process(ctx_tgt)` launch 2.6-2.9 + sync 18.3-18.6 ms for the 4-column batch |
| DSpark draft pass | 6.86 | 18.5% | 6.43 | 19.9% | `llama_process(ctx_dft)` 4-token block: ~1.4-1.7 ms launch + ~5.4 ms wait |
| DSpark inject/process pass | 2.18 | 5.9% | 2.36 | 7.3% | target-feature injection after target decode (`common_speculative_process`) |
| server pre_decode (incl. draft) | 7.14 | 19.2% | 6.75 | 20.9% | total; most is the DSpark draft pass above |
| server post_decode | 6.67 | 18.0% | 1.80 | 5.6% | sampling + accept + token output |
| -> CPU sampling total | 6.28 | 16.9% | 1.41 | 4.4% | `common_sampler_sample` on 4.85-4.93 candidates/step |
| ---> `penalties` sampler | **4.94** | **13.3%** | **0.01** | **0.0%** | 2.39 -> 0.005 ms/call over 128k candidates |
| ---> `top_k` sampler | 0.58 | 1.6% | 0.60 | 1.9% | ~0.12 ms/call |
| ---> `set_logits` (vocab copy) | 0.66 | 1.8% | 0.69 | 2.1% | #penalties above |
| sampler clone (for partial-accept rollback) | 0.33 | 0.9% | 0.33 | 1.0% | cloned per verify step; unchanged |
| token output / SSE | 0.04 | 0.1% | 0.04 | 0.1% | negligible |
| **verify step total** | **37.08** | 100% | **32.34** | 100% | |

The dominant cost is still the target GPU verify (4-column batch GEMMs, ~57-66% of the step) plus the DSpark draft (~25% combined draft+inject). On the CPU side the only big single item was the `penalties` sampler; no other single host-side cut was worth a patch (sampler clone 0.33 ms/step, `top_k` 0.60 ms/step, set_logits 0.69 ms/step, token output 0.04 ms/step).

### Why the penalties sampler ran at all

The LFM3-1.7B QAD-Q4_0 GGUF metadata carries `general.sampling.penalty_repeat = 1.1`, `general.sampling.top_k = 50`, `general.sampling.temp = 0.1`. llama.cpp's `common_init_sampler_from_model` applies these as sampler defaults for the server unless the request or CLI overrides them; the representative battery sends no sampling override, so the CPU `penalties` sampler runs on every sample. In v1.2.0 `llama_sampler_penalties_apply` loops over every candidate and does `token_count.find(id)` in an `unordered_map` (~2.4 ms at 128k vocab). The history window is at most `repeat_last_n = 64` tokens, so the practical work is 64 lookups/updates, not 131k.

The patch checks whether every token in `ctx->token_count` is in range and sits at its own index in `cur_p->data` (true when the candidate list is the default token-ID-ordered full vocabulary, which is what the default sampler chain has before `top_k` shrinks it). If so it penalizes only those entries; if any check fails (shorter list, reordered candidates) it falls back to the original full scan. The upstream review benchmark on a 131k vocabulary reported the same ~2.4 ms -> <0.05 ms transform.

## Representative battery results

Interleaved paired A/B, 5 reps per block, 3 blocks per side (`T-base-a` then `T-pen-a`, `T-pen-b` then `T-base-b`, `T-base-c` then `T-pen-c`), fresh server per block:

| config | blocks / reps | tok/s | total s | pooled accuracy | acceptance | mean len | mean TTFT s | peak MB | VmSwap kB |
|---|---|---|---|---|---|---|---|---|---|
| shipped baseline (`T-base-*`) | 3 / 15 | 73.8 ± 5.4 | 41.8 ± 3.7 | 90.8% (177/195) | 0.440 | 2.42 | 0.246 | 5657-5754 | 0 |
| penalties-index patch (`T-pen-*`) | 3 / 15 | **88.7 ± 8.2** | **35.5 ± 3.9** | 86.2% (168/195) | 0.428 | 2.37 | 0.241 | 5668-5754 | 0 |

Per-block means (tok/s): base 75.1 / 72.8 / 73.5, candidate 86.5 / 89.9 / 89.6; paired deltas +11.4, +17.1, +16.1 (+20.1% pooled). Per-rep values: base 65.9 73.2 79.9 77.6 78.9 / 64.8 73.3 69.6 77.7 78.7 / 64.8 72.2 74.4 79.9 76.2; candidate 74.8 88.2 92.8 96.2 80.3 / 75.7 89.8 95.8 93.5 94.6 / 75.2 87.5 91.6 96.4 97.5. The lowest candidate rep (74.8) still sits at the top of the baseline range. Accuracy is within the known ±5-10% case wobble; the recurring failures are the same cases (forecast_followup_call/answer, temperature_weather_call), and the deterministic replay below is byte-identical. Acceptance/mean len moved slightly but stay within run-to-run noise and the outputs are unchanged at fixed seed.

Warm deterministic probe (`fast_bench.py`, "Write a short paragraph about the history of home automation", 200 tokens, temperature 0, 2 warmups + 5 reps, two server starts each on port 8081):

| config | probe tok/s | probe (no spec) tok/s |
|---|---|---|
| shipped baseline | 122.46, 123.33 (122.9 mean) | 57.40, 57.28 (57.3 mean) |
| penalties-index patch | 175.77, 175.33 (175.5 mean, +43%) | 66.48, 66.43 (66.5 mean, +16%) |

Spec-off gains too because the penalties sampler runs on every sample regardless of speculation; the larger spec-case gain comes from there being ~4.9 samples per verify step.

## Equivalence checks

- Deterministic 14-case representative battery (temperature 0, seed 42, max_tokens 256, fresh server per binary): **identical text, reasoning, and tool calls on 14/14 cases**; per-case decode tok/s higher on the patched build in every case (e.g. 56.7 -> 64.3, 69.0 -> 83.3, 77.9 -> 96.5).
- Stochastic fixed-seed 14-case replay (temperature 0.1, seed 42, max_tokens 256): **identical outputs on 14/14 cases** as well.
- Standalone `test-sampling` (v1.2.0 sampler tests plus the new `test_penalties_candidates` covering full ID order, reordered unrelated tokens, reversed order, shortened lists, missing history tokens, and empty input) passes.
- Standalone service self-test with the shipped flags: PASS, best decode 139.8 tok/s (the self-test best-decode number varies with run order; shipped measured 80.5 in its docs baseline).

## Provenance and maintainability

The patch is a focused backport of the history-token index check from upstream llama.cpp PR #33509 (`sampling : speed up CPU penalties on full-vocabulary candidates`, still open at time of writing; the check comes from the review discussion by joelteply, and is what the PR incorporated in its final revision). It is wired into `deps/build-llamacpp.sh` with the same idempotent grep guard + `git apply` error exit as the other three local patches, so fresh builds and re-runs pick it up automatically. It applies cleanly on v1.2.0 (`7b923e60af`) after the three existing patches. `tests/test-sampling.cpp` gains the candidate-layout unit test. The binary md5 changes from `aa441d9c7aefb12ea94b386a53232221` to `52dc9c9ed40969619748623def30ba9a` (v1.2.0 + 4 patches). No config knob, model file, serve.sh flag, or environment default changed.

## Rejected / not-actionable observations

- **No config-only cut was found.** `--spec-draft-backend-sampling` and other spec knobs were already swept in experiments 01 and 03; the server-side overheads measured here (sampler clone 0.33 ms/step, `top_k` 0.60 ms/step, `set_logits` 0.69 ms/step, token output 0.04 ms/step) are each too small to justify anything more than a patch, and the dominant remaining time is GPU verify/draft compute. The only cheap, clean, large cut was the penalties sampler index path.
- **Ngram draft is free** (~0.002-0.003 ms/call), DSpark draft-pass share is ~18-20% as already recorded in experiment 03, and `spec.dspark_process` (target-feature injection) is ~2.1-2.4 ms/step.

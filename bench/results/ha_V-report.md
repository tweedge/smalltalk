# LLM output-head (tied token_embd) quantization sweep (2026-12-24, experiment 06)

Goal: test whether reqantizing LFM3-1.7B QAD-Q4_0's tied input embedding/output head (`token_embd.weight`, Q6_K, 215,040,000 B = 20.6% of the target tensor bytes) down to a Q4-class or Q5-class quant gives a real representative-battery speculative gain and/or non-spec gain without quality regression, on the shipped v1.2.0 + 4-patch binary, DSpark-Q8_0 drafter, spec flags (`draft-dspark,ngram-mod`, `SPEC_N_MAX=3`, `SPEC_NGRAM_MATCH=8`), 16k q8_0 KV and reasoning budget 160. **No candidate cleared the gate with quality flat**, so `serve.sh`, `bootstrap.sh`, `deps/`, the deployed model and env defaults are unchanged; this PR archives the measurements and records the rejected sweep. Raw results are in `bench/results/ha_V-*`, `mem_V-*.json`, and `ha_V-manifest.json`.

## TL;DR

- The LFM3-1.7B GGUF ties embeddings: `token_embd.weight` is Q6_K `[2048, 128000]` (215,040,000 B), `output.weight` is absent, all 153 other weight tensors are Q4_0 and 133 are F32. Tied head bytes are 20.6% of tensor bytes, but only ~6.5% of target bytes are saved (1.0414 GB → 0.9739 GB for Q4_0/Q4_K), so the naive "-20%" bandwidth estimate does not apply — each token reads the full target once (tied matrix contributes one head read) and only the embedding rows are extra.
- Quantizing **only** `token_embd.weight` is deterministic and clean (`llama-quantize --allow-requantize --token-embedding-type <TYPE> ... Q4_0 6` from the v1.2.0 + 4-patch tree; 2-thread and 6-thread runs give byte-identical output SHA-256). A full metadata/tensor-data diff (`verify_gguf.py`) confirms only `token_embd.weight` changes type/data in every candidate; all other 286 tensors and all 46 KV entries are byte-identical and `general.file_type` stays 2 (Q4_0).
- **Measured gains match the ~6.5% byte model**, not the 20% head share. Interleaved paired 3x5-rep blocks on the representative battery: Q4_K **89.86 ± 8.28 → 94.35 ± 9.01 tok/s (+4.99%; block deltas +3.40, +5.94, +4.12)**, Q4_0 **88.13 ± 7.37 → 94.71 ± 9.83 (+7.47%)**, Q5_K **88.79 ± 7.93 (2 blocks) → 92.69 ± 9.85 (3 blocks, +4.39%)**. Pooled across all 40 shipped-baseline reps (88.94 ± 7.70 tok/s): Q4_K +6.1%, Q4_0 +6.5%, Q5_K +4.2%. Peak RAM drops 75-190 MB (Q4_K/Q4_0 5408-5480 MB vs 5531-5634 MB; Q5_K 5551-5557 MB), VmSwap 0.
- **Quality does not stay flat.** The tied matrix is both the input embedding and the output head, so requantizing it shifts every logit. Moby Dick perplexity/KL vs the shipped model (64 chunks): Q4_0 +3.36% PPL / KL 0.0543 / same-top-p 86.4%; Q4_1 +2.97% / 0.0479; Q4_K +0.18% PPL (64 ch) / +0.65% (256 ch) / KL 0.0388 / 88.7%; Q5_K +0.31% / +0.40% / **KL 0.0126** / 93.3%; Q5_0 +0.56% / 0.0184; Q5_1 +1.30% / 0.0168. All battery candidates change every deterministic 14-case replay output (0/14 byte-identical for Q4_K/Q4_0/Q5_K, 1/14 for Q4_1) and deterministic scored cases drop 12/13 → 10/13 (Q4_K), 11/13 (Q5_K), 12/13 (Q4_0/Q4_1, different failure). On the 30-scenario synthetic battery (pooled 3+5 rep blocks): base 208/240 (86.7%), Q4_0 206/240 (85.8%, `leap_year` brevity fails 8/8), Q4_K 204/240 (85.0%), Q5_K 215/240 (89.6%).
- **Verdict:** Q4_0/Q4_1 clearly degrade quality; Q4_K is borderline on the gate (+4.99% paired) with a real distribution shift (KL 0.039, 11% top-1 changes, synthetic -1.7 pts, deterministic 10/13) and is rejected under the accuracy-first rule; Q5_K is the quality-safest candidate (KL 0.013, synthetic +2.9 pts) but below the ≥5% speed gate (+4.2-4.4%). Shipping any candidate also needs bootstrap-time quantization (new `llama-quantize` build target + derived GGUF hash), which is not worth it for a below-gate or quality-compromising change. Q5_K is the only follow-up if the gate is relaxed.

## Model and tensor facts

`/home/tweedge/models/LFM3-1.7B-QAD-Q4_0.gguf` (sha256 `43a7d09a0e9cba91b63eb7052488b9564569bddfd65754d2e426465e572a7452`, 1,049,615,680 B): 287 tensors — 153 Q4_0, 133 F32, 1 Q6_K (`token_embd.weight`, dims `[2048, 128000]` = 215,040,000 B). `output.weight` is absent; llama.cpp `src/models/lfm3.cpp` loads it as `TENSOR_NOT_REQUIRED` and falls back to `token_embd.weight` with `TENSOR_DUPLICATED` (tied input embedding + output head). Tensor data totals 1,041,368,320 B: Q4_0 824,842,624 B + Q6_K 215,040,000 B + F32 1,485,696 B. llama.cpp v1.2.0 has no runtime flag to requantize a tensor at load time (`--token-embedding-type` exists only in `llama-quantize`; `-ot/--override-tensor` only selects buffer types), so a smaller head means a modified GGUF.

Candidate quantization command (binary `/home/tweedge/llama120/build/bin/llama-quantize`, md5 `1221e647b127c7765304dbff3b9a308c`, built from the pinned v1.2.0 + 4-patch tree):

```bash
llama-quantize --allow-requantize --token-embedding-type <TYPE> --max-buffer-size 64 \
  /home/tweedge/models/LFM3-1.7B-QAD-Q4_0.gguf <out>.gguf Q4_0 6
```

| candidate | file | size B | sha256 | token_embd type/size | diff |
|---|---|---|---|---|---|
| shipped | `LFM3-1.7B-QAD-Q4_0.gguf` | 1,049,615,680 | `43a7d09a…7452` | Q6_K / 215,040,000 | — |
| Q4_0 | `…-embQ4_0.gguf` | 982,037,248 | `5bab61a8…4582` | Q4_0 / 147,456,000 | only token_embd |
| Q4_1 | `…-embQ4_1.gguf` | 998,421,248 | `8d7b4463…8954` | Q4_1 / 163,840,000 | only token_embd |
| Q4_K | `…-embq4k.gguf` | 982,037,248 | `734e5063…e255a` | Q4_K / 147,456,000 | only token_embd |
| Q5_K | `…-embQ5_K.gguf` | 1,014,805,248 | `8054bd0d…f0c9` | Q5_K / 180,224,000 | only token_embd |
| Q5_0 | `…-embQ5_0.gguf` | 1,014,805,248 | `e9ba41d0…98dc` | Q5_0 / 180,224,000 | perplexity only |
| Q5_1 | `…-embQ5_1.gguf` | 1,031,189,248 | `cd85a25e…6d88` | Q5_1 / 196,608,000 | perplexity only |

The only header-shape difference in every candidate is that 1-D tensors are written with dims padded to `(N,1,1,1)`; their data hashes and types are unchanged. `output.weight` stays absent; `general.file_type` stays Q4_0 (2). Output files are deterministic across thread counts (2 and 6 threads verified identical for Q4_K and Q4_0).

## Representative battery (paired, shipped spec flags)

Interleaved paired 5-rep blocks, fresh server per block, binary `/home/tweedge/hill/bin/llama-server-step-penalty` (md5 `52dc9c9ed40969619748623def30ba9a`, identical to `/opt/smalltalk/llama.cpp/bin/llama-server`), shipped flags and 8 baseline blocks (`V-base-b1..b8`, 40 reps total). Q4_K was paired with `V-base-b1..b3`, Q4_0 with `V-base-b4..b6`, Q5_K with `V-base-b7..b8` (2 blocks; screening also had `V-base-s1` before the draft flag fix). Per-rep values are in `ha_V-manifest.json`.

| config | blocks / reps | tok/s | Δ paired | total s | pooled accuracy | acceptance | mean len | TTFT s | peak MB | VmSwap |
|---|---|---|---|---|---|---|---|---|---|---|
| shipped baseline (all blocks) | 8 / 40 | 88.94 ± 7.70 | — | 35.30 | 457/520 (87.9%) | 0.4300 | 2.393 | 0.241 | 5531-5634* | 0 |
| baseline `b1..b3` | 3 / 15 | 89.86 ± 8.28 | — | 35.07 | 170/195 (87.2%) | 0.4360 | 2.411 | 0.241 | 5531-5578 | 0 |
| **Q4_K** `q4k-b1..b3` | 3 / 15 | **94.35 ± 9.01** | **+4.99%** | 34.38 | 172/195 (88.2%) | 0.4296 | 2.402 | 0.238 | 5408-5413 | 0 |
| baseline `b4..b6` | 3 / 15 | 88.13 ± 7.37 | — | 35.49 | 170/195 (87.2%) | 0.4274 | 2.379 | 0.241 | 5581-5614 | 0 |
| **Q4_0** `q4_0-b1..b3` | 3 / 15 | **94.71 ± 9.83** | **+7.47%** | 34.75 | 171/195 (87.7%) | 0.4290 | 2.396 | 0.241 | 5454-5480 | 0 |
| baseline `b7..b8` | 2 / 10 | 88.79 ± 7.93 | — | 35.35 | 117/130 (90.0%) | 0.4248 | 2.385 | 0.240 | 5628-5634 | 0 |
| **Q5_K** `q5k-b1..b3` | 3 / 15 | **92.69 ± 9.85** | **+4.39%** | 34.75 | 171/195 (87.7%) | 0.4249 | 2.395 | 0.239 | 5551-5557 | 0 |
| Q4_1 (screen) | 1 / 2 | 84.35 ± 5.44 | (screen vs 79.60) | 37.25 | 22/26 (84.6%) | 0.3899 | 2.258 | 0.291 | 5625 | 0 |

\* all-baseline peak range covers the 6 full paired blocks 5531-5634 MB plus screening blocks `V-base-s1` (5724 MB) and synthetic runs (see below). Paired block means and deltas: Q4_K 90.0/90.62/88.96 → 93.4/96.56/93.08 (+3.40/+5.94/+4.12); Q4_0 88.22/87.82/88.34 → 89.36/97.08/97.68 (+1.14/+9.26/+9.34); Q5_K 87.9/89.68 → 91.74/93.92/92.4. TTFT, prompt/eval ms/tok, and per-case decode are unchanged within noise (`eval ms/tok` fell ~4-6% while `prompt ms/tok` was flat at ~0.88, consistent with the smaller target weights). Accuracy on the representative battery wobbles ±5-10% at 13 scored cases (one case = 7.7%); paired comparisons are flat.

## Warm deterministic probe

`fast_bench.py`, prompt "Write a short paragraph about the history of home automation.", temperature 0, max_tokens 200, 2 warmups + 5 reps, port 8081, `--prio 2`, shipped spec flags including `n_match=8`, `smalltalk-llm` stopped. Spec probe acceptance differs per candidate (logit shift changes the fixed prompt's acceptance), so spec probe deltas are partly acceptance artifacts, as in experiment 05.

| config | spec probe tok/s | probe acceptance / mean len | nospec probe tok/s |
|---|---|---|---|
| shipped baseline | 174.97 ± 0.44 / 174.78 ± 0.45 (rerun) | 0.91824 (146/159), 3.75 | 66.34 ± 0.09 / 66.40 ± 0.11 |
| Q4_0 embedding | 182.29 ± 0.59 | 0.92357 (145/157), 3.74 | 72.00 ± 0.07 |
| Q4_1 embedding | 192.87 ± 0.40 | 0.98013 (148/151), 3.90 | 72.67 ± 0.23 |
| Q4_K embedding | 194.51 ± 0.98 / 194.17 ± 0.98 | 0.98667 (148/150), 3.96 | 69.12 ± 0.13 / 68.79 ± 0.31 |
| Q5_K embedding | 181.03 ± 0.37 | 0.94805 (146/154), 3.81 | 68.86 ± 0.19 |

Even without speculation the probes move only +4% to +10% (Q4_K +4.2%, Q4_0 +8.5%, Q4_1 +9.5%, Q5_K +3.8%), not the -20.6% head bytes share, confirming the total-byte model. On the representative battery acceptance is flat (0.43 → 0.43), so only the eval-time gain is real there.

## Perplexity, KL and top-1 agreement

`llama-perplexity` built from the same v1.2.0 + 4-patch tree (md5 `b756eee30b391ee5718e82e9d256f1d2`), Moby Dick corpus (`/home/tweedge/ppl/corpus.txt`, sha256 `f12eb530502755ef2b8f535e2ecef3e95802eab584e60ac7992ccf856256fdbe`), `-c 512 -b 512 -t 6 -ngl 99 -fa on -ctk q8_0 -ctv q8_0 --no-warmup`, 64 chunks with base logits saved (`--save-all-logits`) and KL compared against the shipped model, plus a 256-chunk plain PPL run. Full log: `V-det/kl-perplexity.txt` (on the Jetson; numbers in `ha_V-manifest.json`).

| model | PPL (64 ch) | PPL ratio | PPL (256 ch) | KL vs base | RMS Δp | same top-p |
|---|---|---|---|---|---|---|
| shipped QAD-Q4_0 | 53.1468 ± 1.426 | 1.0000 | 56.5958 | 0 (self) | 0.000% | 100.0% |
| Q4_0 embedding | 54.9011 ± 1.481 | 1.0336 | 58.1910 | **0.05433** | 3.789% | **86.40%** |
| Q4_1 embedding | 54.7243 ± 1.477 | 1.0302 | 58.1221 | 0.04785 | 3.589% | 87.53% |
| Q4_K embedding | 53.2148 ± 1.426 | 1.0018 | 56.9639 | 0.03876 | 3.246% | 88.71% |
| Q5_K embedding | 53.2805 ± 1.427 | 1.0031 | 56.8205 | **0.01265** | 1.926% | **93.26%** |
| Q5_0 embedding | 53.4442 ± 1.436 | 1.0061 | — | 0.01837 | 2.233% | 91.77% |
| Q5_1 embedding | 53.8109 ± 1.444 | 1.0130 | — | 0.01679 | 2.138% | 92.38% |

The shipped model re-scored against its own saved logits gives KLD 0.000000 / 100% top-p match, confirming the harness. Q4_K's near-zero PPL delta at 64 chunks (+0.18%, 0.65% at 256) coexists with a 0.039 KL / 11.3% top-1 flip: perplexity hides the tail shift that matters for greedy tool JSON. Q5_K is the only candidate that both keeps the distribution close (KL 0.013, 93.3% top-1) and does not raise PPL meaningfully.

## Deterministic replay and synthetic battery

Deterministic 14-case representative battery (temperature 0, seed 42, max_tokens 256; JSONs archived as `bench/results/ha_V-det-*.json`): every candidate changes most outputs; the base model re-run matched the experiment-05 baseline 14/14. Scored cases (13 scored; one timing-only): base 12/13 (fail `forecast_followup_answer`), Q4_0 12/13 (fail `forecast_followup_call`), Q4_1 12/13 (fail `forecast_followup_call`), Q4_K 10/13 (fail `temperature_weather_call`, `forecast_followup_call`, `forecast_followup_answer`), Q5_K 11/13 (fail `temperature_weather_call`, `forecast_followup_answer`). `forecast_followup_call` and `temperature_weather_call` are the known hard cases, but Q4_K adds one failure and drops a deterministic pass that base had.

Synthetic 30-scenario battery (3-rep screen + 5-rep confirmation, pooled; identical prompts and `max_tokens` per battery):

| config | reps | tok/s | tool acc | quality acc | total | main fails |
|---|---|---|---|---|---|---|
| shipped base | 8 | 105.99 ± 18.0 | 139/160 (86.9%) | 69/80 (86.3%) | 208/240 (86.7%) | weather 8, implicit_climate 7, ocean 7, light_dim 4 |
| Q4_0 embedding | 8 | 108.3 ± 18.9 | 143/160 (89.4%) | 63/80 (78.8%) | 206/240 (85.8%) | `leap_year` 8/8, ocean 7, weather 8 |
| Q4_K embedding | 8 | 114.5 ± 18.6 | 140/160 (87.5%) | 64/80 (80.0%) | 204/240 (85.0%) | ocean 8, leap_year 5, light_dim 4, weather 8 |
| Q5_K embedding | 8 | 103.7 ± 15.9 | 145/160 (90.6%) | 70/80 (87.5%) | 215/240 (89.6%) | weather 8, ocean 7, implicit_climate 6 |
| Q4_1 embedding | 3 | 108.5 ± 19.4 | 51/60 (85.0%) | 25/30 (83.3%) | 76/90 (84.4%) | weather 3, ocean 3, light_dim 3 |

Q4_0's synthetic quality loss is systematic: `leap_year` asks for ≤12 words and Q4_0 gives the 24-word explanation in all 8 reps (base and Q5_K answer it in 6 words most reps). Q4_K and Q5_K keep their synthetic accuracy near or above base (as expected if the shift acts like decoding noise) and the tool-selection count is flat; the synthetic loss is mostly brevity-format churn, while the deterministic and KL evidence shows the logit distribution really moved.

## Memory, self-test and provenance

Peak memory (`MemTotal−MemFree−Cached`) tracks model size: Q4_0/Q4_K files are 982 MB (-67.6 MB on disk) and peak drops ~130-160 MB vs paired baselines (5408-5480 vs 5531-5614 MB; synthetic base peaked 5817 MB with 32 kB VmSwap in one run, candidates 5614-5772 MB with VmSwap 0). All paired rep `server_vmswap_kb` = 0; stack self-test PASS after every restore, and the standalone self-test PASS on the Q4_K candidate. Deployed `/opt/smalltalk/llama.cpp/bin/llama-server` (md5 `52dc9c9e…`) and `/home/tweedge/llama120/build/bin/llama-server` (md5 `2c3505b8…`) were not modified (building `llama-quantize`/`llama-perplexity` leaves `llama-server` untouched). The deployed model in `/var/lib/smalltalk/models/` was not touched.

**Maintainability/provenance:** shipping a derived GGUF requires bootstrap-time quantization: a new `llama-quantize` build target in `deps/build-llamacpp.sh`, fetching the pinned upstream QAD file as today, quantizing to the derived GGUF, and hash-verifying the derived file. There is no clean llama.cpp load-time override for tensor quantization. Since no candidate passes both speed and quality, no change is made to `bootstrap.sh`, `serve.sh`, `deps/`, or the systemd/env configuration; only `docs/PERFORMANCE.md`, `AGENTS.md`, and the archived results (`ha_V-*`, `mem_V-*.json`, `ha_V-det-*.json`, `ha_V-manifest.json`, `ha_V-report.md`) are added.

## Caveats and follow-ups

- **Borderline gate:** Q4_K is +4.99% on its paired 15-rep blocks and +6.1% against all 40 baseline reps; that is within paired-block noise for a 3-block test. Under the user's accuracy-first rule, its KL 0.039 / 11% top-1 flips and deterministic 10/13 (vs base 12/13) are a real regression, not wobble.
- **Q5_K is the quality-safest compromise** (PPL +0.3%, KL 0.013, 93.3% top-1, synthetic 89.6% vs 86.7%) but measures +4.2-4.4%, below the gate. If a future run relaxes the gate, Q5_K is the one to re-test with fuller paired blocks; it would still need `llama-quantize` in bootstrap for pinned provenance.
- **Screening note recorded for honesty:** the first screening batch (`V-base-s1`, `V-q4_0/s1`, `V-q4_1/s1`, `V-q4k/s1`, `V-q5k/s1`) was launched without `-md` (the copied batch harness's spec branch initially lacked the drafter flag), so it ran without DSpark and is archived separately under `V-invalid-missing-draft/` on the Jetson and not used for any decision; the screening numbers in the manifest are from the corrected batch after the fix (`-md` added, verified `loading draft model` in every server log). All paired blocks and synthetic runs have the drafter loaded.
- **One synthetic base rep** (V-syn2-base r-block) showed 32 kB VmSwap and 5817 MB peak; the candidates were clean (VmSwap 0, ≤5772 MB), so the heavier baseline is not a candidate concern.

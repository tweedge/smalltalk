# LLM output-head (tied token_embd) quantization sweep and Q5_K shipping (2026-12-24, experiment 06)

Goal: test whether requantizing LFM3-1.7B QAD-Q4_0's tied input embedding/output head (`token_embd.weight`, Q6_K, 215,040,000 B = 20.6% of target tensor bytes) down to a Q4-class or Q5-class quant gives a real representative-battery speculative gain and/or non-spec gain without quality regression, on the shipped v1.2.0 + 4-patch binary, DSpark-Q8_0 drafter, spec flags (`draft-dspark,ngram-mod`, `SPEC_N_MAX=3`, `SPEC_NGRAM_MATCH=8`), 16k q8_0 KV and reasoning budget 160.

**Updated outcome (2026-12-24, reduced ≥+2.5% gate + agent blind judge): Q5_K tied embedding ships.** It clears the speed bar consistently (+4.39% on the original interleaved blocks, unpaired 3-vs-2 blocks; +5.38% on the post-deploy paired confirmation) with the quality-safest profile: Moby Dick KL 0.0126 / same-top-p 93.3%, fresh 2x paired capture real 27/28 vs base 24/28 and synthetic 55/60 vs base 52/60, and the agent blind judge scored 6 wins / 1 loss / 81 ties vs upstream QAD-Q4_0 (fixing `leap_year`/`ocean` brevity; the one loss is a `meaning_of_life_call` that chose `search_wikipedia` instead of answering directly). Q4_0 (+7.47%) and Q4_K (+4.99%) are rejected for real quality regressions. Shipping changes: `deps/build-llamacpp.sh` builds `llama-quantize` alongside `llama-server`; `bootstrap.sh` derives and SHA-256-verifies `LFM3-1.7B-QAD-Q4_0-embQ5_K.gguf` from the pinned upstream QAD file; `serve.sh` serves it under the unchanged alias `LFM3-1.7B-QAD-Q4_0`. Deployed to jetson-voice.lan and verified: self-test PASSED, all three services active + HEALTHY, full-stack stress 0 errors / VmSwap 0 / no OOM or restarts.

## TL;DR

- The LFM3-1.7B GGUF ties embeddings: `token_embd.weight` is Q6_K `[2048, 128000]` (215,040,000 B), `output.weight` is absent, all 153 other weight tensors are Q4_0 and 133 are F32. Tied head bytes are 20.6% of tensor bytes but only ~6.5% of target bytes are saved (1.0414 GB → 0.9739 GB for Q4_0/Q4_K, 0.9946 GB for Q5_K), so the naive "-20%" bandwidth estimate does not apply.
- Quantizing **only** `token_embd.weight` is deterministic and clean (`llama-quantize --allow-requantize --token-embedding-type <TYPE> ... Q4_0 6` from the v1.2.0 + 4-patch tree; 2-thread and 6-thread runs give byte-identical output SHA-256). A full metadata/tensor-data diff (`verify_gguf.py`) confirms only `token_embd.weight` changes type/data in every candidate; all other 286 tensors and all 46 KV entries are byte-identical and `general.file_type` stays 2 (Q4_0). `llama-quantize` writes the output to `.part` directly and exits nonzero on failure; the derived file lives at `/var/lib/smalltalk/models/LFM3-1.7B-QAD-Q4_0-embQ5_K.gguf` (1,014,805,248 B, sha256 `8054bd0df3454a45de09b8f019000ece42bf9dc3eb799eac3dc7ab4e33e7f0c9`).
- **Measured gains match the ~6.5% byte model** (or less for Q5_K's ~4.5% total-byte cut). Interleaved 5-rep blocks on the representative battery (paired 3x3 blocks each for Q4_K and Q4_0; only 2 baseline blocks were run for Q5_K, so its original comparison is 15 candidate reps against 10 baseline reps, not paired 3x3): Q4_K **89.86 ± 8.28 → 94.35 ± 9.01 tok/s (+4.99%; block deltas +3.40, +5.94, +4.12)**, Q4_0 **88.13 ± 7.37 → 94.71 ± 9.83 (+7.47%)**, Q5_K **88.79 ± 7.93 (2 blocks, 10 reps) → 92.69 ± 9.85 (3 blocks, 15 reps, +4.39% unpaired)**. Pooled across all 40 shipped-baseline reps (88.94 ± 7.70 tok/s): Q4_K +6.1%, Q4_0 +6.5%, Q5_K +4.2%. Post-deploy final paired confirmation of Q5_K vs upstream baseline (2 blocks x 5 reps each, interleaved): **86.41 ± 8.37 → 91.06 ± 7.87 tok/s (+5.38%; block means 89.22/83.60 → 91.02/91.10)**. Peak RAM drops 71-165 MB (Q5_K 5551-5557 MB vs 5628-5634 MB paired baseline), VmSwap 0.
- **Quality (the deciding evidence):**
  - Moby Dick perplexity/KL vs the upstream model (64 chunks; 256-chunk PPL in parentheses): Q4_0 PPL +3.36% (+2.82%) / KL 0.0543 / same-top-p 86.4%; Q4_1 +3.02% (+2.70%) / 0.0479 / 87.5%; Q4_K +0.18% (+0.65%) / 0.0388 / 88.7%; **Q5_K +0.31% (+0.40%) / 0.0126 / 93.3%**; Q5_0 +0.61% / 0.0184; Q5_1 +1.30% / 0.0168.
  - Fresh 2x paired capture: real-battery accuracy base 24/28, Q4_0 27/28, Q4_K 24/28, **Q5_K 27/28**; synthetic 30-scenario base 52/60, Q4_0 51/60, Q4_K 52/60, **Q5_K 55/60**. Deterministic 14-case scored base 12/13 → Q4_0 12/13, Q4_K 10/13, Q5_K 11/13; byte-identical outputs differ for all battery candidates (0/14 identical for Q4_0/Q4_K/Q5_K; 1/14 for Q4_1) — not disqualifying per the user's instruction, quality is judged on output content.
  - **Agent blind judge (no external judge model):** full paired responses were serialized into randomized A/B sheets and graded against a rubric (correctness, tool calls/args, brevity/format adherence, coherence, refusal). Verdicts (W/L/T): **Q4_0 5/8/75, Q4_K 1/6/81, Q5_K 6/1/81**. Q4_0 systematically breaks brevity (`leap_year` 24 words vs 12, count_r verbose answer), Q4_K gives shorter/less complete answers and more spurious tool calls; Q5_K fixes `leap_year` and `ocean` brevity and makes correct tool calls where base failed, with one real loss (a direct-answer question turned into a `search_wikipedia` call).
- **Verdict:** Q4_0/Q4_1 rejected on quality; Q4_K rejected (borderline speed, real distribution shift, 1W/6L); **Q5_K shipped** as the quality-preserving candidate that clears +2.5%.

## Model and tensor facts

`/home/tweedge/models/LFM3-1.7B-QAD-Q4_0.gguf` (sha256 `43a7d09a0e9cba91b63eb7052488b9564569bddfd65754d2e426465e572a7452`, 1,049,615,680 B): 287 tensors — 153 Q4_0, 133 F32, 1 Q6_K (`token_embd.weight`, dims `[2048, 128000]` = 215,040,000 B). `output.weight` is absent; llama.cpp `src/models/lfm3.cpp` loads it as `TENSOR_NOT_REQUIRED` and falls back to `token_embd.weight` with `TENSOR_DUPLICATED` (tied input embedding + output head). Tensor data totals 1,041,368,320 B: Q4_0 824,842,624 B + Q6_K 215,040,000 B + F32 1,485,696 B. llama.cpp v1.2.0 has no runtime flag to requantize a tensor at load time (`--token-embedding-type` exists only in `llama-quantize`; `-ot/--override-tensor` only selects buffer types), so a smaller head means a modified GGUF.

Candidate quantization command (binary `/home/tweedge/llama120/build/bin/llama-quantize`, md5 `1221e647b127c7765304dbff3b9a308c`, built from the pinned v1.2.0 + 4-patch tree):

```bash
llama-quantize --allow-requantize --token-embedding-type <TYPE> --max-buffer-size 64 \
  /home/tweedge/models/LFM3-1.7B-QAD-Q4_0.gguf <out>.gguf Q4_0 6
```

| candidate | file | size B | sha256 | token_embd type/size | diff |
|---|---|---|---|---|---|
| shipped (upstream) | `LFM3-1.7B-QAD-Q4_0.gguf` | 1,049,615,680 | `43a7d09a…7452` | Q6_K / 215,040,000 | — |
| Q4_0 | `…-embQ4_0.gguf` | 982,037,248 | `5bab61a8…4582` | Q4_0 / 147,456,000 | only token_embd |
| Q4_1 | `…-embQ4_1.gguf` | 998,421,248 | `8d7b4463…8954` | Q4_1 / 163,840,000 | only token_embd |
| Q4_K | `…-embq4k.gguf` | 982,037,248 | `734e5063…e255a` | Q4_K / 147,456,000 | only token_embd |
| **Q5_K (shipped)** | `…-embQ5_K.gguf` | 1,014,805,248 | `8054bd0d…f0c9` | Q5_K / 180,224,000 | only token_embd |
| Q5_0 | `…-embQ5_0.gguf` | 1,014,805,248 | `e9ba41d0…98dc` | Q5_0 / 180,224,000 | perplexity only |
| Q5_1 | `…-embQ5_1.gguf` | 1,031,189,248 | `cd85a25e…6d88` | Q5_1 / 196,608,000 | perplexity only |

The only header-shape difference in every candidate is that llama-quantize writes all tensor dims padded to 4-D (e.g. `(2048,128000)` → `(2048,128000,1,1)` and `(7680,2048)` → `(7680,2048,1,1)`); their data hashes and types are unchanged (verify logs archived for all six candidates as `ha_V-det-verify-*.txt`). `output.weight` stays absent; `general.file_type` stays Q4_0 (2). Output files are deterministic across thread counts (2 and 6 threads verified identical for Q4_K, Q4_0 and Q5_K; Q5_K quantize took 7.9 s at 6 threads / 16.7 s at 2 threads, ~1 GB peak RAM+IO).

## Representative battery (paired, shipped spec flags)

Interleaved paired 5-rep blocks, fresh server per block, binary `/home/tweedge/hill/bin/llama-server-step-penalty` (md5 `52dc9c9ed40969619748623def30ba9a`, identical to `/opt/smalltalk/llama.cpp/bin/llama-server`), shipped flags and 8 baseline blocks (`V-base-b1..b8`, 40 reps total). Q4_K was paired with `V-base-b1..b3`, Q4_0 with `V-base-b4..b6`, Q5_K with `V-base-b7..b8` (2 blocks only, so Q5_K's original comparison is unpaired 15 reps vs 10 reps; the later post-deploy 2x5-rep paired confirmation below is the paired Q5_K evidence). Screening had `V-base-s1` and the `-s1` candidates from the corrected post-fix batch. Per-rep values are in `ha_V-manifest.json`.

| config | blocks / reps | tok/s | Δ paired | total s | pooled accuracy | acceptance | mean len | TTFT s | peak MB | VmSwap |
|---|---|---|---|---|---|---|---|---|---|---|
| shipped baseline (all blocks) | 8 / 40 | 88.94 ± 7.70 | — | 35.30 | 457/520 (87.9%) | 0.4300 | 2.393 | 0.241 | 5531-5634† | 0 |
| baseline `b1..b3` | 3 / 15 | 89.86 ± 8.28 | — | 35.07 | 170/195 (87.2%) | 0.4360 | 2.411 | 0.241 | 5531-5578 | 0 |
| **Q4_K** `q4k-b1..b3` | 3 / 15 | **94.35 ± 9.01** | **+4.99%** | 34.38 | 172/195 (88.2%) | 0.4296 | 2.402 | 0.238 | 5408-5413 | 0 |
| baseline `b4..b6` | 3 / 15 | 88.13 ± 7.37 | — | 35.49 | 170/195 (87.2%) | 0.4274 | 2.379 | 0.241 | 5581-5614 | 0 |
| **Q4_0** `q4_0-b1..b3` | 3 / 15 | **94.71 ± 9.83** | **+7.47%** | 34.75 | 171/195 (87.7%) | 0.4290 | 2.396 | 0.241 | 5454-5480 | 0 |
| baseline `b7..b8` | 2 / 10 | 88.79 ± 7.93 | — | 35.35 | 117/130 (90.0%) | 0.4248 | 2.385 | 0.240 | 5628-5634 | 0 |
| **Q5_K** `q5k-b1..b3` (vs b7..b8, 2 blk) | 3 / 15 | **92.69 ± 9.85** | **+4.39% unpaired** | 34.75 | 171/195 (87.7%) | 0.4249 | 2.395 | 0.239 | 5551-5557 | 0 |
| Q4_1 (screen) | 1 / 2 | 84.35 ± 5.44 | (screen vs 79.60) | 37.25 | 22/26 (84.6%) | 0.3899 | 2.258 | 0.291 | 5625 | 0 |

† 5531-5634 MB is the range of the 8 baseline blocks (`V-base-b1..b8`, 3+3+2 across the three pairs). Screening blocks `V-base-s1` reached 5724 MB and synthetic baselines reached 5757-5817 MB; they are not in the 5531-5634 range. Paired block means and deltas: Q4_K 90.0/90.62/88.96 → 93.4/96.56/93.08 (+3.40/+5.94/+4.12); Q4_0 88.22/87.82/88.34 → 89.36/97.08/97.68 (+1.14/+9.26/+9.34); Q5_K 87.9/89.68 → 91.74/93.92/92.4. TTFT, prompt/eval ms/tok, and per-case decode are unchanged within noise (`eval ms/tok` fell ~4-6% while `prompt ms/tok` was flat at ~0.88, consistent with the smaller target weights).

### Post-deploy final paired confirmation (Q5_K deployed target vs upstream baseline)

After deploying Q5_K to `/var/lib/smalltalk/models/` and `serve.sh`, an interleaved paired confirmation ran against the deployed binary/flags (base, q5k, q5k, base; 5 reps each; `V-q5k-final-base1/base2` use upstream `LFM3-1.7B-QAD-Q4_0.gguf`, `V-q5k-final-q5k1/q5k2` the Q5_K file with identical sha256):

| config | blocks / reps | tok/s | block means | total s | accuracy | TTFT s | peak MB | VmSwap |
|---|---|---|---|---|---|---|---|---|
| upstream baseline | 2 / 10 | 86.41 ± 8.37 | 89.22 / 83.60 | 35.88 | 117/130 (90.0%) | 0.242 | 6162-6487* | 0 |
| **deployed Q5_K** | 2 / 10 | **91.06 ± 7.87** | **91.02 / 91.10** | 35.24 | 114/130 (87.7%) | 0.241 | 6214-6283 | 0 |

Pooled +5.38%; both candidate block means beat both baseline block means. \*The first baseline block showed a higher memory reading (6487/6162) than the earlier pre-deploy baseline (5628-5634); all runs had VmSwap 0 and the stack resident. Accuracy difference is within the known ±5-10% wobble (one case = 7.7%) and the judge's 2x fresh capture shows Q5_K ahead (27/28 vs 24/28). Acceptance was flat (Q5_K 0.4203/0.4271, base 0.4312/0.4055; mean len 2.362/2.384 vs 2.394/2.308).

## Warm deterministic probe

`fast_bench.py`, prompt "Write a short paragraph about the history of home automation.", temperature 0, max_tokens 200, 2 warmups + 5 reps, port 8081, `--prio 2`, shipped spec flags including `n_match=8`, `smalltalk-llm` stopped. Spec probe acceptance differs per candidate (logit shift changes the fixed prompt's acceptance), so spec probe deltas are partly acceptance artifacts, as in experiment 05.

| config | spec probe tok/s | probe acceptance / mean len | nospec probe tok/s |
|---|---|---|---|
| shipped baseline (upstream) | 174.97 ± 0.44 / 174.78 ± 0.45 (rerun) | 0.91824 (146/159), 3.75 | 66.34 ± 0.09 / 66.40 ± 0.11 |
| Q4_0 embedding | 182.29 ± 0.59 | 0.92357 (145/157), 3.74 | 72.00 ± 0.07 |
| Q4_1 embedding | 192.87 ± 0.40 | 0.98013 (148/151), 3.90 | 72.67 ± 0.23 |
| Q4_K embedding | 194.51 ± 0.98 / 194.17 ± 0.98 | 0.98667 (148/150), 3.96 | 69.12 ± 0.13 / 68.79 ± 0.31 |
| Q5_K embedding | 181.03 ± 0.37 | 0.94805 (146/154), 3.81 | 68.86 ± 0.19 |

Even without speculation the probes move only +4% to +10% (Q5_K +3.8%, Q4_K +4.2%, Q4_0 +8.5%, Q4_1 +9.5%), not the -20.6% head bytes share, confirming the total-byte model. On the representative battery acceptance is flat (0.43 → 0.43), so only the eval-time gain is real there.

## Perplexity, KL and top-1 agreement

`llama-perplexity` built from the same v1.2.0 + 4-patch tree (md5 `b756eee30b391ee5718e82e9d256f1d2`), Moby Dick corpus (`/home/tweedge/ppl/corpus.txt`, sha256 `f12eb530502755ef2b8f535e2ecef3e95802eab584e60ac7992ccf856256fdbe`), `-c 512 -b 512 -t 6 -ngl 99 -fa on -ctk q8_0 -ctv q8_0 --no-warmup`, 64 chunks with base logits saved (`--save-all-logits`) and KL compared against the upstream model, plus a 256-chunk plain PPL run. Full log: `bench/results/ha_V-det-kl-perplexity.txt`.

| model | PPL (64 ch) | PPL ratio | PPL (256 ch) | KL vs base | RMS Δp | same top-p |
|---|---|---|---|---|---|---|
| upstream QAD-Q4_0 | 53.1468 ± 1.426 | 1.0000 | 56.5958 | 0 (self) | 0.000% | 100.0% |
| Q4_0 embedding | 54.9011 ± 1.481 | 1.0336 | 58.1910 | **0.05433** | 3.789% | **86.40%** |
| Q4_1 embedding | 54.7243 ± 1.477 | 1.0302 | 58.1221 | 0.04785 | 3.589% | 87.53% |
| Q4_K embedding | 53.2148 ± 1.426 | 1.0018 | 56.9639 | 0.03876 | 3.246% | 88.71% |
| **Q5_K embedding** | 53.2805 ± 1.427 | 1.0031 | 56.8205 | **0.01265** | 1.926% | **93.26%** |
| Q5_0 embedding | 53.4442 ± 1.436 | 1.0061 | — | 0.01837 | 2.233% | 91.77% |
| Q5_1 embedding | 53.8109 ± 1.444 | 1.0130 | — | 0.01679 | 2.138% | 92.38% |

The upstream model re-scored against its own saved logits gives KLD 0.000000 / 100% top-p match, confirming the harness. Q5_K is the only candidate that both keeps the distribution close (KL 0.013, 93.3% top-1) and does not raise PPL meaningfully; Q4_0/Q4_1 are a clear distribution regression; Q4_K's near-zero PPL delta at 64 chunks (+0.18%, 0.65% at 256) coexists with a 0.039 KL / 11.3% top-1 flip, and its output quality shows the cost.

## Agent blind quality judge (no external LLM judge)

Per the updated protocol, byte-identical output is not required; output quality is evaluated directly. Fresh paired captures were taken per model (same binary, shipped flags, port 8081): `ha_V-judge-<tag>-real-r1/r2.json` (all 14 representative cases, full content/reasoning/tool calls/pass/fail) and `ha_V-judge-<tag>-syn-r1/r2.json` (all 30 synthetic scenarios), for `base`, `q4_0`, `q4_k`, `q5_k`. The pairs were serialized into randomized blinded A/B sheets (seed 20261224; `ha_V-judge-blind_key.json` on the Jetson harness, order recorded per pair in `ha_V-judge-results.json`), and the grading agent read both sides and assigned W/L/T against this rubric:

1. **Correctness** — factual answers true, no hallucination or garbled clauses.
2. **Tool calls and arguments** — right tool, right args, no spurious calls; required tool calls present (including multi-turn continuing-call rules).
3. **Instruction and voice-format adherence** — brevity caps obeyed, "answer with just a number/yes or no" obeyed, plain spoken style.
4. **Coherence and completeness** — no truncation, complete answer.
5. **Appropriate refusal** — declines unavailable live data instead of inventing it.

Verdicts (identical pairs counted as ties; differing pairs with equivalent quality also tied):

| candidate | W | L | T | rule-based fresh 2x: real | rule-based fresh 2x: synthetic | KL / same-top-p |
|---|---|---|---|---|---|---|
| Q4_0 embedding | 5 | **8** | 75 | 27/28 | 51/60 | 0.0543 / 86.4% |
| Q4_K embedding | 1 | **6** | 81 | 24/28 | 52/60 | 0.0388 / 88.7% |
| **Q5_K embedding** | **6** | **1** | 81 | **27/28** | **55/60** | **0.0126 / 93.3%** |
| upstream baseline | — | — | — | 24/28 | 52/60 | — |

Representative qualitative findings from the blind pairs (`ha_V-judge-results.json` has every verdict with a reason):

- **Q5_K wins** are mostly the known hard cases: `temperature_weather_call` (called `GetLiveContext` where base replied "unable"), `forecast_followup_call` (called `GetLiveContext` where base called `search_wikipedia`, an irrelevant tool), and the synthetic brevity checks `leap_year` (6 words vs base 13) and `ocean` (9 words vs base 14). Its single loss is `meaning_of_life_call` run 2, where it called `search_wikipedia` instead of answering directly like base; run 1 answered well. All tool calls were syntactically valid with sensible args and no spurious calls in synthetic scenarios.
- **Q4_0 loses** despite fixing several real-battery tool calls: `leap_year` ballooned to 24 words with an orbit explanation (cap 12; base 13), `count_r` answered "There are 3 letters 'r' in 'strawberry'" (7 words, ignoring "Answer with just a number"; base "3"), `area_all_off` added `name: "everything"` where base sent exactly `{area: office}`, and one `meaning_of_life_answer` had a garbled clause ("to each other's existence") where base was clean. It also failed a `temperature_weather_call` and `temperature_retry_timing` with text-only replies. Its 27/28 real score reflects different failing cases, not better quality.
- **Q4_K loses** on truncated/incomplete answers (`meaning_of_life_call` omitted the required word "meaning"; a `temperature_answer` called the tool instead of answering; `prime` answered just "Yes."), a spurious `HassTimerStatus` repeat where base answered, and a clarifying question on `implicit_climate` where base made no call (both fail the scenario, candidate adds friction).

Full paired outputs for the user's review are in `ha_V-judge-<tag>-real/syn-r*.json`; rule-based per-case pass/fail is included there too.

## Synthetic battery (rule-based, pooled)

Synthetic 30-scenario battery (3-rep screen + 5-rep confirmation, pooled; identical prompts and `max_tokens` per battery). Fresh 2x paired capture results are in the judge table above; the earlier pooled runs add:

| config | reps | tok/s | tool acc | quality acc | total | main fails |
|---|---|---|---|---|---|---|
| upstream base | 8 | 106.08 ± 17.79 | 139/160 (86.9%) | 69/80 (86.3%) | 208/240 (86.7%) | weather 8, implicit_climate 7, ocean 7, light_dim 5 |
| Q4_0 embedding | 8 | 108.26 ± 18.55 | 143/160 (89.4%) | 63/80 (78.8%) | 206/240 (85.8%) | `leap_year` 8/8, ocean 7, weather 8, implicit_climate 8, count_r 2 |
| Q4_K embedding | 8 | 114.08 ± 18.13 | 140/160 (87.5%) | 64/80 (80.0%) | 204/240 (85.0%) | ocean 8, leap_year 5, light_dim 4, weather 8, implicit_climate 7 |
| Q5_K embedding | 8 | 103.58 ± 15.46 | 145/160 (90.6%) | 70/80 (87.5%) | 215/240 (89.6%) | weather 8, ocean 7, implicit_climate 6, count_r 1, leap_year 1 |
| Q4_1 embedding | 3 | 108.5 ± 19.41 | 51/60 (85.0%) | 25/30 (83.3%) | 76/90 (84.4%) | weather 3, ocean 3, light_dim 3, implicit_climate 2, leap_year 2 |

`weather` and `implicit_climate` are scenario quirks base fails too (the synthetic `weather` scenario expects a tool call but the model asks for a city; `implicit_climate` is an ambiguous no-city prompt); the candidates do not regress those further except Q4_0's systematic `leap_year` brevity (fails 8/8 vs base 2/8; 5 of the 8 are 24 words, 3 are 13 words) and Q4_K's extra `light_dim`/`ocean` failures.

## Full-stack stress test (deployed Q5_K, all three services resident)

After deploying Q5_K (`serve.sh` + model + `llama-quantize`) and confirming `smalltalk-llm` self-test PASSED, a 90 s concurrent stress run drove all three services simultaneously at concurrency 2 each (STT via espeak-ng WAVs through Wyoming, LLM via HA-style tool/chat requests on `/v1/chat/completions`, TTS via plain and streaming synthesis including the 503-phoneme long-form batch). Logs and the 1 s memory/swap sampler are in `bench/results/ha_V-stress/`.

| service | requests | duration | errors | p50 / p95 |
|---|---|---|---|---|
| STT | 195 | 90.6 s | 0 | 0.91 / 1.15 s |
| LLM | 48 | 93.6 s | 0 | 3.54 / 6.43 s (TTFT p50 1.37 s) |
| TTS | 28 | 93.1 s (243 s audio) | 0 | 4.16 / 13.75 s |
| **combined** | 271 | 94 s | **0** | — |

`MemAvailable` bottomed at **1,629,780 kB (~1.59 GB)** while all three services were loaded; every service's `VmSwap` stayed **0 kB** throughout; all three MainPIDs were unchanged (`smalltalk-llm` 189004, `smalltalk-stt` 755, `smalltalk-tts` 40701); zero `oom-kill`/`out of memory`/`Main process exited`/`Scheduled restart` events in journal, no recent kernel OOM messages, and all three units remained active with `/health` ok afterward. (A first invocation had a script typo invoking the TTS stress tool with the interpreter wrong; it was fixed and the authoritative second run above is archived.)

## Shipping changes and provenance (Q5_K)

- `deps/build-llamacpp.sh`: builds `--target llama-server llama-quantize` and installs both under `/opt/smalltalk/llama.cpp/bin/`; JOBS guard unchanged.
- `bootstrap.sh`: verifies `llama-quantize` exists; adds `derive_model <src> <dest> <sha> <emb>` — skips when the derived file already matches the pinned SHA-256, otherwise runs `llama-quantize --allow-requantize --token-embedding-type Q5_K --max-buffer-size 64 <src> <dest>.part Q4_0 6`, verifies the output SHA-256 (`8054bd0d…f0c9`), atomically moves it into place, and removes `.part` on failure. The upstream QAD-Q4_0 file is still fetched and hash-verified as before; `--skip-build` still works when `llama-quantize` is already installed. Re-running is idempotent when the derived file matches its hash; existing env files are preserved.
- `services/2-llm-llama.cpp-smalltalk-managed/serve.sh`: `MODEL_PATH` default is now `$M/LFM3-1.7B-QAD-Q4_0-embQ5_K.gguf`; `ALIAS` is explicitly `LFM3-1.7B-QAD-Q4_0` (not derived from the filename) so `/v1/models` and Home Assistant clients are unchanged. Env overrides still win.
- `scripts/fetch-models.sh` comment, `docs/CONFIG.md`, `docs/OPERATIONS.md`, `docs/DEVELOPMENT.md`, `docs/PERFORMANCE.md`, `AGENTS.md`, `README.md`: document the derived model, alias, provenance and updated benchmark numbers (soft-wrapped).
- No patch changed; `llama-server` stays md5 `52dc9c9ed40969619748623def30ba9a`. `llama-quantize` md5 `1221e647b127c7765304dbff3b9a308c` / sha256 `1d86bb1fcad3e3990f83aef15f1e663a41622c6cf60683cec6511b020f977ccc`. Derived model sha256 `8054bd0df3454a45de09b8f019000ece42bf9dc3eb799eac3dc7ab4e33e7f0c9` (1,014,805,248 B).
- **Deployment on jetson-voice.lan (2026-12-24):** `/opt/smalltalk/services/2-llm-llama.cpp-smalltalk-managed/serve.sh` updated; `/opt/smalltalk/llama.cpp/bin/llama-quantize` installed; `/var/lib/smalltalk/models/LFM3-1.7B-QAD-Q4_0-embQ5_K.gguf` installed (smalltalk:smalltalk, 0644, sha256 verified); `smalltalk-llm` restarted, startup self-test PASSED, all three services active and HEALTHY.

## Rejected candidates and caveats

- **Q4_0 and Q4_1**: rejected on quality — Moby Dick KL 0.0543/0.0479, PPL +3.4%/+3.0%, same-top-p 86.4%/87.5%, synthetic pooled 85.8%/84.4%, Q4_0 systematic `leap_year` and `count_r` brevity failures, judge 5W/8L/75T.
- **Q4_K**: rejected — speed +4.99% paired, but KL 0.0388/88.7% top-p, synthetic 85.0%, deterministic 10/13, judge 1W/6L/81T.
- **Q5_0/Q5_1**: perplexity-only (KL 0.0184/0.0168); not battery-measured since Q5_K dominates on quality at similar size.
- **Borderline gate caveat:** the original Q5_K blocks gave +4.39% unpaired (3 candidate blocks/15 reps vs 2 baseline blocks/10 reps); the post-deploy paired blocks gave +5.38% (2 vs 2 blocks, both candidate blocks above both baseline block means); both clear the updated ≥+2.5% bar. The earlier 3x5 paired test's baseline had 2 blocks vs candidate 3, so the +4.39% is slightly asymmetric; the post-deploy 2-vs-2 blocks and all-40-baseline comparison (+4.2%) bracket the true gain around +4-5%.
- **Memory:** the post-deploy final confirmation saw higher absolute peak readings (6162-6487 MB `MemTotal−MemFree−Cached`) than the pre-deploy blocks (5551-5634 MB), likely page cache from the preceding stress test; VmSwap stayed 0 and MemAvailable stayed ~1.6 GB throughout the full-stack stress.
- **Screening note:** an early screening batch (`V-base-s1`, `V-q4_0/s1`, `V-q4_1/s1`, `V-q4k/s1`, `V-q5k/s1` of the first launch) was run without `-md` (no drafter) and was moved on the Jetson to `V-invalid-missing-draft/`; it is not archived in this repo. The `-s1` labels archived here are from the corrected post-fix batch (`loading draft model` verified in every server log), as are every paired block, synthetic run, judge capture, probe and stress run.
- **Follow-up:** the output-head quant is a one-time bootstrap derivation; if a future LiquidAI QAD-Q4_0 revision changes the tied tensor or hash, `bootstrap.sh` fails closed on the derived SHA-256 and both the source pin and derived hash must be updated together.

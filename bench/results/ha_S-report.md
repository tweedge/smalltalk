# Draft-model cost-reduction sweep (2026-12-23/24, experiment 03)

Goal: reduce the speculative-decoding drafter's cost (quantized drafter and/or draft-side llama.cpp knobs) on the shipped LFM3-1.7B QAD-Q4_0 target without changing the target, reasoning budget, CTX, or system prompt. No candidate cleared the >=5% merge gate, so `serve.sh` and `bootstrap.sh` are unchanged and the shipped drafter stays the upstream DSpark-Q8_0 GGUF.

Everything below ran on jetson-voice.lan with STT/TTS resident and `smalltalk-llm` stopped, using `/opt/smalltalk/llama.cpp/bin/llama-server` (v1.2.0 + the 3 local patches, md5 `aa441d9c7aefb12ea94b386a53232221`) and the representative battery (`bench/ha_real_battery.json`) via `bench/profile_battery.sh` + `bench/ha_benchmark.py`, with CTX 16384, q8_0 KV, `--cache-reuse 256`, `--reasoning-budget 160` + wrap-up message, and the shipped spec flags `--spec-type draft-dspark,ngram-mod --spec-draft-n-max 3 --spec-draft-n-min 0 --spec-ngram-mod-n-max 3 --spec-ngram-mod-n-match 8`. Only the `-md` drafter (or the named draft knob) changed. Raw results are in `bench/results/ha_S-*`, `mem_S-*.json`, and `ha_S-manifest.json`.

## TL;DR

- **No config-only draft knob moves the battery.** Draft KV quantization (`-ctkd`/`-ctvd q8_0`/`q4_0`) only shrinks the draft KV cache (32 → 17/9 MB) and leaves speed flat or slightly worse; `--spec-draft-n-ubatch 4`, draft threads, poll and prio are flat; `-ngld 0` puts the drafter on CPU (~47 ms/call) and collapses to ~79 tok/s.
- **The drafter pass is ~18-20% of decode time** (`-lv 4` per-impl stats; 7.2 ms/call at Q8_0, 6.0 ms/call at Q4_0); ngram-mod's own pass is free (~0.003 ms/call). A Q4_0 drafter cuts draft cost ~16% and total memory ~120 MB.
- **Q4_0 drafter (locally quantized from the pinned F16) is a real but below-gate win:** interleaved paired 5-block A/B moved 69.4 ± 5.5 → 72.1 ± 4.5 tok/s (+3.9%, all 5 paired block means positive, per-rep delta +2.76 ± 2.81, mean +2.76 ± 1.44 on block means), total 43.8 → 42.3 s, pooled accuracy 90.3% vs 89.7%, acceptance 0.402 → 0.404, mean len 2.31 → 2.32, peak 5734-5774 → 5623-5647 MB, VmSwap 0; a deterministic 14-case replay (temperature 0, seed 42) was byte-identical in text, reasoning and tool calls. It falls short of the ≥5% gate and would need bootstrap-time quantization (641 MB F16 fetch + a `llama-quantize` build target) for reproducible pinned provenance.
- **Other quant levels are worse** (Q4_K_M/Q5_K_M/Q6_K/IQ4_NL/IQ4_XS/Q3_K_M/Q2_K lose draft-pass speed or acceptance; IQ3_XS needs an imatrix).
- **LiquidAI's official Q4_0 drafter is directly fetchable but is a different drafter variant** (5 blocks, `block_size` 9, `target_layers` [3,7,11,19,23]) that drafts slower per call (11.6 ms/call) and measured flat vs Q8_0 (70.0 ± 6.0 tok/s over 7 reps, acceptance 0.481).

## Representative battery results

All labels use the shipped spec flags; `-md` is the only difference unless noted. `base` is three fresh 5-rep blocks with Q8_0; the paired A/B is five interleaved blocks (`S-ab1-q8-{1,2,3}`, `S-ab1-q4-{1,2,3}`, `S-ab2-q8-{1,2}`, `S-ab2-q4-{1,2}`), Q8_0 then Q4_0 within each block, 3 reps each.

| config | blocks / reps | tok/s | total s | pooled acc | acceptance | mean len | mean TTFT s | peak MB | VmSwap kB |
|---|---|---|---|---|---|---|---|---|---|
| Q8_0 baseline (`S-base-*`) | 3 / 15 | 71.3 ± 5.6 | 42.5 ± 4.0 | 87.7% (171/195) | 0.413 | 2.345 | 0.243 | 5738-5754 | 0 |
| paired Q8_0 (`S-ab1/2-q8-*`) | 5 / 15 | 69.4 ± 5.5 | 43.8 ± 3.5 | 90.3% (176/195) | 0.402 | 2.307 | 0.267 | 5734-5774 | 0 |
| paired Q4_0 (`S-ab1/2-q4-*`) | 5 / 15 | 72.1 ± 4.5 | 42.3 ± 3.8 | 89.7% (175/195) | 0.404 | 2.321 | 0.267 | 5623-5647 | 0 |
| Q4_0 screens (`S-draft-q4_0-*`) | 2 / 8 | 74.5 ± 6.0 | 41.4 ± 4.9 | 84.6% (88/104) | 0.403 / 0.447 | 2.332 / 2.447 | 0.256 | 5609-5613 | 0 |
| LiquidAI official Q4_0 (`S-official-q4*`) | 2 / 7 | 70.0 ± 6.0 | 43.5 ± 4.4 | 90.1% (82/91) | 0.481 | 2.538 | 0.253 | 5740-5751 | 0 |
| all Q8_0 controls (base + paired) | 8 / 30 | 70.4 ± 5.5 | 43.2 ± 3.7 | 89.0% (347/390) | 0.4075 | 2.326 | 0.255 | 5734-5774 | 0 |
| all Q4_0 (paired + screens) | 7 / 23 | 73.0 ± 5.0 | 42.0 ± 4.1 | 88.0% (263/299) | 0.4132 | 2.350 | 0.263 | 5609-5647 | 0 |

Paired per-block deltas (Q4_0 − Q8_0 tok/s): +1.9, +4.9, +1.9, +3.6, +1.5; per-rep deltas +2.76 ± 2.81 (sem 0.73). The Q4_0 win is reproducible but ~3.7-3.9% — below the gate. Accuracy is statistically flat (within the known ±5-10% case wobble), acceptance and mean len are flat, and the deterministic replay was identical.

## Deterministic replay and draft-pass diagnostics

The deterministic representative-battery replay (temperature 0, seed 42, max_tokens 256, fresh server per run) produced identical text, reasoning and tool calls on all 14 cases for Q8_0 vs Q4_0. Mean decode was 63.79 tok/s (Q8_0) → 65.83 (Q4_0), 65.16 (Q4_0 + draft KV q4_0), 66.07 (Q4_0 + draft ubatch 4).

`-lv 4` per-impl statistics + server eval timing on the deterministic replay show where the drafter time goes:

| config | draft-dspark calls | draft ms/call | draft ms total | eval ms total | draft share | ngram-mod ms/call |
|---|---|---|---|---|---|---|
| Q8_0 (`S-diag2-q8`, 2 battery reps) | 2019 | 7.237 | 14610.8 | 78098 | 18.7% | 0.003 |
| Q4_0 (`S-diag3-q4`, 2 battery reps) | 2143 | 5.959 | 12771.0 | 79675 | 16.0% | 0.003 |
| Q8_0 (`det-q8`) | 1211 | 7.205 | 8725.6 | 43527 | 20.1% | 0.003 |
| Q4_0 (`det-q4`) | 1215 | 6.043 | 7342.6 | 42326 | 17.4% | 0.002 |
| Q4_0 + `-ctkd/-ctvd q4_0` (`det-q4-kv4`) | 1209 | 6.541 | 7907.9 | 42763 | 18.5% | 0.002 |
| Q4_0 + `--spec-draft-n-ubatch 4` (`det-q4-ub4`) | 1215 | 5.925 | 7198.9 | 42103 | 17.1% | 0.003 |

## Quantization sweep

The pinned upstream drafter repo (`rasyosef/LFM3-1.7B-DSpark-GGUF`) only publishes Q8_0 and F16/BF16. We fetched the F16 file once (SHA-256 `e19a9316efa5bfc3c81705747b643efcb6d1cd177dfafcef26ddceabf27e1600`, 641,001,856 bytes, matching the HF LFS oid) and built `llama-quantize` from the existing v1.2.0 source tree (`cmake --build build --parallel 2 --target llama-quantize`, md5 `1221e647b127c7765304dbff3b9a308c`). `llama-quantize` handles the DSpark `dflash` architecture out of the box: the Markov head (`markov_w1`/`markov_w2`) and backbone quantize, `output.weight` stays Q6_K, `d2t` stays I64.

| file | size bytes | size | draft-only tok/s | draft ms/call | note |
|---|---|---|---|---|---|
| DSpark-Q8_0 (shipped, upstream) | 344,551,712 | 328.6 MiB | 62.6 ± 0.0 | 7.17 | baseline |
| DSpark-F16 (upstream, quantize source) | 641,001,856 | 611.3 MiB | n/a | n/a | SHA-256 pinned above |
| DSpark-Q4_0 (local, from F16) | 203,345,248 | 186.07 MiB | 68.2 ± 0.0 | 5.84 | best local; 31 Q4_0 + 19 F32 + 1 Q6_K + 1 F16 + 1 I64 |
| DSpark-Q4_0 (`--pure`, `--output-tensor-type q4_0`) | 186,449,248 | 169.96 MiB | 67.1 (2 reps) | 5.71 | output tensor in Q4_0; no gain |
| DSpark-Q4_K_M | 210,373,984 | 192.78 MiB | 64.1 ± 0.1 | 6.92 | slower than Q4_0 |
| DSpark-Q5_K_M | 238,300,512 | 219.41 MiB | 62.5 ± 0.3 | 6.99 | |
| DSpark-Q6_K | 267,972,448 | 247.71 MiB | 61.6 ± 0.1 | 7.88 | |
| DSpark-IQ4_NL | 203,869,536 | 186.57 MiB | n/a on battery | n/a | combo probe 123.3 |
| DSpark-IQ4_XS | 196,167,008 | 179.23 MiB | 61.7 ± 0.1 | 7.31 | slower than Q4_0 |
| DSpark-Q3_K_M | 179,784,544 | 163.60 MiB | 60.4 ± 0.2 | 7.80 | acceptance drops |
| DSpark-Q2_K | 152,392,032 | 137.48 MiB | 58.8 ± 0.3 | 6.98 | acceptance drops (mean len 1.78) |
| DSpark-IQ3_XS | — | — | — | — | failed: requires an imatrix |
| LiquidAI official Q4_0 (upstream) | 192,662,304 | 183.7 MiB | 58.1 ± 0.1 | 10.97 | different 5-block/block_size 9 variant |

The draft-only probe is `fast_bench.py` (200 tokens, "Write a short paragraph about the history of home automation", temperature 0, 2-4 reps, `--spec-type draft-dspark` only). The warm combo probe on the same prompt is ngram-heavy and flat across drafter quants (~123-125 tok/s Q8_0/Q4_0/Q4_K_M/Q5_K_M/Q6_K/IQ4_NL/IQ4_XS), which is why the representative battery is the scoreboard. Q4_0 also quantized from the shipped Q8_0 with `--allow-requantize` produces the same 203,345,248-byte layout without fetching F16, but was not battery-measured.

## Config-only draft knobs (rejected)

| knob | probe / deterministic result | conclusion |
|---|---|---|
| `-ctkd q8_0 -ctvd q8_0` | combo 124.5 tok/s, draft 8.07 ms/call (vs 7.2-7.8 baseline); draft KV 32 → 17 MB; with Q4_0 draft 6.645 ms/call | flat, memory-only |
| `-ctkd q4_0 -ctvd q4_0` | combo 125.0, draft 8.03 ms/call; draft KV 32 → 9 MB; with Q4_0 draft 6.541 ms/call; deterministic 65.16 vs 65.83 tok/s | flat/slightly worse |
| `--spec-draft-n-ubatch 4` | combo 124.7 tok/s, draft 7.55 ms/call; Q4_0 deterministic 66.07 tok/s, 5.925 ms/call | flat |
| `--spec-draft-ngl 0` | 79.2 tok/s, draft 46.8 ms/call | CPU drafter, much worse |
| `--spec-draft-threads` 1-4 | prior sweep `ha_Q-manifest`: identical draft ms | flat |
| `--spec-draft-override-tensor` | drafter already fully offloaded to GPU; `-ngld 0` shows the CPU fallback is much worse | not useful |
| LiquidAI official Q4_0 at `n_max` 4 / 9 | draft-only 66.6 / 47.1 tok/s (`n_max` 3: 58.1); `n_max` 9 mean len 2.39 but drafts slower | worse |

## Provenance and maintainability

The shipped drafter is fetched pinned by SHA-256 in `bootstrap.sh` (`rasyosef/LFM3-1.7B-DSpark-GGUF` `LFM3-1.7B-DSpark-Q8_0.gguf`, `ef29c215...`). Shipping a local Q4_0 drafter would need either a pinned hosting URL (none) or a bootstrap-time quantization step: fetch the 641 MB F16 file (pin `e19a9316...`), add `llama-quantize` to the llama.cpp build target in `deps/build-llamacpp.sh`, and quantize with a hash check on the output. Given the measured +3.7-3.9% (below the >=5% gate) and the added bootstrap complexity (641 MB extra download + a second built binary + quantization step), it is not worth shipping. No code or config changed; this branch only archives the sweep and records the rejected experiments in the docs.

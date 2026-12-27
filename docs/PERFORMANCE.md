# Performance notes

These are the measurements behind smalltalk's defaults, taken on the target hardware: an NVIDIA Jetson Orin Nano Super (8 GB) running L4T 36.4.4, JetPack 6.x, CUDA 12.6, with the full voice stack resident. The README tells you how to install and run it; this file is for deciding whether to change a knob, understand why the shipped configuration was chosen, or repeat an experiment.

The short version: the stack fits with ~1.6-1.9 GB headroom and never swaps, and speculative decoding is the lever that gets past the GPU's batch-1 memory-bandwidth ceiling without trading away quality. The shipped LLM is LFM3-1.7B QAD-Q4_0 with a derived Q5_K tied embedding/output head, LiquidAI's official DFlash2-Q4_0 drafter with a derived draft-only Q4_0 output head, `draft-dflash2,ngram-mod` speculation, `SPEC_N_MAX=7`, `SPEC_NGRAM_MATCH=8`, and f16 KV.

## Cache states and current headline

Speculative decoding keeps its n-gram table (`ngram-mod`) and prompt/KV prefix cache inside the `llama-server` process, so decode speed depends on whether a request is the first pass the server has seen. Every decode number in this repo now names one of three cache states:

- **Cold cache** — repeat 1 of the frozen 14-request representative battery on a fresh server, after only the harness's tiny "Say hi." warmup. The first battery case pays the cold prompt prefix (~3.8k system+tools tokens), and `ngram-mod` has not seen the battery's phrases yet. This is the conservative first-pass rate and the closest battery number to a household whose requests never repeat.
- **Warm cache** — mean of repeats 2-5 of the same frozen battery on that same server. `ngram-mod` has now seen the battery's outputs and the prompt prefix is cached, so this is repeated traffic within one server lifetime, not a first-pass number.
- **Hot cache** — a single fixed prompt repeated: two warmup requests followed by five timed 200-token temperature-0 requests (`fast_bench.py`, fresh server). Both the prompt cache and n-gram table are fully populated for the identical prompt. This is a ceiling for a repeated request, not a battery average. Earlier docs called this the warm deterministic probe; it is renamed hot cache to distinguish it from warm-cache battery repeats.
- **All-five mean** — the arithmetic mean of repeats 1-5 (cold and warm mixed). Reports before 2026-12-27 quoted this as the battery speed; it is biased above the cold-cache rate because repeats 2-5 keep the n-gram table and prompt prefix warm (current blocks: 133.50 all-five vs 115.98 cold, +15.1%; v0.9.0: 59.41 vs 54.05, +9.9%; across the 146 top-level five-repeat blocks repeat 1 averages 17.1% below repeats 2-5). Archived result files are unchanged; historical tables later in this file keep their original numbers with this caveat.

Original baseline is llama.cpp v0.9.0 (`cd959bae99`) with the upstream LFM3-1.7B QAD-Q4_0 target (Q6_K tied embedding) and community DSpark-Q8_0 drafter (`draft-dspark,ngram-mod`, `SPEC_N_MAX=3`, default `n_match=24`). Current is the shipped P2-04 configuration (LFM3 QAD-Q4_0 with derived Q5_K tied embedding, derived DFlash2-Q4_0 draft-head drafter, `SPEC_N_MAX=7`, `SPEC_NGRAM_MATCH=8`, f16 KV, six local llama.cpp patches).

| cache state | original v0.9.0 | current (P2-04) | total improvement |
|---|---:|---:|---:|
| **cold cache** (battery repeat 1) | 54.05 tok/s | **115.98 ± 3.43 tok/s** | **+114.6% (2.15×)** |
| **warm cache** (battery repeats 2-5) | 60.74 tok/s | **137.88 ± 6.07 tok/s** | **+127.0% (2.27×)** |
| **hot cache** (single-prompt probe) | 114.48 ± 0.90 tok/s | **308.87 ± 0.63 tok/s** | **+169.8% (2.70×)** |
| all-five battery mean (mixed; historical) | 59.41 tok/s | 133.50 ± 4.87 tok/s | +124.7% (2.25×) |

The current cold/warm/all-five rows average the 20 interleaved P2-04 candidate blocks (`ha_AB-hq-B1`..`B20`); cold is each block's repeat-1 value, warm is each block's mean over repeats 2-5, and all-five is each block's mean over repeats 1-5. The original baseline rows use the five-repeat run `ha_N-llama-v090-spec`: cold is repeat 1, warm is the mean of repeats 2-5, and all-five is the mean of all five repeats. The current hot row is the five-rep probe `ha_AB-probes/probe-hq4f16-spec.out` (fresh server, `fast_bench.py`, prompt "Write a short paragraph about the history of home automation.", temperature 0, 200 tokens, 2 warmups + 5 timed reps). The original hot row was re-measured on 2026-12-27 with the preserved v0.9.0 binary (`/home/tweedge/llama-server-v0.9.0`, md5 `85ff7b578e1e7f46ca37362d1dfc9aba`) and the original QAD-Q4_0 + DSpark-Q8_0 config, archived as `bench/results/ha_AE-v090-hot-probe.txt`: 114.48 ± 0.90 tok/s (five reps; old v0.9.0 emitted `prompt_n=20` vs v1.2.0's `prompt_n=4`, reflecting the different server versions' prompt-cache handling; the quoted figure is decode tok/s). The previously recorded 123.8 tok/s probe belonged to the later v1.2.0 + three-patch starting point (`main 26edb16`), not the v0.9.0 baseline.

### Progress by merged change

Each row is a paired block comparison at that point in the campaign, not one continuous chain; percentages do not multiply exactly to the cumulative total. Cold is repeat 1; warm is repeats 2-5; all-five is the old mixed mean kept for comparison.

| change | cold cache | warm cache | all-five mean |
|---|---:|---:|---:|
| PR #9: llama.cpp v1.2.0 (Orin single-column MMVQ) | 54.05 → 56.22 (+4.0%) | 60.74 → 61.79 (+1.7%) | 59.41 → 60.68 (+2.1%) |
| PR #10: small-k gate/up split (#33019) | 56.22 → 56.42 (+0.3%) | 61.79 → 66.01 (+6.8%) | 60.68 → 64.09 (+5.6%) |
| PR #11: Q4_0 few-row MMQ verify kernel | 56.42 → 62.46 (+10.7%) | 66.01 → 73.63 (+11.5%) | 64.09 → 71.39 (+11.4%) |
| PR #12: `SPEC_NGRAM_MATCH=8` | 62.26 → 63.29 (+1.6%) | 72.09 → 78.08 (+8.3%) | 70.12 → 75.12 (+7.1%) |
| PR #15: CPU penalties sampler index fast path (#33509) | 65.19 → 75.22 (+15.4%) | 75.96 → 92.02 (+21.2%) | 73.80 → 88.66 (+20.1%) |
| PR #17: Q5_K tied embedding | 75.64 → 78.03 (+3.2%) | 89.11 → 94.32 (+5.8%) | 86.42 → 91.06 (+5.4%) |
| PR #18: official DFlash2-Q4_0 drafter | 79.21 → 94.72 (+19.6%) | 96.89 → 115.99 (+19.7%) | 93.35 → 111.74 (+19.7%) |
| PR #19: DFlash2 inject/draft graph arenas (#35740) | 94.46 → 101.53 (+7.5%) | 118.00 → 125.30 (+6.2%) | 113.29 → 120.54 (+6.4%) |
| PR #21: sampler top-k fast path + verify-clone gate | 99.37 → 106.23 (+6.9%) | 125.81 → 134.66 (+7.0%) | 120.53 → 128.98 (+7.0%) |
| PR #23: f16 KV + draft-only Q4_0 head | 107.94 → 115.98 (+7.5%) | 134.91 → 137.88 (+2.2%) | 129.51 → 133.50 (+3.1%) |

The ngram lookup-key change (`SPEC_NGRAM_MATCH=8`) is mostly a warm-cache gain: cold moves +1.6% in its paired block, while repeated traffic gains +8.3% as the n-gram table has more phrases to match. That is why the campaign's historical all-five headline (+7.1%) overstated its first-pass effect. P2-04's f16 KV + draft head is the reverse: candidate vs baseline is +7.5% cold and +2.2% warm, because cold traffic has lower acceptance and runs more verify steps per generated token, so the fixed per-step KV-conversion saving applies more often per token; its per-verify-step time fell in all 20 block pairs.

## How these numbers were measured

- **RAM** is `MemTotal − MemFree − Cached` (or `tegrastats` RAM used/total) for system headroom, plus per-process PSS from `/proc/<pid>/smaps_rollup` and iGPU allocations from `/sys/kernel/debug/nvmap/iovmm/clients`. On Jetson the iGPU driver allocates kernel memory that per-process RSS cannot see; a `llama-server` showing 650 MB RSS can be sitting on 2.1 GB of nvmap.
- **Swap** is `/proc/<pid>/status` `VmSwap`, plus `free -h` and `swapon --show`. Every service is pinned `MemorySwapMax=0`, so the expected answer is zero.
- **Reboot for a clean memory baseline.** Stopping a service frees its RSS, but page cache and the nvgpu pool persist until something reclaims them; a fresh boot gives a repeatable `MemAvailable` starting point.
- **Speed** is quoted as decode tok/s from llama-server's own `timings.predicted_per_second`. Battery decode is reported as cold cache (repeat 1) and warm cache (mean of repeats 2-5); the deterministic single-prompt run is hot cache. The historical five-repeat average is a cold+warm mix and is labelled "all-five mean" where kept. The current battery reports tok/s; the older synthetic battery also recorded words per second, which is not comparable.
- **Power** is whole-board `VDD_IN` from `tegrastats`, sampled at 0.5 s, with the stack resident and the clock state reported.
- **Accuracy** is n=1 per scenario against a frozen battery. The synthetic battery sends `temperature: 0.1`; the representative battery sends no sampling override (stream + `parallel_tool_calls` + `stream_options`, the real HA request defaults), so it runs at llama-server's defaults. Accuracy wobbles ±5-10% between runs (the representative battery has 13 scored cases, so a single case is 7.7%); tok/s and latency are stable. Read accuracy as a signal, not a decimal.

## Where the latency goes

The pipeline is: user stops speaking → STT finalizes → LLM generates → TTS streams. Two moments matter to a person: when reply speech *starts*, and when it *finishes*.

| stage | cost | note |
|---|---|---|
| STT finalize (2 s utterance) | ~0.3 s | whisper.cpp tiny.en F16 on CUDA; p50 0.32 s, p95 0.39 s over 64 requests; scales weakly with utterance length |
| LLM prefill, warm follow-up | 0.2-0.3 s | v1.2.0 prefix reuse hits the shared system+tools prefix; the new tail prefills at ~800-1200 tok/s |
| LLM prefill, first turn | ~2.3 s | ~3.8k-token system+tools prompt at ~1600 tok/s on a cache miss (v1.2.0) |
| LLM decode | 116 tok/s cold / 138 tok/s warm battery mean (shipped config) | 309 tok/s hot single-prompt probe; spec-off: 71 tok/s hot-cache single-prompt probe, 52.7 tok/s historical all-five battery mean before the sampler patches; per-case rate varies with acceptance |
| first sentence → TTS | ~8-12 tokens | TTS starts at the first sentence boundary |
| TTS time-to-first-chunk | 0.55-0.66 s short, 1.0-1.2 s medium, 4.7 s worst-case | Kokoro fp16 on CUDA, Wyoming streaming, 24 kHz |
| TTS sustained | 2.5-5.9× realtime | 1.6 s reply: 0.55-0.66 s wall; 15 s reply: 3.1 s wall; 27.6 s long-form: 4.7 s wall |

### Worked example: a short reply with a warm prompt cache

"What is the capital of France?" after the prompt prefix is cached (measured on the live stack):

| milestone | time |
|---|---|
| STT transcript ready | ~0.3 s |
| first reasoning token | ~0.12 s after the request |
| first sentence complete | ~1.15 s after the request (78 tokens decoded) |
| TTS first audio chunk | ~0.55 s after the first sentence |
| **reply speech starts** | **~2.0 s after the user stops speaking** |
| reply audio duration | ~1.6 s for a short spoken answer |

HA tool turns take longer: the first turn decodes a 160-token reasoning pass plus a tool call (measured 7.7 s: 3.3 s prefill + 4.3 s decode), and the follow-up answer decodes another thinking pass before speaking (measured 5.2 s: 0.4 s prefill + 4.7 s decode). Speech completion is dominated by the playback duration of the answer, not synthesis: TTS runs 2.5-5.9× faster than real time and streams sentence by sentence, so longer answers extend completion proportionally without delaying the start.

### Prompt-cache latency: cold versus warm

| path | latency |
|---|---|
| warm prompt-cache hit (HA follow-up) | ~100-600 new tokens prefilled in 0.12-0.45 s; first token 0.15-0.5 s; first content ~3.8 s on a long thinking pass (v1.2.0) |
| cold prompt prefix (~3.8k tokens) | 2.26 s prefill at ~1616 tok/s before the first token (v1.2.0); full turn ~4.8-5.4 s |
| service restart | llama-server healthy ~7 s after start; the startup self-test adds ~14 s before the unit is ready |
| representative battery mean TTFT | 0.25 s with v1.2.0 (first cold-prefix case 2.29 s, subsequent cases 0.14-0.50 s); v0.9.0 was 1.37 s across cold-prefix first turns (2.36 s) and warm-prefix turns (0.39 s) |

llama.cpp logs `cache_reuse is not supported by this context, it will be disabled` for LFM3's short-conv/recurrent state; the `--cache-reuse` flag is still passed but plain LCP prefix reuse is what keeps the warm path warm (measured: 3585 of 3947 prompt tokens reused on a follow-up). The static Home Assistant Assist prefix is reused across turns, so only the new utterance is prefilled. Anything that churns the prefix - changing the tool list or the system prompt often - pays the cold prefill again.

## The Home Assistant batteries

Two frozen batteries live in `bench/`:

- `bench/ha_benchmark.py` + `bench/ha_battery.json`: the original 30-scenario synthetic battery (20 tool scenarios from the HA Assist API surface, including no-tool negatives, plus 10 factual/brevity scenarios) with identical prompts and `max_tokens` for every profile. It reports per-scenario decode tok/s, latency, tool accuracy, quality accuracy, and brevity.
- `bench/ha_real_battery.json`: the representative battery built from 14 real Home Assistant Assist requests captured on 2026-12-20 through the optional LLM request log. It holds the real 17-tool set, the real system prompt with household details sanitized, and 14 scripted requests including multi-turn tool loops, replayed with streaming, `parallel_tool_calls`, and no `max_tokens`/temperature override (the same way HA sends them). Cases are scored on tool call / answer content / brevity; tool calls must name a declared tool, numeric arguments match exactly, and trajectory-only steps are marked `timing` and excluded from the accuracy denominator.

The representative battery is the primary scoreboard for tuning today; the synthetic battery remains useful for quick checks because its 30 scenarios cover more of the HA API surface.

`bench/profile_battery.sh` is the harness used for sweeps: it starts `llama-server` with exactly `serve.sh`'s flags, refuses to run if a server already owns the port, runs a `<80 MB` `MemAvailable` watchdog, runs N battery reps, and writes a `mem_<label>.json` with peak `MemTotal−MemFree−Cached` and the server's `VmSwap`. `bench/sweep_frontier.sh` drives the LFM3 quant, spec, and reasoning stages on top of it. `scripts/fetch-models.sh` pulls extra LFM3 GGUFs for quant/drafter matrices.

Archived results are in `bench/results/`: `ha_L-*` is the 2026-12-20 speculative-decoding sweep on the representative battery (with `ha_L-manifest.json` mapping every label to its flags and acceptance, and `mem_L-*.json` for peak memory), `ha_M-*` are the 2026-12-20 docs-refresh validation runs on the shipped configuration, `ha_N-*` are the 2026-12-22 llama.cpp v1.2.0 validation runs against v0.9.0 (`ha_N-manifest.json` has the summary, `mem_N-*.json` the memory samples), the `ha_O-*` are the 2026-12-22 small-k gate/up split backport validation (`ha_O-manifest.json`, `mem_O-*.json`), the `ha_P-*` are the 2026-12-22 Q4_0 few-row MMQ verify-batch validation (`ha_P-manifest.json`, `mem_P-*.json`), `ha_Q-*` are the 2026-12-23 speculative-decoding knob sweep on the same verify path (`ha_Q-manifest.json`, `mem_Q-*.json`), `ha_T-*` are the 2026-12-23/24 spec-step profiling and CPU penalties-index patch runs (`ha_T-manifest.json`, `mem_T-*.json`, `ha_T-report.md`), `ha_V-*` are the 2026-12-24 LLM output-head (tied `token_embd`) quantization sweep and agent blind-judge captures (`ha_V-manifest.json`, `mem_V-*.json`, `ha_V-report.md`, `ha_V-judge-*`),  `ha_W-*` are the 2026-12-25 DFlash2 drafter acceptance sweep, agent blind-judge captures and probes (`ha_W-manifest.json`, `mem_W-*.json`, `ha_W-report.md`, `ha_W-judge-*`, `ha_W-probe-results.txt`), `ha_Z-*` are the 2026-12-25 P2-02 post-arena profile, full-block and sampler-fast-path runs (`ha_Z-manifest.json`, `ha_Z-report.md`), and `ha_AB-*` are the 2026-12-26 P2-04 f16 KV + draft-only Q4_0 output head runs (`ha_AB-manifest.json`, `ha_AB-report.md`, `ha_AB-judge-*`, `ha_AB-judge/`, `ha_AB-stress/`, `ha_AB-probes/`, `ha_AB-greedy/`). Older `ha_*` archives are kept for provenance. Old result files are never edited.

## Shipped configuration (2026-12-24/25 snapshot)

This historical snapshot predates P2-04; see "Cache states and current headline" above for current shipped numbers and the corrected cold/warm/hot split. Most battery decode numbers in this snapshot are mixed cold+warm repeat means (five repeats for spec-on rows; the spec-off rows are three-repeat means), and its probe numbers are hot-cache single-prompt probes. The P2-04 section below describes the current flags and measurements.

Measured 2026-12-24 on jetson-voice.lan with STT/TTS resident and the v1.2.0 binaries (`7b923e60af` + local `mmvq-orin-crossover.patch` + `mmvq-smallk-split-gateup.patch` backport of upstream #33019 + `mmq-few-q4_0.patch` + `sampler-penalties-index.patch` backport of upstream #33509; same model/drafter and flags as shipped; the service itself was stopped for the benchmark). Experiment 08 (2026-12-25) added `dflash2-arena-reuse.patch` (upstream #35740) on top: paired 6x5-rep blocks moved 113.29 ± 13.09 → 120.54 ± 13.23 tok/s (+6.4%; +8.94% vs the exact prior binary), total 29.45 → 27.85 s, third paired ABBA confirmation on the final deployed binary 111.48 → 120.51 tok/s (+8.1%), hot-cache deterministic spec probe 258.05 → 262.41 tok/s (+1.7% sequential paired), spec-off unchanged 68.82 tok/s, deterministic replay 14/14 identical, peak 5641-5650 MB, VmSwap 0 (`bench/results/ha_X-report.md`):

| metric | value |
|---|---|
| model | LFM3-1.7B QAD-Q4_0 with derived Q5_K tied embedding (`LFM3-1.7B-QAD-Q4_0-embQ5_K.gguf`) + LiquidAI official DFlash2-Q4_0 drafter (`LFM3-1.7B-DFlash2-Q4_0.gguf`), `draft-dflash2,ngram-mod`, `SPEC_N_MAX=7`, `SPEC_NGRAM_MATCH=8`, 16k q8_0 KV (all pre-P2-04; current config in the P2-04 section) |
| representative battery accuracy | paired 5-rep blocks 87.7% (171/195) for the Q5_K-embedding target vs 87.2% (170/195) for the upstream QAD-Q4_0 baseline; fresh 2x paired capture 27/28 vs 24/28; agent blind judge 6 wins / 1 loss / 81 ties (full detail in `ha_V-report.md`). The synthetic 30-scenario battery pools to 89.6% (215/240) vs 86.7% (208/240) baseline. The earlier penalties-patch 88.7-tok/s benchmark was 86.2% pooled vs 90.8% baseline within wobble |
| representative battery decode | with the DFlash2-Q4_0 drafter (experiment 07, 4x5-rep paired blocks): 111.73 ± 12.81 tok/s vs 93.35 ± 9.55 for the DSpark-Q8_0 baseline (+19.7%; candidate block means 106.6-116.8 vs baseline 90.5-95.9, all four candidate blocks above all four baseline blocks); total battery time 30.11 s vs 33.91 s; TTFT 0.234 s vs 0.240 s. Before that, with DSpark: Q5_K strong blocks 92.69 ± 9.85 (15 reps / 3x5-rep blocks vs 88.79 ± 7.93 over 2 baseline blocks = +4.39% unpaired; post-deploy paired 2x5 blocks 86.41 ± 8.37 → 91.06 ± 7.87, +5.38%); baseline upstream QAD-Q4_0 with the Q4_0 few-row MMQ kernel, `SPEC_NGRAM_MATCH=8` and the CPU penalties-index patch 88.7 ± 8.2 tok/s (15 reps / 3 paired blocks; earlier ha_Q archive 75.1 ± 7.3; ha_P 71.4 ± 5.7; split-gateup 64.1 ± 4.8; v1.2.0 alone 60.7 ± 2.8; v0.9.0 59.4 ± 4.1) |
| representative battery total | DFlash2 + Q5_K 30.11 s vs DSpark + Q5_K 33.91 s (experiment 07 paired blocks); earlier Q5_K strong blocks 34.75 s vs 35.35 s baseline (post-deploy paired 35.24 vs 35.88 s) (upstream 88.7-tok/s run: 35.5 s; baseline same session 41.8 s; ha_Q 39.9 s; ha_P 43.8 s; split-gateup 47.6 s; v1.2.0 alone 49.9 s; v0.9.0 67.4 s) |
| representative battery TTFT | 0.234 s mean on the DFlash2 paired blocks (0.240 s DSpark baseline); 0.239 s mean on the Q5_K paired blocks (0.240 s baseline); upstream QAD-Q4_0 0.241 s (first cold-prefix case; subsequent cases reuse the prefix; ha_P 0.247 s; v1.2.0 alone 0.253 s; v0.9.0 1.37 s) |
| speculation off (same battery, Q4_0 few-row MMQ build, measured before the penalties-index patch) | 52.7 tok/s, 55.2 s total, 87.2% accuracy (split-gateup 52.7 tok/s, 54.2 s; v1.2.0 alone 47.4 tok/s, 60.7 s, 87.2%; v0.9.0 38.3 tok/s, 89.6 s, 79.5% over 3 reps). Spec-off also gains from the patch: deterministic probe 57.3 -> 66.5 tok/s (+16%) |
| peak memory under battery | DFlash2-Q4_0 drafter + Q5_K target: 5794-5875 MB peak across the four candidate blocks (baseline 5781-5788 MB), `VmSwap` 0; ~+10-85 MB vs the 344 MB DSpark-Q8_0 file because the 232 MB DFlash2-Q4_0 drafter needs a larger draft KV/feature buffer; Q5_K-embedding target with DSpark: 5551-5557 MB peak, `VmSwap` 0 (vs 5628-5634 MB on its paired QAD-Q4_0 blocks); the post-deploy final paired confirmation read higher absolute peaks, 6214-6283 MB vs 6162-6487 MB baseline (likely page cache from the preceding stress test), still VmSwap 0; upstream QAD-Q4_0 `MemAvailable` min ~1.7 GB, service `VmSwap` 0, peak used 5668-5754 MB on the `ha_T` paired blocks (5694 MB on the earlier `ha_Q` `SPEC_NGRAM_MATCH=8` runs; 5724 MB with the backport before; 5972 MB on v1.2.0 alone). Full voice-stack stress test with Q5_K deployed: see `ha_V-report.md` |
| board power | 4.77 W median idle; 16.37 W median / 17.22 W max under battery load (measured on v0.9.0; not repeated) |

The standalone self-test passed with the shipped flags including `SPEC_NGRAM_MATCH=8` and `sampler-penalties-index.patch`: warmup/TTFT, forced and automatic tool calls, multi-turn cache probe, best decode 139.8 tok/s (same test, same box; the pre-patch self-test measured 80.5 tok/s, split-gateup 106.0 tok/s, and v1.2.0 alone 76.8 tok/s — the self-test's best-decode number varies with run order). The accuracy differences (v0.9.0 93.8%, v1.2.0 89.2%, backport 89.2%; 5 reps / 13 scored cases) are within the known ±5-10% wobble; the same recurring cases fail in all three. Accuracy is model behavior, not a spec-decode effect: across all 55 scored reps in the spec sweep the recurring failures were `forecast_followup_call` (47/55), `forecast_followup_answer` (19/55), and `temperature_weather_call` (18/55); every other case failed at most 2/55.

## Why the gains happen

At batch 1, GEMVs on this GPU stream at a fixed fraction of LPDDR5 bandwidth: roughly 24% of peak for IQ-LUT quants and 37% for block quants in the v0.9.0 kernel. Dequantization hides under the memory stalls, so non-speculative decode is bounded by weight bytes divided by that rate. That is why non-speculative decode sat at ~38 tok/s on the v0.9.0 representative battery and why "just requantize smaller" buys little.

v1.2.0 includes upstream Orin single-column MMVQ tuning (`ggml-org/llama.cpp#31268`, 2026-11-20), which gives each block four rows instead of one for single-column Q4_0/Q8_0/K-quants, raising the non-speculative batch-1 rate: the same battery moved 38.3 → 47.4 tok/s (+24%) with speculation off. The speculative path is already verify GEMMs, so it moved only 59.4 → 60.7 tok/s (+2%, within the run-to-run spread); its mean accepted length stayed 2.28 tokens/step (acceptance 0.391 vs 0.393).

The local backport of upstream `ggml-org/llama.cpp#33019` (small-k gate/up read splitting, merged 2026-12-18 after v1.2.0) is the second measured step: with it the deterministic hot-cache decode probe moved 51.3 → 57.4 tok/s (+12%), the representative battery moved 60.7 → 64.1 tok/s spec and 47.4 → 52.7 tok/s non-spec, and selftest best decode moved 76.8 → 106.0 tok/s. It splits the fused gate/up weight reads when `small_k` is active and changes the small-k trigger from `<` to `<=`, which brings the K=2048 Q4_0 rows (64 blocks vs 4 warps × 16 blocks/iter) into the optimized path; the verify path itself is unaffected in the fast probe (109 → 110 tok/s).

The local `mmq-few-q4_0.patch` adds Q4_0 to v1.2.0's few-row MMQ kernel (verify batches of 2-24 columns). On the representative battery the spec mean moved 64.1 → 71.4 tok/s (+11%) and acceptance rose 0.393 → 0.414 (mean len 2.28 → 2.38); non-spec stayed 52.7 tok/s, as expected since the few-row path only applies to multi-column verify batches.

The local `sampler-penalties-index.patch` adds upstream PR #33509's history-token index fast path to the CPU `penalties` sampler (see "Why the gains happen" and `ha_T-report.md`): representative battery 73.8 → 88.7 tok/s (+20%), hot-cache deterministic probe 122.9 → 175.5 tok/s (+43%), spec-off probe 57.3 → 66.5 tok/s (+16%), acceptance/accuracy/memory flat, fixed-seed outputs byte-identical.

Other tested kernel knobs did not help and are not shipped (hot-cache deterministic probe, where split-gateup alone is 57.4 tok/s): enabling the DGX-Spark-only L2 prefetch on Orin was neutral to slightly slower (57.3 tok/s hot-cache, and 50.3 → 47.1 tok/s on the cold-cache first pass); doubling `rows_per_block` to 8 was 57.3 tok/s (and 56.5 before its own warmup pass), doubling `nwarps` via the GB10-style `halve_iters` path was 56.2 tok/s (57.2 hot-cache), and both combined with split-gateup were 57.3 / 57.2 tok/s. All are within noise of split-gateup alone. Keep the 4-row / 4-warp ORIN table.

v1.2.0 also changed prompt-cache behavior: across the 5-rep representative battery the mean prompt tokens actually evaluated dropped from 2057 to 232 (the first case of each server lifetime is still a ~3.6k-token cold prefix, subsequent cases reuse the shared prefix), cutting mean TTFT from 1.37 s to 0.25 s and total battery time from 67.4 s to 49.9 s. That is an upstream server improvement, not a flag change. The DSpark-era `SPEC_N_MAX=3` setting was chosen on the v0.9.0 sweep; v1.2.0 kept the same acceptance and block behavior, and experiment 07 later moved to DFlash2 with `SPEC_N_MAX=7`.

Speculative decoding escapes the memory-bandwidth cap by turning hundreds of skinny GEMVs into fat verify GEMMs. It only wins on *accepted* tokens. On LFM3-1.7B the mean accepted length is ~2.2 tokens per verify step at every draft block size, so longer blocks draft mostly rejected tokens: on v0.9.0 `SPEC_N_MAX=3` accepted 0.37 of drafted tokens and measured 56.7 tok/s, while `n_max=7` accepted 0.16 and measured 52.9, and `n_max=9/12` fell to 49.3/48.2. The draft-model block length is the lever; the ngram block size is neutral on this battery.

The ngram-mod lookup key length is the second spec lever on the faster verify path (2026-12-23 sweep, `bench/results/ha_Q-*` + `ha_Q-manifest.json`; numbers below were taken with the then-shipped DSpark drafter at `n_max=3`, and the 7-8 optimum carried over to DFlash2). With llama.cpp's default `--spec-ngram-mod-n-match 24` and `n_max=3`, a 24-token hash key rarely matches on short HA turns, so most drafting fell through to the DSpark drafter. Lowering the key to 8 tokens lets ngram-mod catch templated HA phrasing and tool JSON much sooner: in the paired 5-rep A/B, total draft tokens fell 18416 → 16790 while accepted draft tokens rose 7314 → 7520 (acceptance 0.397 → 0.448, mean len 2.35 → 2.46), decode moved 70.1 ± 7.7 → 75.1 ± 7.3 tok/s, and total battery time fell 44.2 → 39.9 s with accuracy identical (90.8% both). Pooled across all 5-rep blocks in the sweep, baseline was 68.9 ± 0.7 tok/s (7 labels) vs 73.6 ± 1.0 for `n_match=8` (9 labels) and 73.0 ± 1.9 for `n_match=7` (7 labels); the curve is flat 7-8 and regresses at 3-6 and 10-16 (single 5-rep labels: 3: 70.3, 4: 68.0/69.1, 6: 68.7, 10: 72.2, 12: 70.3, 16: 71.0 tok/s; see `ha_Q-manifest.json`). The ngram-mod `n_min` default (48) is kept: with `n_max=3` it means only complete 3-token n-gram chains draft and partial chains are dropped; setting `n_min 0/2` measured the same or slightly worse (71.1 / 73.1 vs 73.6). Longer ngram drafts (`n_max > 3`) or extra ngram drafters (`ngram-simple`, `ngram-map-k`) did not help — drafts longer than the DSpark `n_max=3` exceed the LFM3 recurrent rollback window (`n_rs_seq=3`) and trigger the checkpoint/replay path, and extra drafters mostly displace better DSpark drafts. `SPEC_NGRAM_MATCH=8` is shipped as a separate env knob so `SPEC_N_MAX` stays the shared draft/ngram block size.

CPU sampling is the per-step cost that hides behind the GPU time (2026-12-24 profile, `bench/results/ha_T-report.md` + `ha_T-manifest.json`). An instrumented build measured a ~37 ms verify step before the patch: target verify launch+sync ~21 ms (57%), DSpark draft+inject ~9 ms (24%), and CPU post-decode ~6.7 ms (18%). The dominant CPU item was llama.cpp's `penalties` sampler at 4.94 ms/step: LFM3-1.7B's GGUF embeds `general.sampling.penalty_repeat = 1.1`, `top_k = 50`, `temp = 0.1`, so the sampler runs on every sample, and v1.2.0 hashed all 128k vocabulary candidates through an `unordered_map` per sample even though the penalty history holds at most 64 tokens. `deps/patches/sampler-penalties-index.patch` backports upstream PR #33509's history-token index fast path (update the <=64 history tokens when candidates are still in token-ID order, else fall back to the hash lookup; same penalty math): penalties fell to 0.01 ms/step, total CPU sampling from 6.28 to 1.41 ms/step, and the verify step from 37.1 to 32.3 ms. Paired interleaved representative-battery A/B (3 blocks x 5 reps): 73.8 ± 5.4 -> 88.7 ± 8.2 tok/s (+20.1%), total 41.8 -> 35.5 s, accuracy within wobble (90.8% vs 86.2%), acceptance 0.440 -> 0.428, mean len 2.42 -> 2.37, peak 5657-5754 MB, VmSwap 0; hot-cache deterministic probe 122.9 -> 175.5 tok/s (+43%), spec-off probe 57.3 -> 66.5 tok/s (+16%); deterministic (temperature 0, seed 42) and fixed-seed stochastic (temperature 0.1, seed 42) 14-case replays were byte-identical. The remaining step time is GPU verify/draft compute (target verify ~57-66%, DSpark draft+inject ~25%); the other host-side pieces are small (sampler clone 0.33 ms/step, `top_k` 0.60 ms/step, set_logits 0.69 ms/step, token output 0.04 ms/step).

The DFlash2 draft context had a hidden per-step graph rebuild (2026-12-25, `bench/results/ha_X-report.md`): inject (`embd_row`, no output) and draft (token block, `t_h_nextn`, no logits) batches both have `n_outputs == 0`, so both used `gf_res_prev[0]` and alternated there; the draft graph was rebuilt every draft pass and CUDA graphs were never reused for draft/inject (target graph reused normally). `deps/patches/dflash2-arena-reuse.patch` backports upstream PR #35740 (separate arenas and a lazily created child scheduler sharing the parent compute buffers); graph reuses in a 60-token probe went from 9 to 98 and the paired representative battery moved 113.29 ± 13.09 → 120.54 ± 13.23 tok/s (+6.4%; +8.94% vs the prior deployed binary), total 29.45 → 27.85 s, hot-cache deterministic spec probe 258.05 → 262.41 tok/s (+1.7% sequential paired; 263.20/261.62 at low variance), spec-off probe unchanged (68.82 tok/s), deterministic replay 14/14 identical (re-checked on the final deployed binary md5 6ca36ae2…), agent blind judge 3W/7L/78T, peak 5641-5650 MB, VmSwap 0, full-stack stress 0 errors on the final binary (MemAvailable min ~1.55 GB; do not overlap a 8081 probe server with the resident stack — that operator error OOM-killed TTS once after the first stress window). The remaining verify step (955 steps/rep profile) is target verify launch+sync ~21.7 ms/step, DFlash2 draft ~8.8 ms/step, inject ~2.7 ms/step, CPU post ~2.2 ms/step (sampling 1.7; penalties 0.01, top_k 0.77, set_logits 0.84, clone 0.33).

The post-arena profile (2026-12-25, `bench/results/ha_Z-report.md`) shows the same shape with the draft graph fixed: target verify launch+sync 21.59 ms/step (66%), DFlash2 draft 6.71 ms/step (0.75 launch + 6.61 sync/get_nextn; graph reuses 98 in a 60-token probe), inject 2.42 ms/step (7.4%), CPU post 2.14 ms/step (sampling 1.64 [set_logits 0.79, apply 0.74], clone 0.33, token_out 0.09). `deps/patches/sampler-topk-fastpath.patch` (shipped, P2-02) takes the top-k candidates straight from the raw 128k logits when the default chain's leading active samplers are penalties and top-k (applying the penalty history window on the fly; ties/NaN/grammar-first/reasoning-budget forcing fall back), and skips the per-verify-step 128k `common_sampler_clone` when no target checkpoint restore can happen (`use_ckpt_tgt` false, always at shipped `n_max` 7 = `n_rs_seq` 7). Paired 5-rep representative-battery blocks moved 120.17 ± 13.62 → 130.09 ± 17.67 tok/s (+8.3%) and, on the final binary, 120.53 ± 16.70 → 128.99 ± 15.09 tok/s (+7.0%); hot-cache deterministic spec probe 262.99 → 299.73 tok/s (+14.0%), spec-off probe 68.81 → 70.80 tok/s (+2.9%), deterministic and fixed-seed stochastic replays 14/14 identical, agent blind judge 4W/3L/81T, peak 5755-5793 MB, VmSwap 0, stress clean (final deployed binary md5 fd1164669114847bbd7092c1cdc11ff0). Rejected in P2-02: upstream PR #35503 DFlash2 full-block (`--spec-draft-full-block`; -3.0% paired at `n_max` 7, worse at 8-15) and env ablations (`GGML_CUDA_GRAPH_OPT=1`, `GGML_CUDA_GRAPH_CHUNK_SIZE` 0/256/1024, `LLAMA_KV_ROWS_DISABLE=1`, `LLAMA_DFLASH_DEV=0`, `GGML_CUDA_CONVERT_SCRATCH=0`, `LLAMA_SHARE_COMPUTE_BUFFERS=0`, `GGML_CUDA_DISABLE_FUSION=1`, all flat-to-worse on the hot-cache probe).

Acceptance is drafter-versus-target-family limited, not quant-noise limited: on LFM3 it was invariant across target quants (Q4_0 through Q8_0) for DSpark. The community DSpark drafter was distilled against an F16 target and drifts on quantized targets; novel speech accepts about 2.1-2.9 tokens per step, while templated HA traffic accepts more. `ngram-mod` carries the templated tool-JSON and phrasing where the drafter drifts, and is quality-neutral. The shipped official DFlash2-Q4_0 drafter accepts ~3.3-3.5 tokens per step on the representative battery (mean len 3.35 at `n_max` 7) and follows the same combine-with-ngram-mod pattern.

The stack also carries a local llama.cpp patch, `deps/patches/mmvq-orin-crossover.patch`, which extends the Orin MMVQ→MMQ crossover to IQ and simple quants (upstream PR #28285 covered K-quants only). It is worth 4-10% on verify batches and changes nothing at batch 1.

### Speculative-decoding settings (shipped, DFlash2)

Earlier DSpark-era rows are kept in the historical notes below; the table reflects the shipped DFlash2 config.

| knob | value | why |
|---|---|---|
| `--spec-type` | `draft-dflash2,ngram-mod` | DFlash2 gives ~3.3-3.5 accepted tokens per verify step (block size 16, chain verification); ngram-mod adds free accepted tokens on templated traffic and costs nothing on novel speech |
| `--spec-draft-n-max` | 7 | measured optimum with DFlash2 (6/7 ~109-120 tok/s; 8 ~93, 9/11 ~94); also sets the LFM3 recurrent rollback window (`n_rs_seq = n_max`) |
| `--spec-ngram-mod-n-max` | 7 | shares `SPEC_N_MAX`; with DFlash2, ngram n_max 7 beat 4-6 (~103 tok/s) |
| `--spec-ngram-mod-n-match` | 8 (`SPEC_NGRAM_MATCH`) | llama.cpp's default 24-token hash key rarely matches on short HA turns; 8 is the measured optimum for both drafters (7-8 flat; 3-6 and 10+ regress) |
| `--spec-draft-p-min` | off (0) | no truncation; 0.05-0.1 measured flat/worse with DFlash2 |
| drafter quant | DFlash2 Q4_0 (official) | the official tested build (232 MB); Q4_K_M is ~5% slower, Q8_0 is within noise (−2.7%, +137 MB) |
| target quant | QAD-Q4_0 with derived Q5_K tied embedding | LiquidAI's quality-preserving quantization-aware distill; tied `token_embd.weight` requantized Q6_K → Q5_K at bootstrap (+4-5%, quality preserved) |

## The LFM3-1.7B configuration

LFM3-1.7B is Liquid's successor to LFM2.5: a 1.73B tri-hybrid (24 layers: 13 gated short convolutions, 5 sliding-window attention layers with a 256-token window, 6 global attention layers), 128K vocabulary, 256K-token context ceiling, reasoning-on by default. It needs llama.cpp b11960 or newer; the repo pins llama.cpp **v1.2.0** (`7b923e60af`).

**LiquidAI publishes the official LFM3-1.7B-DFlash2-GGUF drafter**, which now ships (`draft-dflash2`, `SPEC_N_MAX=7`). Earlier notes said LiquidAI published no drafter; that was true at the time of the DSpark sweep: a community `rasyosef/LFM3-1.7B-DSpark-GGUF` (Q8_0 GGUF, distilled via `vllm speculators` against an F16 target) was used until experiment 07 replaced it. The official DFlash2-Q4_0 file loads on v1.2.0, is a matched family pair with LFM3, and measured ~+20% on the representative battery over DSpark (see "DFlash2 drafter" above and `bench/results/ha_W-report.md`).

Sampling: the synthetic battery sends `temperature: 0.1` (no `top_k`/`repetition_penalty` override); the representative battery sends no sampling override at all, matching what HA actually sends. The startup self-test sends Liquid's card values (temperature 0.1, top_k 50, repetition_penalty 1.1).

### Quant choice

All five quantized official GGUFs plus F16 were downloaded and SHA-256-verified against the Hugging Face LFS object ids. Each quantized file ran 3 battery reps at reasoning budget 160 on the 30-scenario synthetic battery, before the drafter existed:

| quant | size | tool acc | quality acc | battery tok/s | peak RAM (stack resident) | swap |
|---|---|---|---|---|---|---|
| **QAD-Q4_0** | **1.05 GB** | **93.3%** | **90.0%** | **39.6** | **5.22 GB** | **0** |
| Q4_K_M | 1.10 GB | 91.7% | 90.0% | 36.9 | 5.28 GB | 0 |
| Q5_K_M | 1.26 GB | 88.3% | 63.3% | 34.6 | 5.35 GB | 0 |
| Q6_K | 1.43 GB | 90.0% | 73.3% | 34.0 | 5.52 GB | 0 |
| Q8_0 | 1.85 GB | 90.0% | 76.7% | 28.7 | 5.97 GB | 0 |
| F16 | 3.47 GB | - | - | - | 7.41 GB | **190 MB (watchdog kill)** |

The smallest official quant wins on accuracy *and* speed. QAD-Q4_0 is LiquidAI's quant-aware distilled build; Q5_K_M's 63% quality is a reasoning-length interaction (below), and Q8_0 is the slowest because larger weights cost more bandwidth at batch 1 on this GPU. F16 does not fit with the voice stack resident: it peaked at 7.41 GB with 190 MB swapped, the memory watchdog killed the server, and every request after that failed with connection-refused. Selection: **QAD-Q4_0**.

### Reasoning budget is the accuracy lever, not the quant

LFM3 always thinks before answering. The synthetic battery's `max_tokens` is fixed at 160 for tool scenarios and 200 for quality scenarios. If the reasoning budget is at or above those caps, the budget wrap-up never fires, `max_tokens` truncates mid-thought, and the scenario fails with an empty answer. That is what happened at the first-pass budget of 256: quality scores of 60-80% that looked like a quant problem but moved with the budget instead.

Sweeping the budget on QAD-Q4_0 (synthetic battery; the archived QAD-Q4_0 runs cover 96/128/160):

| reasoning budget | tool acc (per rep) | quality acc (per rep) | note |
|---|---|---|---|
| 96 (3 reps) | 95 / 90 / 90 | 90 / 90 / 90 | |
| 128 (3 reps) | 95 / 95 / 95 | 90 / 90 / 90 | |
| **160 (3 + 5 reps)** | **90-95 (3-rep: 90/95/95); 85-90 (5-rep: 90/85/85/90/90)** | **90 (3-rep); 90 (5-rep: 90/90/100/80/90)** | best: wrap-up fires inside the answer budget; see `ha_lfm3-QAD-Q4_0-rb160-*` and `-rb160-5r-*` |
| 192 (Q4_K_M, 2 reps) | 90 / 90 | 80 / 80 | budget at the tool cap: `implicit_climate` truncates |
| 256 (Q4_K_M, 3 reps) | 95 / 90 / 95 | 80 / 80 / 80 | budget above `max_tokens`: answers truncated mid-thought |

The exploratory lower rows (64/96/128/192/256) were measured on Q4_K_M and are archived as `ha_lfm3-Q4_K_M-rb*`; budgets 96/128/160 were re-measured on QAD-Q4_0 (`ha_lfm3-QAD-Q4_0-rb96-3r-*`, `-rb128-3r-*`, `-rb160-*`).

The shipped default is **160**, with the required wrap-up message `[budget reached — answer briefly in spoken form]` passed via `--reasoning-budget-message`. Note this is a property of the battery's `max_tokens`, not of Home Assistant: a real HA request that allows a longer answer can use a larger budget.

### Speculative-decoding sweep on the representative battery (2026-12-20, llama.cpp v0.9.0)

The `bench/ha_real_battery.json` battery was used to sweep the speculative-decoding settings with everything else fixed: CTX 16384, q8_0 KV, `--cache-reuse 256`, `--reasoning-budget 160` and the budget message. Each config was run through `bench/profile_battery.sh`; the exploratory stage used 2 reps and the finalists 3-5 reps (`bench/results/ha_L-*`, with `ha_L-manifest.json` recording each label's flags and acceptance). The absolute numbers are v0.9.0; v1.2.0 keeps the same acceptance and moves the shipped spec config to 64.1 tok/s and non-spec to 52.7 tok/s with the small-k backport (`bench/results/ha_N-*`, `ha_O-*`). Acceptance is summed from llama-server's `draft acceptance` log lines; those server logs were temporary and are not committed, so the per-label totals live in the manifest.

| config | reps | mean tok/s | battery total | acceptance | mean len | accuracy |
|---|---|---|---|---|---|---|
| spec off | 2 | 38.4 | 89.7 s | - | - | 85% |
| ngram-mod only n=7 | 2 | 41.8 | 83.7 s | 0.83 | 6.47 | 81% |
| DSpark only n=7 | 2 | 47.5 | 77.9 s | 0.14 | 2.07 | 88% |
| combo n=2 | 3 | 53.4 | 73.4 s | 0.46 | 1.98 | 90% |
| **combo n=3** | **5** | **56.7** | **67.7 s** | **0.37** | 2.22 | 85% |
| combo n=4 | 3 | 56.9 | 69.2 s | 0.29 | 2.29 | 90% |
| combo n=5 | 5 | 56.6 | 69.1 s | 0.25 | 2.35 | 85% |
| combo n=7 (old default) | 8 | 52.9 | 73.5 s | 0.16 | 2.29 | 86% |
| combo n=9 | 2 | 49.3 | 78.0 s | 0.14 | 2.33 | 85% |
| combo n=12 | 2 | 48.2 | 81.3 s | 0.14 | 2.28 | 88% |

The acceptance numbers explain the curve for the old DSpark drafter: mean accepted length is ~2.2 tokens at every block size, so `n=7` drafts ~4.8 tokens per step that are rejected, while `n=3` rejects almost nothing. Shortening the block wins ~7% mean decode and ~8% total battery time with accuracy unchanged within run-to-run noise. n=2 regresses (too few tokens per verify step); n=3-5 is a flat optimum. Decoupling the two block sizes shows the DSpark draft length is the lever, not the ngram block: draft 3 with ngram 7 or 10 measured 57.8 / 58.3 tok/s (acceptance 0.38 / 0.375), while draft 7 with ngram 4/10/14 or ngram lookup 12/24/48 stayed 50.2-55.2 tok/s. Those decoupled numbers sit inside the run-to-run spread (std 3.2-5.3 tok/s across 3-5 reps), so the shipped config keeps the single shared `SPEC_N_MAX` knob at 3 rather than adding a separate ngram knob for a difference within noise.

Peak memory stayed 5.7 GB (spec off) to 6.2-6.4 GB (combo, `MemTotal−MemFree−Cached`), `VmSwap` 0 in all runs except one 72 kB reading. The on-boot fit with all three services resident is verified fresh: `MemAvailable` bottomed at 1.58 GB during a representative battery run with `VmSwap` 0 and system swap ~1.5 MB.

### Why this is the only shipped model

One configuration is simpler to run and document: no profile selector to fetch, serve, and keep in lockstep, and LFM3-1.7B QAD-Q4_0 (with the Q5_K tied embedding) ties or beats larger alternatives on accuracy while fitting the 8 GB budget with headroom. At this Q5_K/DSpark snapshot the real-battery speed was 92.7 tok/s all-five mean on the shipped Q5_K-embedding paired blocks (88.7 upstream QAD-Q4_0 after the CPU penalties-index patch), 52.7 tok/s without speculation (v1.2.0 + small-k backport + Q4_0 few-row MMQ); cold first requests paid a one-time ngram-table fill and prompt prefill, which is acceptable for a box that is idle most of the time. Current cache-state numbers are in the table at the top of this file.

## RAM budget

Fresh boot, all three services resident, 2026-12-20. PSS is `/proc/<pid>/smaps_rollup`; nvmap is `/sys/kernel/debug/nvmap/iovmm/clients`. The GPU shares system RAM on Jetson, so "GPU memory" here is RAM.

| component | PSS | nvmap | note |
|---|---|---|---|
| LLM `llama-server` | 504 MB | 2131 MB | LFM3-1.7B QAD-Q4_0 with Q5_K tied embedding + DFlash2-Q4_0, 16k q8_0 KV, single slot (~75 MB smaller peak after the Q5_K head; DFlash2 brings ~+10-85 MB peak vs DSpark-Q8_0; P2-04 adds f16 KV + stored Q4_0 head: peak 5902-5938 MB under battery) |
| STT `whisper-server` + adapter | 314 MB | 318 MB | F16 tiny.en; adapter is 14 MB PSS and no nvmap |
| TTS Kokoro fp16 | 1018 MB | 1182 MB | ONNX Runtime CUDA, 1024 MB arena cap, 503-phoneme warmup |
| **service total** | **1836 MB** | **3631 MB** | dmabuf mappings overlap both (~190 MB PSS combined) |

`MemTotal` is 7.44 GiB. With the stack resident and idle, `MemAvailable` is ~1.9 GB and `MemTotal − MemFree − Cached` is 5.4 GB; during a 14-case representative battery run `MemAvailable` bottomed at ~1.6 GB while every service's `VmSwap` stayed 0 (system swap ~1.5 MB total). Every service pins `MemorySwapMax=0` and the system sets `vm.swappiness=10`, so "is anything swapped?" should be *no* by construction.

F16 does **not** fit: with STT+TTS resident it peaked at 7.41 / 7.4 GB with 190 MB of server swap, the watchdog killed it, and every battery request then failed with connection-refused. Q8_0 fits (5.97 GB peak, zero swap) but is slower than every smaller quant on Orin, so it was not selected.

The TTS sizes its CUDA arena at service start with a full-size 503-phoneme batch. That keeps the arena high-water flat at ~1.18 GB nvmap from boot, so a long answer cannot grow the arena mid-request and OOM the board. Lowering `KOKORO_GPU_MEM_MB` below 1024 MB fails the long-form self-test (768/640 MB hit BFC OOM on the 503-phoneme batch); text chunking plus a 320 MB cap works in a prototype but adds latency and complexity and is not shipped.

Only one LLM fits at a time alongside STT and TTS.

### Why native and not Docker

Docker was tried first and is a dead end on this hardware. The daemon plus per-container library duplication costs several hundred MB of the 8 GB before any model loads; the container boundary prevents the three services from sharing one toolchain and one copy of every CUDA library; and the combined footprint pushed the box into a zram swap spiral where the TTS was OOM-killed and the machine needed a power reset.

On a device where the OS and GPU share one small RAM pool, container isolation buys nothing: it is a single-tenant, single-purpose appliance, and isolation costs the one scarce resource. Native systemd units with `MemorySwapMax=0` are the difference between fitting and not.

## Power

Whole-board input power at `MAXN_SUPER`, clocks un-pinned, sampled at 0.5 s on 2026-12-20 after a fresh boot with all three services resident:

| state | VDD_IN | note |
|---|---|---|
| stack resident, no traffic (30 s, 60 samples) | 4.77 W median (4.77-7.29 W) | three models in RAM, GPU idle; resident weights cost almost nothing at idle |
| representative battery load (274 samples) | 16.37 W median, p95 16.97 W, min 9.41 W, max 17.22 W | decode + TTS synthesis bursts, well under the 25 W `MAXN_SUPER` envelope |

With the old `jetson_clocks` pinning (EMC held at max, CPU idle states disabled), stack-resident idle measured ~5.95 W. The ~1.15 W the lock burned while doing nothing is why it was removed; decode measured the same either way, and EMC boosts from 2.13 to 3.2 GHz under load on its own.

In practice an always-on voice assistant costs about 5 W idle with brief 17 W bursts during replies. At €0.30/kWh that is roughly €13/year for the compute; NVMe, a display, or other peripherals add a little. Speech-completion latency, not power, is the binding constraint on this box.

## Design decisions

The guiding rule: maximum performance inside a hard 8 GB envelope, while tolerating a slightly slower reply when quality would otherwise suffer. Every component below is the highest-quality option that still fits and keeps the conversation fluid.

### LLM

| decision | chosen | rejected | why |
|---|---|---|---|
| model | LFM3-1.7B (single option) | larger GGUFs and multi-model profile lineups | one configuration is simpler to run and maintain; Q8_0 is slower and F16 does not fit with STT+TTS resident |
| target quant | QAD-Q4_0 with derived Q5_K tied embedding (`token_embd.weight` Q6_K → Q5_K) | upstream QAD-Q4_0 with Q6_K embedding, Q4_0/Q4_1/Q4_K embeddings, Q4_K_M/Q5_K_M/Q6_K/Q8_0/F16 | QAD is LiquidAI's quality-preserving quantization-aware distill; its tied input embedding/output head was requantized alone to Q5_K, the smallest head change that clears the +2.5% speed bar with flat quality (KL 0.013, agent blind judge 6W/1L/81T); Q4_0/Q4_K embeddings regress brevity/accuracy, later quant levels cost bandwidth and F16 does not fit |
| draft model | LiquidAI DFlash2-Q4_0 + derived Q4_0 output head + ngram-mod, `SPEC_N_MAX=7`, `SPEC_NGRAM_MATCH=8` | no draft, ngram-mod alone, DSpark-Q8_0, DFlash2-Q8_0/Q4_K_M, longer/shorter draft blocks (3/4/6/8/9/11), ngram key 24, Q4_K/Q5_0 draft heads | DFlash2 gives ~3.3-3.5 accepted tokens per verify step (+19.7% paired over DSpark); the draft-only Q4_0 head avoids borrowing the target's Q5_K head on the draft pass (Q5_K 2.80 ms vs Q4_0 2.19 ms at N=8; with f16 KV the pair is +3.20% paired over 20x5 blocks, hot-cache probe 299.94 → 308.87); ngram-mod carries templated HA traffic (the default 24-token key almost never matches; 8 does); draft length 7 is the measured optimum on the representative battery with DFlash2 |
| KV cache | f16 at 16k context | q8_0, 32k | P2-04: the verify attention converted a q8_0 cache to F16 every call (~0.9-1.3 ms/step); f16 KV is +1.85% paired on the battery (step -3.97%, hot-cache probe 299.94 → 305.25) for ~+125 MB peak, and still fits with the full stack (MinAvailable 1.34 GB under 90 s stress, VmSwap 0). 16k keeps the long HA prompt with 4× headroom; 32k doubles KV RAM |
| reasoning budget | 160 tokens | 0 / 256 | LFM3 always thinks; 160 lands the wrap-up inside the battery's answer caps (a budget at/above `max_tokens` truncates mid-thought and looks like a quality failure) |
| runtime | llama.cpp, single slot | vLLM, batching | vLLM's pool and scheduler overhead measured 2.8-3.3 GB; single-caller makes batching pure loss |

The net effect is a slightly slower per-token rate than a model chosen to be fast at all costs, accepted only where it buys answer quality. Speculative decoding is the opposite trade: free speed that does not touch quality, so it is on by default.

### P2-04: f16 KV cache + draft-only Q4_0 output head (shipped 2026-12-26)

`bench/results/ha_AB-report.md` and `ha_AB-manifest.json` hold the full tables. P2-03 profiled the 8-column verify graph and showed the MMA flash-attention kernel was converting a q8_0 KV cache to F16 on every call (~0.9-1.3 ms/step in `verify_bench`); P2-04 re-tested `KV_TYPE=f16` on the final 6-patch binary and built the draft-only Q4_0 head that P2-03 only microbenchmarked. **KV_TYPE=f16** alone, over 6 interleaved 5-rep representative-battery block pairs with the official drafter: 127.11 ± 5.80 → 129.34 ± 3.87 tok/s (+1.85% paired; weighted 115.79 → 118.53, +2.45%; total 26.94 → 26.26 s, -2.42%; per-verify-step 28.84 → 27.70 ms, -3.97% paired, t=-8.38, lower in all 6 pairs), hot-cache probe 299.94 ± 0.47 → 305.25 ± 1.17 (+1.77%), spec-off flat (70.84 vs 71.00), peak 5695 → 5788 MB, accuracy 347/390 vs 343/390, acceptance 0.2943 → 0.2877, VmSwap 0. That is below the ≥ +2.5% gate alone, so it stacks with the draft head.

**Draft-only Q4_0 output head.** The official `LFM3-1.7B-DFlash2-Q4_0.gguf` has no `output.weight`; llama.cpp's `llama_model_dflash::get_lm_head()` shares the target's tied Q5_K head for the draft pass, which is its largest matmul (Q5_K 2.80 ms vs Q4_0 2.19 ms at N=8). `deps/derive-draft-head.py` (pure stdlib, no numpy/gguf-py; byte-identical to a gguf-py writer rebuild) appends an `output.weight` Q4_0 (128000×2048, 147,456,000 B) spliced from a Q4_0 requantization of the pinned upstream `LFM3-1.7B-QAD-Q4_0.gguf` `token_embd.weight`; metadata and all 81 official tensors are copied verbatim, the derived file is deterministic (`LFM3-1.7B-DFlash2-Q4_0-headQ4_0.gguf`, 379,404,096 B, sha256 `173872429b78143b449bfdd8f926ba6e17783be4b71d72ce0a1159ca76029bc2`) and bootstrap derives/hash-verifies it from the two pinned files. On q8_0 KV the head moved the hot-cache probe 299.94 → 305.36 (+1.8%); on f16 KV 305.25 → 308.87 (+1.19%); greedy temp-0 rep-1 weighted 111.58 → 112.98 with unchanged acceptance and draft call 7.29 → 6.60 ms/call. Rejected: Q4_K head (308.23, no faster and bigger), Q5_0 head (295.31, -4.4%, slower kernel), and a Q4_0 head requantized from the shipped `embQ5_K.gguf` copy (302.10; different Q4_0 error, not reproducible from the pinned upstream file).

**Combined result (what ships):** 20 interleaved 5-rep representative-battery block pairs, baseline (q8_0 KV + official drafter) 129.51 ± 4.82 → candidate (f16 KV + derived Q4_0-head drafter) 133.50 ± 4.87 tok/s (+3.08% pooled, +3.20% paired, t=2.84); weighted 117.67 → 122.34 (+4.06% paired, t=4.09); total 26.41 → 25.40 s (-3.82%); per-verify-step 28.72 → 26.95 ms (-6.18% paired ± 1.17%, t=-23.6, lower in all 20 block pairs); TTFT 0.234 → 0.231 s; accuracy 1146/1300 (88.2%) vs 1139/1300 (87.6%); acceptance 0.3005 → 0.2899 with mean len 3.392 → 3.309; peak 5674-5757 → 5902-5938 MB; VmSwap 0; MinAvailable 1.73 → 1.55 GB. Hot-cache deterministic spec probe 299.94 → 308.87 tok/s (+2.98%), spec-off flat; fixed-seed (seed 42) 2x5 blocks q8 219.82/173.0 → f16 stock 224.26/181.2 → f16+head 226.06/182.6. Quality: agent blind judge 44 randomized pairs (real 14 + syn 30, 11 identical): candidate 1 win / 0 losses / 43 ties (the win is `forecast_followup_call`, which the candidate passes); rule pass real 12/14 → 13/14, synthetic 27/30 → 27/30; deterministic temp-0 replay candidate 12/13 vs base 11/13 (reproducible twice; f16+head matches f16-stock 13/14 and differs from q8_0 9/14 because f16 KV changes attention math — higher precision, not lower). Full-stack 90 s stress (`ha_AB-stress/`): STT 194 req, LLM 53 req (p50 3.06 s, p95 6.53 s), TTS 28 req, 0 errors, VmSwap 0 in all samples, MinAvailable 1,342,180 kB (~1.34 GB), MainPIDs unchanged, 0 kernel/unit OOM or restarts. Shipped: `serve.sh` `KV_TYPE` default `f16` and `DRAFT_PATH` → `LFM3-1.7B-DFlash2-Q4_0-headQ4_0.gguf`; `bootstrap.sh` template `KV_TYPE=f16`, legacy `KV_TYPE=q8_0` → `f16` heal, `derive_draft_head()`; `deps/derive-draft-head.py`; deployed on jetson-voice.lan with self-test PASSED and all services active + HEALTHY (binary md5 unchanged `fd1164669114847bbd7092c1cdc11ff0`). The P2-03 fused-q8_0 FA patch is irrelevant under f16 KV and stays archived on the P2-03 branch.

### DFlash2 drafter (experiment 07, shipped 2026-12-25)

`LiquidAI/LFM3-1.7B-DFlash2-GGUF` (`LFM3-1.7B-DFlash2-Q4_0.gguf`, 231,948,000 B, sha256 `21f902addbb3c402f022a63fc2b06f94393eccc091de3c9da7f61451ddd63707`) is LiquidAI's official LFM3 drafter in llama.cpp's DFlash2 layout (`--spec-type draft-dflash2`): a 16-token block drafter conditioned on the target's hidden states at layers 3, 7, 11, 19 and 23 (5 of the 24 LFM3 layers). llama.cpp verifies a single chain through the selector's top-16 candidates, so it accepts ~3.3-3.5 tokens per verify step here (mean len 3.35 at `n_max` 7; acceptance 0.30) versus DSpark's ~2.4 (acceptance 0.44), and that extra tokens-per-verify-step is what pays: paired 5-rep representative-battery blocks moved **93.35 ± 9.55 → 111.73 ± 12.81 tok/s (+19.7%)**, total 33.91 → 30.11 s, TTFT 0.240 → 0.234 s, pooled accuracy 88.1% → 89.6% (within wobble), peak 5781-5788 → 5794-5875 MB, `VmSwap` 0, and the hot-cache deterministic probe 180.10 ± 0.41 → 258.42 ± 1.37 tok/s (+43.5%); spec-off probe unchanged (68.67 vs 68.83 tok/s). A second 2x5-rep pair (Q4_0) measured 119.89 ± 17.01 vs Q8_0 116.67 ± 17.36 tok/s (within noise, Q4_0 4% lighter and the official tested build, so Q4_0 ships).

`SPEC_N_MAX=7` is the measured optimum with DFlash2: `n_max` 6/7 measured ~109-120 tok/s (screening blocks, pooled 6: 109.7, 7: 107.3-111.0), 8 dropped to ~93, 9/11 to ~94 (acceptance falls to 0.20-0.25 as rejected tokens pile up); the ngram block size 7 paired with n_match 8 measured best (ngram `n_max` 4-6 ~102-103 tok/s). `n_max` also sets LFM3's recurrent rollback snapshot window (`n_rs_seq = n_max`), so 7-token drafts run without checkpoint replay. DFlash2-Q4_K_M (206 MB) is ~5% slower than Q4_0, and DFlash2-Q8_0 (369 MB) measured within noise of Q4_0 over a 2x5-rep paired run (116.67 ± 17.36 vs 119.89 ± 17.01 tok/s, +137 MB). `--spec-draft-p-min` 0.05-0.1, probabilistic drafting, draft KV q4_0, and `--spec-draft-n-ubatch` 8 were flat or worse; ngram-mod alone is ~75 tok/s, DFlash2 alone ~92 tok/s, and the community `dspark-lite32K` Lite draft (+3%) and Paretrix-Balanced DSpark (flat/failed to load) are not wins. The older DSpark dialogue (n_max 3, ngram 3, mean len ~2.2, ~57 tok/s on v0.9.0) is now historical; its sweep numbers in `ha_L-*`/`ha_Q-*` were taken with that drafter and are superseded for the shipped config.

### STT

| decision | chosen | rejected | why |
|---|---|---|---|
| engine | whisper.cpp (whisper-server) | CTranslate2/faster-whisper tiny int8 | whisper.cpp measured ~2-3× faster warm (~0.11-0.22 s vs ~0.35 s) and 130-190 MB less memory on the same audio |
| model / precision | Whisper tiny.en F16 | q5_1, larger models (small, medium) | F16 is the fetched and validated build; q5_1 saves ~45 MB but was ~2× slower to warm; larger models add RAM and latency for little gain on clean near-field audio |
| language | fixed `en` | auto-detect | tiny.en is English-only; skipping language detection saves a model pass and removes misdetection flaps |
| beam size | 5 | greedy (1) | beam 5 measurably improves name and command recognition for pennies in latency |
| streaming | buffer audio to `audio-stop`, then transcribe | partial-transcript streaming | HA sends the complete utterance at once; partials buy nothing for Assist and complicate the adapter |

### TTS

| decision | chosen | rejected | why |
|---|---|---|---|
| engine | Kokoro-82M | Piper, espeak | Kokoro's prosody and naturalness are a clear tier above Piper at comparable cost |
| precision | fp16 | int8, fp32 | int8 is *slower* on this GPU because quantized ops fall back to CPU, and it dulls prosody; fp32 wastes RAM for no audible gain |
| runtime | ONNX Runtime CUDA | PyTorch, CPU | the PyTorch path measured +1.5-1.9 GB and OOM'd the board; CPU synthesis is slower than real time (rtf 1.4-1.6) |
| delivery | Wyoming streaming | buffer everything | speech starts at the first sentence boundary while the LLM is still generating; buffering adds the full synthesis wait to every reply |
| arena cap | 1024 MB | unbounded, lower caps | caps the GPU/RAM arena so the LLM's pool cannot be squeezed out; lower fails the worst-case 503-phoneme batch |

### System

| decision | chosen | rejected | why |
|---|---|---|---|
| packaging | systemd + pinned native builds | Docker images | the daemon and library duplication cost hundreds of MB and pushed the box into a swap spiral |
| swap policy | `MemorySwapMax=0` | default swapping | with 8 GB, any swapped service page is latency jitter; nothing may swap, and the budget guarantees nothing has to |
| power mode | `MAXN_SUPER` (nvpmodel, clocks un-pinned) | `jetson_clocks` pinning, lower modes | `MAXN_SUPER` raises the ceilings so decode boosts under load; pinning clocks high cost ~1.15 W constant idle power for no measured decode gain |

## Rejected experiments

These were measured on the box and lost. Do not re-run them without a new reason.

- **Larger target quants.** Q8_0 is slower than QAD-Q4_0 on the battery (28.7 vs 39.6 tok/s) and F16 does not fit with the voice stack resident (7.41 GB peak, 190 MB swap, watchdog kill). Higher-fidelity targets also measure flat on acceptance.
- **F16 drafter for higher acceptance.** Acceptance is drafter-quant invariant; on the iGPU, dequant cost outweighs any gain. Q8_0 is the ship.
- **DSpark alone or ngram-mod alone (historical DSpark drafter).** On the representative battery ngram-mod alone is 41.8 tok/s and DSpark alone is 47.5 vs 56.7 for the combo; both stay below the shipped config. With DFlash2, ngram-mod alone ~75 tok/s and DFlash2 alone ~92 tok/s vs ~108-112 for the combo (ha_W-*).
- **Longer draft blocks (old DSpark drafter; superseded by DFlash2 `SPEC_N_MAX=7`).** `SPEC_N_MAX` 7/9/12 and n=2 all measure below 3 on the representative battery (52.9/49.3/48.2/53.4 vs 56.7 tok/s). Decoupled ngram block sizes 7/10 and lookup lengths 12/24/48 are within noise; one shared knob is kept. (The lookup key was later re-tuned on the faster verify path at `n_max=3`: the default 24 silences ngram-mod there, and `SPEC_NGRAM_MATCH=8` is now shipped — see the 2026-12-23 sweep above.)
- **Other DSpark-era spec-knob sweeps on the 2026-12-23 verify path (rejected; historical drafter).** Archived in `ha_Q-manifest.json`: `--spec-ngram-mod-n-min 0/2` at `n_match=8` (71.1/73.1 vs 73.6 tok/s pooled), `--spec-ngram-mod-n-max` 4-7 (61-69 tok/s: drafts longer than the DSpark `n_max=3` exceed the LFM3 recurrent rollback window and hit the checkpoint/replay path), extra ngram drafters (`ngram-simple` 3/3 or 6/3, `ngram-map-k` 6/3, `ngram-map-k4v` 6/3) at 61-74 tok/s with no gain over `n_match=8` alone, ngram-mod alone at `n_match=5` (58.8 tok/s), DSpark `n_max` 4 (68-69 tok/s), DSpark `n_max=2` with `n_match=5` (62.2 tok/s), and `--spec-draft-p-min` 0.2/0.5 (65.1/58.5 tok/s; it drops accepted tokens). Fixed-seed pairing and fast-probe screenings only (no battery archive): `ngram-cache` alone or combined (49-53 tok/s; drafts up to 8 tokens hit the same rollback limit), `ngram-map-k` 3/3 or 4/3 (no gain over `n_match=4` alone), `--spec-draft-p-min` 0.05-0.1, DSpark `n_max` 5/7 (59-61 tok/s), `--spec-draft-sampling probabilistic` (same as greedy at default temp), `--spec-draft-threads` 1-4 (identical draft ms), and `--spec-draft-prio`/`--spec-draft-poll`/`--spec-draft-n-ubatch` (flat).
- **int8 Kokoro.** Slower than fp16 on this GPU and duller. `q8f16` was also rejected: it saves ~70 MB, but kokoro-onnx 0.5.0 sends `speed` as int32 while that export expects float, and activations are unchanged.
- **vLLM.** Pool and scheduler overhead measured 2.8-3.3 GB; single-caller batching is pure loss.
- **Docker.** See [Why native and not Docker](#why-native-and-not-docker).
- **Pinned clocks.** ~1.15 W constant idle burn for no measured decode gain.
- **Sampler top-k fast path + verify-clone gate (shipped, 2026-12-25, phase-2 P2-02).** `deps/patches/sampler-topk-fastpath.patch` extends upstream PR #32458's top-k-from-logits idea to the shipped default chain (`penalties` → `top-k`) and adds the server verify-clone gate; see the post-arena profile paragraph above for the paired blocks, probe, determinism and judge numbers. `bench/results/ha_Z-report.md` also records the rejected L1 DFlash2 full-block backport (upstream #35503) and the flat/worse post-arena env ablations.
- **DFlash2 draft-graph arena backport (shipped, 2026-12-25, experiment 08).** `deps/patches/dflash2-arena-reuse.patch` backports upstream PR #35740 so the alternating inject and draft graphs get separate graph-result arenas and a lazily created child scheduler sharing the parent's compute buffers; previously both landed in `gf_res_prev[0]`, the draft graph rebuilt every pass, and CUDA graphs were never reused for draft/inject. Paired 6x5-rep representative battery blocks: 113.29 ± 13.09 → 120.54 ± 13.23 tok/s (+6.4% pooled; +3.96% / +8.94% per pair), total 29.45 → 27.85 s, hot-cache deterministic spec probe 258.05 → 262.41 tok/s (+1.7% sequential paired), spec-off probe unchanged 68.82 tok/s, deterministic replay 14/14 identical, agent blind judge 3W/7L/78T, peak 5641-5650 MB, VmSwap 0, 90 s full-stack stress 0 errors on the final deployed binary (MemAvailable min ~1.55 GB; an overlapping port-8081 probe server after the first stress window OOM-killed TTS once - operator error, not the patch). Rejected in the same sweep: upstream #35371 DFlash2 view/repeat removal (neutral on top of the arena patch, -1.25% paired), Q4_0 tall path in mmq-few (-2.7% probe), routing Q5_K lm_head to standard MMQ (slower), removing Q5_K few-row high-bit decode (~4% microbench only, memory-bound), and stdlib top_k/set_logits rewrites (microbench shows the existing path is near the stdlib floor). See `bench/results/ha_X-report.md`.
- **Micro-knobs that did not help:** `GGML_CUDA_MMQ_PREC=q4`, `GGML_CUDA_PDL=1`, `--poll 1` (busy-wait contends with GPU sync), `--ctx-checkpoints 0`, `--spec-draft-p-split 0.0`, and `--no-spec-draft-backend-sampling`.
- **Output-head (tied `token_embd`) quantization sweep (2026-12-24; Q5_K shipped, Q4_0/Q4_1/Q4_K rejected).** Archived in `bench/results/ha_V-manifest.json`, `ha_V-report.md` and the blind-judge captures `ha_V-judge-*`. LFM3-1.7B QAD-Q4_0 ties embeddings: `token_embd.weight` is Q6_K (215,040,000 B, 20.6% of tensor bytes) and `output.weight` is absent; all 153 other weight tensors are Q4_0. Requantizing only that tensor with `llama-quantize --allow-requantize --token-embedding-type <TYPE> ... Q4_0` (only the one tensor changes; 2- and 6-thread outputs byte-identical) moves the representative battery less than the head's byte share because the tied matrix is read once per token as logits: interleaved 5-rep blocks gave Q5_K 88.79 ± 7.93 (2 baseline blocks) → 92.69 ± 9.85 tok/s (3 candidate blocks, +4.39% unpaired; +4.2% vs all 40 baseline reps 88.94 ± 7.70) and the post-deploy paired 2x5 blocks 86.41 ± 8.37 → 91.06 ± 7.87 (+5.38%), Q4_K 89.86 ± 8.28 → 94.35 ± 9.01 (+4.99%), Q4_0 88.13 ± 7.37 → 94.71 ± 9.83 (+7.47%), with 71-165 MB lower peak RAM and VmSwap 0. But the tied matrix is both input embedding and output head, so every candidate shifts the logits: Moby Dick KL/perplexity vs upstream QAD-Q4_0 — Q4_0 PPL +3.4% / KL 0.0543 / same-top-p 86.4%, Q4_1 +3.0% / 0.0479, Q4_K +0.18% (64 ch) / +0.65% (256 ch) / KL 0.0388 / 88.7%, Q5_K +0.31% / +0.40% / KL 0.0126 / 93.3%, Q5_0 0.0184, Q5_1 0.0168. Q4_0/Q4_1 are a quality regression (synthetic `leap_year` brevity fails 8/8, synthetic pooled 85.8% vs base 86.7%, 24/28 vs 27/28 fresh deterministic); Q4_K is borderline on speed with a real distribution shift (synthetic 85.0%, deterministic 10/13 vs 12/13, blind judge 1W/6L/81T). Q5_K is the quality-safest candidate: fresh 2x paired capture 27/28 real (base 24/28) and 55/60 synthetic (base 52/60), and the agent blind judge scored 6 wins / 1 loss / 81 ties with `leap_year` and `ocean` brevity fixed. Under the reduced ≥+2.5% gate Q5_K ships: `deps/build-llamacpp.sh` also builds `llama-quantize`, `bootstrap.sh` derives and SHA-256-verifies `LFM3-1.7B-QAD-Q4_0-embQ5_K.gguf` from the pinned upstream QAD file, and `serve.sh` serves it under the unchanged `LFM3-1.7B-QAD-Q4_0` alias. See the report for the full price/quality table and stress results.
- **More than one slot, or more than one LLM.** LFM2/LFM3 short-conv state corrupts under co-batching (llama.cpp #29002), and two resident LLMs do not fit alongside the voice stack.

## Kernel tuning experiments (2026-12-22) and open follow-ups

- **Small-k gate/up split backport (shipped).** Upstream `#33019` was merged after v1.2.0; backporting it (`deps/patches/mmvq-smallk-split-gateup.patch`) with its `<` → `<=` small-k threshold is worth ~11-12% hot-cache decode (51.3 → 57.4 tok/s), representative battery 60.7 → 64.1 tok/s spec / 47.4 → 52.7 tok/s non-spec, selftest best decode 76.8 → 106.0 tok/s.
- **L2 prefetch on Orin (rejected).** Enabling the DGX-Spark-only `prefetch.global.L2` guard for `GGML_CUDA_CC_ORIN` was neutral to slightly slower (57.4 → 57.3 tok/s hot-cache; cold-start numbers worse), so it is not shipped. Revisit only if a future kernel change alters the load pressure.
- **`rows_per_block` / `nwarps` doubling (rejected).** With the split-gateup backport, `rows_per_block = 8` (56.5 tok/s), 8-warp `halve_iters` for ORIN (56.2 tok/s), and combinations with split-gateup (57.3 / 57.2 tok/s) were all within run-to-run noise of the 4-row / 4-warp ORIN table (57.4 tok/s). Keep the upstream table.
- **Quantization floor.** Do not drop target weights below Q4_0; lower quant quality has been observed to hurt tool/scenario accuracy. Any smaller-weight experiment must stay Q4-class or better and be gated on the battery.
- **Q4_0 few-row MMQ for verify batches (shipped).** v1.2.0 covers Q8_0/Q3_K/Q4_K/Q5_K/Q6_K/IQ3_S/IQ4_NL/IQ4_XS but not Q4_0; adding the Q4_0 decoder to `mmq-few.cu` (`deps/patches/mmq-few-q4_0.patch`, min 2 columns) moved the representative battery spec mean 64.1 → 71.4 tok/s (+11%), with acceptance 0.414 vs 0.393 and mean len 2.38 vs 2.28; non-spec is unchanged (52.7 tok/s). Deterministic draft-only probe 58.1 → 62.6 tok/s (+8%), selftest best decode 93.2 → 77.6 tok/s (noise/run-order dependent). It is the shipped configuration.
- **CPU penalties sampler index fast path (shipped).** `deps/patches/sampler-penalties-index.patch` backports upstream PR #33509 (history-token index check): the LFM3 GGUF's embedded `general.sampling.penalty_repeat=1.1` made the CPU `penalties` sampler scan all 128k vocabulary candidates with an `unordered_map` lookup on every sample (~4.94 ms/step, 13.3% of the verify step, 2.39 ms/call); updating only the <=64 history tokens when the candidate list is still ID-ordered cuts it to 0.01 ms/step (0.005 ms/call). Paired representative battery 73.8 ± 5.4 → 88.7 ± 8.2 tok/s over 3x5-rep blocks (+20.1%; block deltas +11.4, +17.1, +16.1), total 41.8 → 35.5 s, hot-cache deterministic probe 122.9 → 175.5 tok/s (+43%), spec-off probe 57.3 → 66.5 tok/s (+16%), deterministic and fixed-seed stochastic 14-case replays byte-identical, peak 5657-5754 MB, VmSwap 0, self-test PASS. The step breakdown is in `bench/results/ha_T-report.md` (temporary env-gated timers, not committed): target verify launch+sync 21.1 → 21.4 ms/step (57-66%), DSpark draft 6.9 → 6.4 + inject 2.2 → 2.4 ms/step, CPU post-decode 6.7 → 1.8 ms/step (sampling 6.28 → 1.41).
- **Tied embedding Q5_K upgrade (shipped, 2026-12-24).** The tied `token_embd.weight` (Q6_K, 215 MB) is requantized alone to Q5_K by `llama-quantize --allow-requantize --token-embedding-type Q5_K` at bootstrap; every other tensor stays byte-identical and the output is deterministic (sha256 `8054bd0d…f0c9`, verified like a fetched model). Representative battery 92.69 ± 9.85 vs 88.79 ± 7.93 tok/s (+4.39% unpaired across 3 candidate vs 2 baseline 5-rep blocks; +4.2% vs all 40 baseline reps; post-deploy paired 2x5 blocks +5.38%), total 34.75 vs 35.35 s, peak 5551-5557 vs 5628-5634 MB paired (55-83 MB lower on the 2-block comparison; peak differences 71-165 MB for the other candidates), VmSwap 0, acceptance and mean len flat, TTFT flat. Quality evidence: Moby Dick PPL +0.31% (64 ch) / +0.40% (256 ch), KL 0.0126, same-top-p 93.3%; fresh paired 2x capture real 27/28 vs base 24/28 and synthetic 55/60 vs 52/60; agent blind judge 6 wins / 1 loss / 81 ties (leap_year and ocean brevity fixed; one meaningful_loss: a `meaning_of_life_call` turned into a wikipedia call instead of a direct answer). Q4_0/Q4_1 are rejected on quality and Q4_K is rejected for borderline speed with a larger distribution shift (KL 0.0388, 1W/6L/81T); see the output-head sweep entry above. Shipping required a new `llama-quantize` build target and bootstrap derivation step; details in `ha_V-manifest.json` / `ha_V-report.md`.
- **DFlash2 drafter (shipped, 2026-12-25).** Experiment 07 replaced the community DSpark-Q8_0 drafter with LiquidAI's official `LFM3-1.7B-DFlash2-Q4_0.gguf` (232 MB, sha256 `21f902addbb3c402f022a63fc2b06f94393eccc091de3c9da7f61451ddd63707`) and `draft-dflash2,ngram-mod`, `SPEC_N_MAX=7`, `SPEC_NGRAM_MATCH=8`: paired 4x5-rep blocks 93.35 ± 9.55 → 111.73 ± 12.81 tok/s (+19.7%, accuracy 88.1% → 89.6% within wobble, peak 5794-5875 MB, VmSwap 0), hot-cache probe 180.1 → 258.4 tok/s (+43.5%; spec-off unchanged 68.7), acceptance 0.44 → 0.30 with mean accepted len 2.42 → 3.35, total 33.91 → 30.11 s. Rejected with it: DFlash2-Q4_K_M (−5%), DFlash2-Q8_0 (noise, +137 MB), DSpark-lite32K (+3%), Paretrix-Balanced DSpark (no gain), n_max 6/8/9/11 (8 ~93, 9/11 ~94, 6 within noise of 7), ngram n_max 4-6 (~102-103 vs ~108-110), `--spec-ngram-mod-n-min` 0/4/5/6 (flat), `--spec-draft-p-min` 0.05-0.1, probabilistic drafting, draft KV q8_0/q4_0, `--spec-draft-n-ubatch` 8, ngram-mod alone (~75), DFlash2 alone (~92). Agent blind judge: 2W/3L/83T (identical rule-rate synthetic 53/60 vs 53/60; real 27/28 vs 26/28), no systematic quality shift (`ha_W-report.md`, `ha_W-judge-results.json`).
- **Still open:** fewer weight bytes elsewhere in the target (within the Q4_0 floor); meaningful step-time cuts below the verify GEMMs and the DFlash2 draft pass; a tree verifier (llama.cpp verifies one chain while Liquid's runtime verifies a 15-node tree for ~5-6 accepted tokens/step); DFlash2 at a lower-bit official build (Q4_0 is the smallest official file). P2-04's draft-only Q4_0 output head and `KV_TYPE=f16` closed the draft-head and q8_0-attention items above; the fused-q8_0 FA patch (P2-03 `ha_AA`) is superseded by f16 KV.

## Reproducing the numbers

Run a frozen battery against the live service:

```bash
python3 bench/ha_benchmark.py --base-url http://127.0.0.1:8080 \
    --model <alias from /v1/models> --label my-run \
    --battery bench/ha_real_battery.json
```

Omit `--battery` for the 30-scenario synthetic battery. Archive the result as `bench/results/ha_<LETTER>-<label>.json` and never edit an old result. For a like-for-like comparison, keep context, reasoning budget, draft settings, battery, hardware, and power state identical. The battery is only comparable because it is frozen.

`bench/profile_battery.sh` runs all `REPS` repeats in one server process, so repeat 1 is cold cache and repeats 2-5 are warm cache. Compute them separately from the archived per-repeat JSONs (`ha_<label>-r1.json` = cold; the mean of `ha_<label>-r2.json`..`-r5.json` = warm) and do not quote the five-repeat average as a first-pass number. The hot-cache number is a separate fresh-server probe (`fast_bench.py`, fixed prompt, two warmups + five timed 200-token reps at temperature 0), not a battery repeat.

The measurements and methodology behind the tuning are in `bench/results/ha_L-*` and its manifest, the llama.cpp v1.2.0 validation in `bench/results/ha_N-*` and `ha_N-manifest.json`, the split-gateup backport runs in `bench/results/ha_O-*` and `ha_O-manifest.json`, the Q4_0 few-row MMQ runs in `bench/results/ha_P-*` and `ha_P-manifest.json`, the speculative-knob sweep in `bench/results/ha_Q-*` and `ha_Q-manifest.json`, the spec-step profile and CPU penalties-index patch validation in `bench/results/ha_T-*`, `ha_T-manifest.json` and `ha_T-report.md`, the output-head (tied `token_embd`) quantization sweep in `bench/results/ha_V-*`, `ha_V-manifest.json` and `ha_V-report.md`, the DFlash2 drafter sweep and quality judge in `bench/results/ha_W-*`, `ha_W-manifest.json` and `ha_W-report.md`, the earlier synthetic battery archives in `bench/results/ha_lfm3-*`, the docs-refresh validation runs in `bench/results/ha_M-*`, and the post-arena profile / full-block / sampler-fast-path runs in `bench/results/ha_Z-*`, `ha_Z-manifest.json` and `ha_Z-report.md`. The ad-hoc probes `bench/bench_openai.py` and `bench/quality_check.py` remain for quick checks.

More of the measured history, platform quirks, and the reasoning behind the defaults is in [AGENTS.md](../AGENTS.md).

# Acceptance / drafter-quality sweep and DFlash2-Q4_0 shipping (2026-12-25, experiment 07)

Goal: raise speculative acceptance / mean accepted length (quality-preserving) on the shipped v1.2.0 + 4-patch binary and the Q5_K tied-embedding target (LFM3-1.7B-QAD-Q4_0-embQ5_K.gguf), where the verify step was ~32 ms after the CPU penalties-index patch and the old DSpark-era acceptance curve was stale. Shipped baseline at start of experiment: community `LFM3-1.7B-DSpark-Q8_0.gguf` drafter (344,551,712 B, sha256 `ef29c215…218e`), `--spec-type draft-dspark,ngram-mod --spec-draft-n-max 3 --spec-draft-n-min 0 --spec-ngram-mod-n-max 3 --spec-ngram-mod-n-match 8`, acceptance ~0.43, mean len ~2.4, ~91-93 tok/s representative battery.

**Outcome (2026-12-25): LiquidAI's official LFM3-1.7B-DFlash2-Q4_0 drafter ships.** It clears the updated ≥+2.5% gate by a wide margin: paired 4x5-rep representative-battery blocks moved **93.35 ± 9.55 → 111.73 ± 12.81 tok/s (+19.7%)**, total 33.91 → 30.11 s, mean accepted length 2.42 → 3.35 per verify step (acceptance 0.44 → 0.30 because 7-token drafts are longer, but each verify step lands ~1 more token), warm deterministic probe **180.1 → 258.4 tok/s (+43.5%)**, accuracy within wobble (88.1% → 89.6%), agent blind judge **2W/3L/83T** (no systematic quality shift), peak 5794-5875 MB, VmSwap 0, all three services pass the 90 s full-stack stress test with 0 errors and MemAvailable ≥ 1.60 GB. Shipping changes: `serve.sh` default `DRAFT_PATH=LFM3-1.7B-DFlash2-Q4_0.gguf`, `SPEC_TYPE=draft-dflash2,ngram-mod`, `SPEC_N_MAX=7`; `bootstrap.sh` fetches the official file from `LiquidAI/LFM3-1.7B-DFlash2-GGUF` with its pinned SHA-256 (`21f902addbb3c402f022a63fc2b06f94393eccc091de3c9da7f61451ddd63707`); docs/AGENTS/scripts/systemd description updated.

## TL;DR

- **Drafter is the acceptance lever now, not the spec knobs.** Re-sweeping the DSpark-era knobs on the new Q5_K base reproduced the old plateau (DSpark n_match 7/10, DSpark n_max 4, DSpark-Q4_0, p-min, ngram n_min, extra drafters all within noise or worse). The official LiquidAI `LFM3-1.7B-DFlash2-GGUF` drafter (a 16-token block drafter, `--spec-type draft-dflash2`) drafts blocks that are much more often accepted: mean length **3.35** at `n_max` 7 vs 2.42 for DSpark, i.e. **+0.93 tokens per verify step (+38%)**, which beats DSpark's +43% probe result.
- **`SPEC_N_MAX=7` is the DFlash2 optimum and is also the LFM3 rollback window.** `n_max` 6 and 7 screen ~109-120 tok/s, 8 drops to ~93, 9/11 to ~94 (acceptance 0.20-0.25). `n_max` 7 also sets `n_rs_seq=7` (the recurrent snapshot window), so 7-token drafts run without checkpoint replay (0 `restore checkpoint` lines in every DFlash2 log). `SPEC_NGRAM_MATCH=8` remains optimum (7-8 flat; 6, 9, 10, 12, 16 lower); ngram `n_max` 7 beats 4-6 (~102-103); ngram `n_min` 0/4/5/6 flat.
- **Quant comparison:** DFlash2-Q4_0 (official, 232 MB) vs DFlash2-Q8_0 (369 MB) in 2x5-rep paired blocks: 119.89 ± 17.01 vs 116.67 ± 17.36 tok/s (within noise, Q8_0 +137 MB), and Q4_K_M (206 MB) is ~-5% slower. Q4_0 is the official tested build, lightest and fastest, so it ships.
- **Quality:** speculative decoding still verifies every token against the unchanged Q5_K target, so the target distribution is preserved. Fresh paired captures (2x real=14 cases, 2x synthetic=30 scenarios, plus a 14-case deterministic replay): base 26/28 real and 53/60 synthetic vs DFlash2 27/28 real and 53/60 synthetic. Agent blind judge (88 randomized A/B pairs, rubric: correctness, tool call/args, brevity/format, coherence, refusal): **2W / 3L / 83T**; all 64 differing pairs were inspected and the losses are single-sample sampling wobble (empty-response artifacts on ambiguous/negative prompts that occur with base too). No systematic regression.
- **RAM / stress:** deployed DFlash2-Q4_0 peak under battery 5794-5875 MB (baseline 5781-5788 MB; the bigger draft block needs a wider draft KV), VmSwap 0. 90 s concurrent STT+LLM+TTS stress: 271 requests, 0 errors, MemAvailable min 1,599,688 kB (~1.60 GB), VmSwap 0 for all services, MainPIDs unchanged, zero OOM/restart journal events.
- **Provenance:** config + one pinned official download. No llama.cpp patch changed; binary stays md5 `52dc9c9ed40969619748623def30ba9a`. Fine for `bootstrap.sh` (idempotent fetch+hash), `scripts/fetch-models.sh`, and docs.

## Shipped configuration after this experiment

- Target: `LFM3-1.7B-QAD-Q4_0-embQ5_K.gguf` (unchanged; sha256 `8054bd0df3454a45de09b8f019000ece42bf9dc3eb799eac3dc7ab4e33e7f0c9`).
- Drafter: `LFM3-1.7B-DFlash2-Q4_0.gguf` from `LiquidAI/LFM3-1.7B-DFlash2-GGUF` (231,948,000 B, sha256 `21f902addbb3c402f022a63fc2b06f94393eccc091de3c9da7f61451ddd63707`; metadata: `general.architecture = dflash`, `dflash.block_count = 5`, `dflash.block_size = 16`, `dflash.target_layers = [3, 7, 11, 19, 23]`, `dflash.sample_from_anchor = 1`, `dflash.has_confidence_head = 1`). The earlier `LFM3-1.7B-DFlash2-Q8_0.gguf` (`0de5d363…05c0`, 368,525,024 B) and `-Q4_K_M.gguf` (`1cc8d124…9204`, 206,208,736 B) were also fetched and tested; Q4_0 ships.
- Spec: `--spec-type draft-dflash2,ngram-mod --spec-draft-n-max 7 --spec-draft-n-min 0 --spec-ngram-mod-n-max 7 --spec-ngram-mod-n-match 8`; `SPEC_TYPE=draft-dflash2,ngram-mod`, `SPEC_N_MAX=7`, `SPEC_NGRAM_MATCH=8`, `DRAFT_PATH=/var/lib/smalltalk/models/LFM3-1.7B-DFlash2-Q4_0.gguf`.

## Representative battery (paired, shipped flags)

Interleaved paired 5-rep blocks on the Q5_K target, fresh server per block, binary `/home/tweedge/hill/bin/llama-server-step-penalty` (md5 `52dc9c9ed40969619748623def30ba9a`, identical to `/opt/smalltalk/llama.cpp/bin/llama-server`), CTX 16384 q8_0 KV, `--cache-reuse 256`, `--reasoning-budget 160` + wrap-up message. Baseline (`W-pair-base1..4`) = DSpark-Q8_0 + `draft-dspark,ngram-mod` n_max 3 ngram 3 n_match 8; candidate (`W-pair-cand1..4`) = DFlash2-Q4_0 + `draft-dflash2,ngram-mod` n_max 7 ngram 7 n_match 8. Order was base,cand,cand,base | base,cand,cand,base. All results are in `ha_W-*`, `mem_W-*.json`, and `ha_W-manifest.json` (`full_labels` has every screening block); per-rep values are in the manifest.

| config | blocks / reps | tok/s | block means | Δ | total s | accuracy | acceptance | mean len | TTFT s | peak MB | VmSwap |
|---|---|---|---|---|---|---|---|---|---|---|---|
| shipped baseline (DSpark-Q8_0) | 4 / 20 | 93.35 ± 9.55 | 95.86 / 93.88 / 90.46 / 93.20 | — | 33.91 | 229/260 (88.1%) | 0.4384 (30,637/69,878) | 2.417 | 0.240 | 5781-5788 | 0 |
| **DFlash2-Q4_0 (shipped)** | 4 / 20 | **111.73 ± 12.81** | 110.26 / 116.80 / 113.28 / 106.60 | **+19.7%** | 30.11 | 233/260 (89.6%) | 0.2962 (37,033/125,023) | 3.350 | 0.234 | 5794-5875 | 0 |

All four candidate blocks are above all four baseline blocks (lowest candidate block 106.60 > highest baseline block 95.86); pooled per-rep gain +19.7%, pair-wise by block +15.0%, +25.2%, +20.6%, +14.4%. Accuracy is within the known ±5-10% wobble (and fresh 2x captures show the candidate ahead: 27/28 vs 26/28 real, 53/60 vs 53/60 synthetic). Total battery time falls 33.91 → 30.11 s and mean TTFT 0.240 → 0.234 s.

### Additional paired blocks (finalists)

| pair | labels | reps | tok/s | total s | accuracy | acceptance / mean len | peak MB |
|---|---|---|---|---|---|---|---|
| DSpark baseline vs DFlash2-Q4_0, n_match 8 | W-p1-base1/2 vs W-p1-q40nm8 | 10 vs 5 | 91.85 ± 8.55 → 108.68 ± 13.73 | 34.72 → 30.60 | 87.7% → 95.4% (62/65) | 0.432 / 2.385 → 0.281 / 3.263 | 5752 vs 5771 |
| DSpark baseline vs DFlash2-Q4_0, n_match 7 | W-p1-base1/2 vs W-p1-q40nm7 | 10 vs 5 | 91.85 ± 8.55 → 108.22 ± 12.84 | 34.72 → 30.42 | 87.7% → 87.7% | 0.432 / 2.385 → 0.288 / 3.289 | 5752 vs 5851 |
| DFlash2-Q8_0 vs DFlash2-Q4_0 (interleaved, 2x5) | W-q8pair-1/2 vs W-q40pair-1/2 | 10 vs 10 | 116.67 ± 17.36 → 119.89 ± 17.01 | 29.49 → 28.98 | 88.5% → 87.7% | 0.3153 / 3.527 → 0.3120 / 3.516 | 5926-5932 vs 5788-5798 |

The Q4_0-vs-Q8_0 difference is within noise (+2.8%, +137 MB lower memory), and Q4_0 is LiquidAI's official tested file with a Q8_0 selector kept for accuracy; Q4_0 ships.

### Acceptance / per-position behavior

llama-server's `draft acceptance` is accepted/generated; with DSpark (3-token drafts) 0.44 of drafted tokens accepted, mean acc len 2.42 (1 + 1.42). With DFlash2 at 7-token drafts, 0.30 of drafted tokens accepted, mean acc len 3.35 (1 + 2.35) — **+0.93 tokens per verify pass**. Per-case acceptance on the representative battery is higher on templated HA turns (e.g. final reps of W-pair-cand1/cand2 logged `draft acceptance = 0.70 (189/245), mean len = 6.40`; early tool cases ~0.20-0.34) and lower on novel prose, the same pattern DSpark showed, but from a higher mean. `SPEC_N_MAX=7` is also `n_rs_seq` (LFM3's recurrent rollback snapshot window), and no run logged a checkpoint restore (`restore checkpoint` count = 0 in all DFlash2 logs). `draft-dflash2` cannot be combined with `draft-dspark` (dflash family types are mutually exclusive; llama.cpp throws at init).

## Spec-knob sweep on the new base (screening 2-3 reps)

All screening blocks ran via `bench/profile_battery.sh` on the Q5_K target; per-block values and flags are in `ha_W-manifest.json` `full_labels` and `screening_summary`. Fresh-server 2-3 rep blocks have ±10-15 tok/s spread, so the conclusions rely on (a) where the optimum is flat vs clearly worse and (b) the paired 5-rep confirmations above.

| knob/config | screen mean tok/s (reps) | conclusion |
|---|---|---|
| DSpark-Q8_0 baseline, n_max 3, ngram 3, n_match 8 | 84-92 (2-3) | baseline; ~2.42 mean len |
| DSpark-Q4_0 (from F16) n_max 3 | 89.1 (2), 88.2 (q8-derived, 2) | flat within noise; not a win now that DSpark is replaced |
| DSpark n_max 4 / n_max 4 ngram 4 | 84.2 / 88.5 (2) | acceptance drops (0.33), no gain |
| DSpark n_match 7 / 10 | 83.5 / 83.7 (2) | flat; 8 remains optimum |
| **DFlash2-Q4_0, n_max 7, ngram 7, n_match 8** | **101.4-114.9 across screening blocks (2-3)**, paired 108.7-119.9 (5) | **winner** |
| DFlash2-Q4_0 n_max 6 | 92.3 (2), 109.7 (3) | within/near noise of 7; 7 chosen (7 > 6 in the same stage) |
| DFlash2-Q4_0 n_max 8 / 9 / 11 | 93.1 / 97.9 / 93.6 (3) | worse; acceptance 0.25/0.20, mean len stalls ~3.4 |
| DFlash2-Q4_0 ngram n_max 5 / 6 / 4 (n_max 7) | 101.4 / 105.9 / 102.3 (3) | ngram 7 with n_max 7 is best (~107-110) |
| DFlash2-Q4_0 n_match 7 / 9 / 10 / 12 / 16 | 107.3-114.9 (3) / 107.9 / 108.0 / 98.6 / 103.8 | 7-8 flat optimum; 8 ships |
| DFlash2-Q4_0 n_min 0 / 4 / 5 / 6 | 108.4 / 107.1 / 107.6 / 108.9 (3) | flat; default 48 kept |
| DFlash2-Q4_0 p-min 0.05 / 0.1 / 0.2 | 107.3 / 99.9 / 105.4 (2) | flat/worse; off kept |
| DFlash2-Q4_0 probabilistic sampling | 107.4 (2) | flat at temp 0.1 |
| DFlash2-Q4_0 draft KV q8_0 / q4_0 | 111.6 (3) / 99.6 (2) | flat/worse; leave draft KV f16 |
| DFlash2-Q4_0 draft n_ubatch 8 / 16 | 100.4 (3) / 104.5 (2) | flat/worse |
| DFlash2-Q8_0 n_max 7 | 99.8-108.1 (3), paired 116.7 (5) | within noise of Q4_0, +137 MB; rejected |
| DFlash2-Q4_K_M n_max 7 | 99.3-104.5 (3) | ~-5%; rejected |
| DSpark-lite32K (Paretrix, 142 MB) | 83.4 (2) | smaller DSpark variant; not a win |
| DSpark-Paretrix-Balanced | failed to load (file absent) | not evaluated further |
| ngram-mod alone | 71.8-75.5 (2) | far below the combo |
| DSpark alone / DFlash2 alone | 74.9 / 91.9 (2) | combo is required for the win |
| DSpark-Q8_0 old knobs (nmax 4, n_match 7/10, Q4_0) on Q5_K base | 82-89 (2) | confirms the old curve is stale and DSpark has no headroom left |

## Warm deterministic probe

`fast_bench.py`, prompt "Write a short paragraph about the history of home automation.", temperature 0, max_tokens 200, 2 warmups + 5 reps, port 8081, `--prio 2`, Q5_K target, `smalltalk-llm` stopped. Baseline spec = shipped pre-experiment flags (DSpark-Q8_0, draft-dspark,ngram-mod n_max 3 ngram 3 n_match 8); candidate = DFlash2-Q4_0, draft-dflash2,ngram-mod n_max 7 ngram 7 n_match 8; nospec = no spec flags.

| config | spec probe tok/s | nospec probe tok/s |
|---|---|---|
| shipped baseline (DSpark-Q8_0) | 180.10 ± 0.41 (vals 180.02, 180.53, 179.52, 179.98, 180.45) | 68.67 ± 0.21 |
| **DFlash2-Q4_0 (shipped)** | **258.42 ± 1.37** (vals 259.60, 256.21, 259.38, 258.83, 258.09) | 68.83 ± 0.24 |

Spec probe gain **+43.5%**; spec-off unchanged (as expected — drafter only affects the speculative path). Raw probe outputs/logs: `ha_W-probe-results.txt`; logs on the Jetson in `/home/tweedge/campaign/results/W-probes/`.

## Quality judge (agent, blind, no external LLM judge)

Per the updated protocol, byte-identical output is not required and output quality is graded directly. Fresh paired captures on port 8081 under identical frozen flags: base = Q5_K target + DSpark-Q8_0 (shipped pre-experiment flags), candidate = Q5_K target + DFlash2-Q4_0 (candidate flags). Captured 2 runs of the 14-case representative battery (`ha_W-judge/base-real-r{1,2}.json`, `dflash2-real-r{1,2}.json`), 2 runs of the 30-scenario synthetic battery (`base-syn-r{1,2}.json`, `dflash2-syn-r{1,2}.json`), and a 14-case deterministic replay at temperature 0, seed 42 (`base-det.json`, `dflash2-det.json`, via `det_battery.py`). Pairs were serialized into randomized blinded A/B sheets (seed 20261225; `ha_W-judge/blind_key.json` records which side the candidate was; blind text in `blind_real.md`, `blind_syn.md`), and graded by reading both sides against the rubric:

1. **Correctness** — factual answers true, no hallucination/garbling.
2. **Tool calls and arguments** — right tool, right args, no spurious/missed calls.
3. **Instruction and voice-format adherence** — brevity caps, "just a number"/"yes or no", plain spoken style.
4. **Coherence and completeness** — no truncation/empty output.
5. **Appropriate refusal** — declines unavailable live data instead of inventing it.

Rule-based capture rates: real 14x2 base **26/28** (both failures `forecast_followup_call`, wrong `search_wikipedia`), DFlash2 **27/28** (r1 fails `temperature_weather_call` no-tool-call, r2 14/14); synthetic 30x2 base **53/60**, DFlash2 **53/60** (both fail the same ambiguous `weather` and `implicit_climate` scenarios, plus `ocean` brevity). Deterministic replay: base 11/13 scored, DFlash2 11/13 scored; 5/14 cases byte-identical, the rest differ in wording/tool-arg choice — expected because a different drafter proposes different tokens while the target verifier preserves the distribution.

**Blind judge verdicts: 2W / 3L / 83T** (64/88 pairs differ; 24 identical; verdicts and per-pair reasons in `bench/results/ha_W-judge-results.json`).

- Wins: real r2 `forecast_followup_call` (DFlash2 calls `homeassistant__GetLiveContext` — the correct tool — where base calls `search_wikipedia`); synthetic r1 `leap_year` (DFlash2 obeys the ≤12-word cap, base adds a sentence, 13 words).
- Losses: real r1 `temperature_weather_call` (DFlash2 gives a text-only "unable to retrieve" reply instead of making the `GetLiveContext` call — the same failure mode also appears in base sampling runs); synthetic r2 `light_off_named` (single-sample empty response where base calls `HassTurnOff`; DFlash2 answered the same scenario correctly in r1); synthetic r2 `no_tool_nonsense` (empty response; base's refusal text is itself garbled/truncated but non-empty — both rule-pass as no-tool).
- Pattern: no systematic quality shift; 59 of the 64 differing pairs are equivalent quality (different phrasing, equivalent tool args), and the empty-response losses are known LFM3 sampling wobble on ambiguous/negative prompts (base also produced empty content on `implicit_climate` r1/r2 and `no_tool_nonsense` r1). Both the rule-based captures and the judge agree: **quality preserved**. Because speculative decoding verifies every token against the unchanged Q5_K target, the output distribution is mathematically the target's.

## Full-stack stress test (deployed DFlash2-Q4_0, all three services resident)

After deploying the DFlash2 drafter + updated `serve.sh` and confirming `smalltalk-llm` self-test PASSED (warmup/TTFT, forced and auto tool calls, multi-turn cache; 3.75 mean draft length on its first probe), a 90 s concurrent stress run drove STT + LLM + TTS simultaneously at concurrency 2 each. Logs and the 1 s memory/swap sampler are in `bench/results/ha_W-stress/`.

| service | requests | duration | errors | p50 / p95 |
|---|---|---|---|---|
| STT | 197 | 90.6 s | 0 | 0.90 / 1.12 s |
| LLM | 49 | 92.6 s | 0 | 3.41 / 6.41 s (stream TTFT p50 1.47 s) |
| TTS | 28 | 93.2 s (243 s audio) | 0 | 4.23 / 13.57 s |
| **combined** | 274 | 94 s | **0** | — |

`MemAvailable` bottomed at **1,599,688 kB (~1.60 GB)**; every service's `VmSwap` stayed **0 kB** throughout; all three MainPIDs unchanged (`smalltalk-llm` 555326, `smalltalk-stt` 755, `smalltalk-tts` 40701); zero `oom-kill`/`out of memory`/`Main process exited`/`Scheduled restart`/`Failed with result` events in the stress window; all three units active and `/health` ok afterward. (Note: post-stress journal samples show an old `smalltalk-tts` OOM event at 12:07 local from an earlier session, outside this window.)

## Shipping changes and provenance

- `services/2-llm-llama.cpp-smalltalk-managed/serve.sh`: `DRAFT_PATH` default `$M/LFM3-1.7B-DFlash2-Q4_0.gguf`; `SPEC_TYPE=draft-dflash2,ngram-mod`; `SPEC_N_MAX=7` (passed to both `--spec-draft-n-max` and `--spec-ngram-mod-n-max`); `SPEC_NGRAM_MATCH=8`; comments updated. Explicit env overrides still win; `--spec-ngram-mod-n-max` and `--spec-draft-n-max` continue to share `SPEC_N_MAX`.
- `bootstrap.sh`: fetches `https://huggingface.co/LiquidAI/LFM3-1.7B-DFlash2-GGUF/resolve/main/LFM3-1.7B-DFlash2-Q4_0.gguf` with SHA-256 `21f902addbb3c402f022a63fc2b06f94393eccc091de3c9da7f61451ddd63707` (replaces the community DSpark-Q8_0 fetch), and env-file header comment updated. Target derivation unchanged (Q5_K tied embedding still derived from pinned upstream QAD-Q4_0).
- `scripts/fetch-models.sh`: adds `LiquidAI/LFM3-1.7B-DFlash2-GGUF` repo and defaults to `LFM3-1.7B-QAD-Q4_0.gguf LFM3-1.7B-DFlash2-Q4_0.gguf`.
- `systemd/smalltalk-llm.service`: description mentions DFlash2.
- `docs/CONFIG.md`, `docs/OPERATIONS.md`, `docs/DEVELOPMENT.md`, `docs/PERFORMANCE.md`, `README.md`, `AGENTS.md`, `bench/sweep_frontier.sh`: document the DFlash2 drafter, `SPEC_N_MAX=7`, acceptance/mean length, the +19.7% paired / +43.5% probe numbers, the quality judge, the rejected candidates and the historical DSpark notes (soft-wrapped per AGENTS).
- No llama.cpp patch changed; `llama-server` stays md5 `52dc9c9ed40969619748623def30ba9a`. New file: `/var/lib/smalltalk/models/LFM3-1.7B-DFlash2-Q4_0.gguf` (231,948,000 B, sha256 `21f902addbb3c402f022a63fc2b06f94393eccc091de3c9da7f61451ddd63707`, smalltalk:smalltalk 0644). The old `LFM3-1.7B-DSpark-Q8_0.gguf` remains on disk for reference but is no longer referenced by `serve.sh`/`bootstrap.sh`.
- **Deployment on jetson-voice.lan (2026-12-25):** `serve.sh` updated (backup at `serve.sh.bak-exp07`); DFlash2-Q4_0 drafter installed and SHA-256 verified; `smalltalk-llm` restarted, startup self-test PASSED, all three services active + HEALTHY, `/health` ok; full-stack stress recorded above.

## Rejected candidates and caveats

- **DFlash2-Q8_0 / Q4_K_M:** Q8_0 within noise of Q4_0 at +137 MB; Q4_K_M ~-5% slower. Q4_0 ships.
- **DSpark-lite32K / Paretrix DSpark:** smaller DSpark variants underperform the official DFlash2.
- **DFlash2 n_max 6/8/9/11:** 6 within noise of 7; 8+ regress (acceptance falls as rejected tokens accumulate; 7 is the flat optimum and also the rollback window).
- **ngram n_max 4-6, n_match 6/9/10/12/16, n_min 0/4/5/6, p-min 0.05-0.2, probabilistic sampling, draft KV q4_0/q8_0, draft ubatch 8/16:** flat or worse; shipped config keeps defaults.
- **ngram-mod alone (~75), DSpark alone (~75), DFlash2 alone (~92):** far below the combo.
- **Memory:** DFlash2-Q4_0 adds ~10-85 MB peak over DSpark-Q8_0 (5794-5875 vs 5781-5788 MB) because the 7-token block widens the draft/feature buffers; VmSwap 0 throughout and ~1.6 GB MemAvailable during full-stack stress.
- **Old DSpark-era experiments (ha_L-*, ha_Q-*, ha_T-*) remain valid for their drafter** but are superseded for the shipped config; the notes in AGENTS/PERFORMANCE are marked historical.
- **Verification is a chain, not a tree, in llama.cpp:** Liquid's own runtime accepts ~5-6 tokens/step with a 15-node tree; llama.cpp verifies one chain and accepts ~3.3-3.5 here. A tree verifier is a possible future win (out of scope for this option).

# Speculative-decoding knob & drafter re-sweep on the 5-patch baseline (2026-12-25, phase-2 experiment P2-01)

Goal: re-run the speculative-decoding knob and drafter curve on the final shipped baseline (llama.cpp v1.2.0 + five patches including the DFlash2 arena-reuse backport, binary md5 `6ca36ae2aa79da857e2d0e3af77e3431`) after the sampler fast path, Q5_K tied-embedding target, DFlash2 drafter and arena graph fix, and look for config-only (or tiny clean local config/provenance) gains >= +2.5%. Everything ran on jetson-voice.lan with STT/TTS resident and `smalltalk-llm` stopped, Q5_K target (`LFM3-1.7B-QAD-Q4_0-embQ5_K.gguf`, sha256 `8054bd0d…f0c9`), official DFlash2-Q4_0 drafter (`LFM3-1.7B-DFlash2-Q4_0.gguf`, sha256 `21f902ad…3707`), CTX 16384 q8_0 KV, `--cache-reuse 256`, `--reasoning-budget 160` + wrap-up message, and the shipped spec flags `--spec-type draft-dflash2,ngram-mod --spec-draft-n-max 7 --spec-draft-n-min 0 --spec-ngram-mod-n-max 7 --spec-ngram-mod-n-match 8` unless a knob is named. Raw results are in `bench/results/ha_Y-*`, `mem_Y-*.json`, `ha_Y-manifest.json`, `ha_Y-judge-results.json` and `bench/results/ha_Y-judge/`.

**Outcome: no shipped change.** No config-only or metadata-override candidate cleared the >= +2.5% gate consistently on the representative battery. The shipped configuration (`SPEC_N_MAX=7`, `SPEC_NGRAM_MATCH=8`, DFlash2-Q4_0, no extra flags) stays; `serve.sh`, `bootstrap.sh`, env defaults, docs defaults and the deployed binary are unchanged. The sweep also re-baselined the shipped curve on the final 5-patch binary and confirms every previously rejected knob is still rejected.

## TL;DR

- **The spec-knob surface is exhausted on the shipped config.** DFlash2 `--spec-draft-n-max` 5/6/8/9/10/11/12, ngram `n_max` 3/5/6/8/10, ngram `n_match` 3-12, ngram `n_min` 0-64, draft `n_min` 1/3/5, `--spec-draft-p-min` 0.02-0.9, probabilistic drafting, `--no-spec-draft-backend-sampling`, `--spec-draft-p-split`, draft threads/prio/poll/n-ubatch, draft KV quant (`-ctkd/-ctvd` q8_0/q4_0), ngram drafter types (`ngram-map-k`/`ngram-simple`/`ngram-map-k4v`, alone or stacked), `draft-dflash2` alone, `--override-kv dflash.selector_top_k` 8/12/24/32 and DFlash2-Q8_0 all measured flat or worse on the representative battery. No candidate reached +2.5%; most were within ±2% or clearly regressed.
- **The only reproducible-looking screen win (ngram `n_match` 5/6) did not survive paired confirmation.** Deterministic temp-0 greedy screens showed `n_match` 5 at +3.1% (105.67 vs 102.53-102.65 tok/s) and 6 at +1.6%, with `n_match` 4 at +1.5% and 7 at +0.8%; but interleaved 5-rep battery blocks put `n_match` 5 at 108.57 and `n_match` 6 at 107.46 vs 121.69 baseline (-10.8% / -11.7%, an acceptance artifact of the screen's fixed-prompt greediness), and `n_match` 7 at +0.16% (123.16 vs 122.96 over 10+10 reps). `n_match=8` remains the optimum.
- **Re-baselined shipped config on the final 5-patch binary:** paired 5-rep battery blocks read 121.69 ± 15.05 (4 blocks / 20 reps, `Y-pair-base1..4`) and 122.96 ± 15.89 (2 blocks / 10 reps, `Y-nm7pair-base1/2`) tok/s; warm deterministic probe 263.10/263.55 tok/s; spec-off 68.83 tok/s; median acceptance ~0.29-0.34, mean len ~3.3-3.9. Earlier experiment-08 numbers (120.54 ± 13.23, probe 262.41) are consistent within run-to-run drift.
- **Quality:** speculative decoding verifies every token against the unchanged Q5_K target, so the output distribution is the target's. The one confirmed finalist (`n_match` 7) was quality-checked directly: fresh paired captures on the same binary gave equal rule pass rates (real 12/14 vs 12/14, synthetic 26/30 vs 26/30), a 14-case deterministic replay 13/14 identical, and an agent blind judge **2 wins / 3 losses / 39 ties** over 44 pairs (25 identical) — no systematic shift.
- **RAM / health:** every battery block reported `VmSwap` 0; peak `MemTotal − MemFree − Cached` was 5829-5958 MB on the screening blocks and 6129-6144 MB on the late paired blocks (page cache accumulated after 450+ result directories in one day; both sides equal, decode unaffected). Because nothing shipped, the deployed stack was not changed: all three services stayed active, `/health` ok and no stray port-8081 server after every batch; a fresh self-test PASSED on each restore.

## Shipped baseline (re-measured)

The deployed configuration on the final 5-patch binary, as used for every comparison here: target `LFM3-1.7B-QAD-Q4_0-embQ5_K.gguf`, drafter `LFM3-1.7B-DFlash2-Q4_0.gguf`, `--spec-type draft-dflash2,ngram-mod`, `--spec-draft-n-max 7 --spec-draft-n-min 0 --spec-ngram-mod-n-max 7 --spec-ngram-mod-n-match 8`, CTX 16384 q8_0 KV, `-b 1024 -ub 256 -t 6 -fa on --cache-reuse 256 --jinja --reasoning-budget 160`.

| run | reps | tok/s | total s | accuracy | acceptance / mean len | TTFT s | peak MB | VmSwap |
|---|---|---|---|---|---|---|---|---|
| greedy battery (temp 0) `Y-g-base1/2`, `Y-g2-base1..3`, `Y-g3-base1/2`, `Y-g4-base1/2`, `Y-g5-base1/2` | 12 runs × 1 | 101.89-102.65 (weighted 97.72-98.55) | 31.55-31.82 | — | 0.2598 / 2.965 | 0.374-0.381 | — | — |
| 2-rep battery `Y-s1-A1/A2` | 4 | 105.65 / 106.10 | 31.80 / 30.95 | 23/26, 22/26 | 0.2569 / 3.118, 0.2717 / 3.160 | 0.286 | 5829, 5926 | 0 |
| 3-rep battery `Y-s2-base1/2`, `Y-s3-base1/2` | 12 | 115.97 / 116.67 / 107.53 / 114.90 | 29.83 / 28.60 / 29.83 / 29.73 | 34/39, 34/39, 35/39, 34/39 | 0.2822 / 3.316 … 0.2809 / 3.276 | 0.257 | 5871-5930 | 0 |
| paired 5-rep `Y-pair-base1..4` | 20 | 121.69 ± 15.05 (blocks 128.54 / 120.24 / 112.02 / 125.98) | 32.83 | 232/260 (89.2%) | 0.334 / 3.803 | 0.614* | 6137-6142 | 0 |
| paired 5-rep `Y-nm7pair-base1/2` | 10 | 122.96 ± 15.89 (blocks 117.92 / 128.00) | 27.75 | 113/130 (86.9%) | 0.304 / 3.439 | 0.235 | 5871-5935 | 0 |
| warm deterministic probe (spec) `Y-p2-base1/2` | 2 × 5 | 263.10 ± 1.12 / 263.55 ± 1.38 | — | — | mean len 5.96 | — | — | — |
| warm deterministic probe (nospec) `Y-p2-nospec` | 5 | 68.83 ± 0.18 | — | — | — | — | — | — |

\* The `Y-pair-*` set showed elevated TTFT on both sides (0.61-0.67 s vs 0.23-0.26 s elsewhere) and peak memory 6129-6144 MB; this is shared-host page-cache/launch effect after the day's runs, not a flag effect (decode `predicted_per_second` is per-request and unaffected, and the later `Y-nm7pair-*` set on the same binary returned to 0.234-0.236 s TTFT and 5871-5935 MB).

## Screening: deterministic temp-0 battery (`q_greedy.py`)

One deterministic run of the 14-case representative battery at temperature 0 per label (fresh server, port 8081, `-lv 4` stats captured) to compare many knobs at low noise. Baseline is 102.19-102.65 tok/s (mean len 2.965, acceptance 0.2598); ngram-mod drafts ~50 times per run, DFlash2 drafts ~860 times at ~7.3 ms/call; no checkpoint restores in any run. Full results in `ha_Y-greedy-results.txt` / `ha_Y-greedy-stats.json`.

| knob | screened values | tok/s (baseline 102.2-102.7) | conclusion |
|---|---|---|---|
| `--spec-draft-n-max` | 6, 8 (at n_match 5) | 94.75, 88.59 | worse; the clean 2-rep battery blocks (`Y-s1-n6/n8` at n_match 8) were 98.45 / 93.30 vs 105.65-106.10 baseline; 7 stays optimum |
| `--spec-ngram-mod-n-match` | 3, 4, 5, 6, 7, 9, 10, 11, 12 | 99.85, 104.10, 105.67/105.84/105.85, 104.21, 103.31, 102.04, 101.24, 100.67, 99.42 | 4-7 appear better on the fixed-prompt screen; did not reproduce on the battery (below) |
| `--spec-ngram-mod-n-max` | 3, 5, 6, 8, 10 (n_max 7) | 98.51, 98.90, 99.40, 94.23, 95.07 | flat/worse; shared 7 stays |
| decoupled ngram n_max + n_match | 5/5, 6/5, 8/5, 6/7 | 100.21, 100.72, 94.29, 99.90 | flat/worse |
| `--spec-ngram-mod-n-min` | 0, 4, 16, 64 (at n_match 8); 4, 5, 6 (only measured at n_match 5/6) | 102.27-102.47; at nm5 n_min 4/5/6 = 105.73/105.41/105.74 vs 105.44 control (n_min=0), at nm6 n_min 5/6 = 104.02/104.05 vs 104.22 control (n_min=0) | flat; default 48 stays |
| `--spec-draft-n-min` | 1, 3, 5 | 102.02-102.24 | flat |
| `--spec-draft-p-min` | 0.02, 0.05, 0.1, 0.15, 0.2, 0.25, 0.3, 0.5, 0.7, 0.9 | 102.43, 102.34, 102.41, 102.22, 102.00, 98.56, 91.71, 82.04, 75.61, 65.98 | flat ≤0.15, collapses above; off stays |
| `--spec-draft-sampling probabilistic` | — | 102.09 | flat (temp 0.1 default, greedy drafting) |
| `--no-spec-draft-backend-sampling` | — | 102.31 | flat (DFlash2 never uses draft backend sampling; drafts on h_nextn) |
| `--spec-draft-threads` 1/2/3, `--spec-draft-prio 2`, `--spec-draft-poll 1` | — | 102.23-102.33, 102.33, 102.06 | flat (draft pass is GPU work) |
| `--spec-draft-n-ubatch` | 16, 32, 128 | 102.12, 101.91, 102.28 | flat/worse |
| `-ctkd/-ctvd` draft KV | q8_0, q4_0 | 99.73, 97.56 | q8_0 within noise, q4_0 worse; f16 stays |
| drafter types alone | `draft-dflash2` only; `ngram-mod` only | 99.12; 64.36 | combo is required |
| extra ngram drafters | `ngram-map-k` size-n/size-m 5/7 and 6/7, `ngram-simple` 5/7, `ngram-map-k4v` 5/7 alone; `ngram-mod`(nm5)+`ngram-map-k`(6/7) | 99.47, 99.08, 99.00, 99.43; 105.35 | alone worse; stacked = nm5 alone (105.85) within noise |
| `--override-kv dflash.selector_top_k` | 8, 12, 24, 32 | 101.98, 102.08, 101.75, 102.10 | flat; 48 fails to load (hidden size too small for lattice) |
| DFlash2-Q8_0 drafter | — | 101.49 | flat, +137 MB; Q4_0 stays |

## Screening: 2-3 rep frozen representative battery blocks

3-rep blocks (each fresh server): baseline 115.97/116.67/107.53/114.90; `n_match` 4 101.27; `n_match` 5 112.20/106.07; `n_match` 6 116.90; `n_match` 7 115.93; `--spec-draft-p-split 0.0` 117.37, `1.0` 113.87 (flat: v1.2.0 does not wire `p_split` into the DFlash2 draft path); block noise is ±4-5 tok/s so these single blocks cannot separate ±2%. 2-rep blocks covered `--spec-draft-n-max` 5/6/8/9/10/11/12 (94.95 / 98.45 / 93.30 / 92.10 / 93.70 / 97.60 / 94.55 vs baseline 105.65/106.10) and ngram`n_max` 6 (106.85) — all rejected.

## Finalist confirmation (interleaved 5-rep blocks)

`n_match` 7 was the only knob that reached paired confirmation (it had the best 3-rep screen block among the plausible levers and the probe showed a small win at 6). Also confirmed here: the screen's `n_match` 5/6 apparent win does not hold on the real (non-greedy) battery.

| pair | labels | blocks / reps | tok/s (block means) | Δ vs baseline | total s | accuracy | acceptance / mean len | TTFT s | peak MB | VmSwap |
|---|---|---|---|---|---|---|---|---|---|---|
| n_match 8 baseline | `Y-nm7pair-base1/2` | 2 / 10 | 117.92 / 128.00 → 122.96 ± 15.89 | — | 27.75 | 113/130 (86.9%) | 0.304 / 3.439 | 0.235 | 5871-5935 | 0 |
| n_match 7 | `Y-nm7pair-a/b` | 2 / 10 | 119.76 / 126.56 → 123.16 ± 14.56 | **+0.16%** | 27.70 | 110/130 (84.6%) | 0.302 / 3.434 | 0.234 | 5904-5921 | 0 |
| n_match 8 baseline (earlier set) | `Y-pair-base1..4` | 4 / 20 | 128.54 / 120.24 / 112.02 / 125.98 → 121.69 ± 15.05 | — | 32.83 | 232/260 (89.2%) | 0.334 / 3.803 | 0.614* | 6137-6142 | 0 |
| n_match 5 | `Y-pair-nm5a/b` | 2 / 10 | 109.12 / 108.02 → 108.57 ± 7.12 | **-10.8%** | 35.36 | 118/130 (90.8%) | 0.294 / 3.436 | 0.642* | 6130-6142 | 0 |
| n_match 6 | `Y-pair-nm6a/b` | 2 / 10 | 105.68 / 109.24 → 107.46 ± 10.49 | **-11.7%** | 36.10 | 114/130 (87.7%) | 0.293 / 3.485 | 0.662* | 6129-6144 | 0 |

The `n_match` 5/6 greedy-screen gains were a fixed-prompt artifact: on the real 14-case battery with the default temperature (0.1) they cut ngram-mod's contribution and cost ~11% decode. `n_match` 7 is +0.16% — indistinguishable from zero and far under the gate. Accuracy differences are the known ±5-10% case wobble (single samples at temp 0.1).

## Warm deterministic probe

`fast_bench.py` ("Write a short paragraph about the history of home automation.", temperature 0, max_tokens 200, 2 warmups + 5 reps, port 8081, fresh server per label; `ha_Y-probe-results.txt`):

| config | probe tok/s | spec-off tok/s |
|---|---|---|
| shipped baseline (`n_match` 8) | 263.10 ± 1.12, 263.55 ± 1.38 | 68.83 ± 0.18 |
| `n_match` 5 | 256.61 ± 1.69, 256.05 ± 1.90 | — |
| `n_match` 6 | 308.79 ± 2.55, 310.27 ± 2.23 | — |

The fixed probe prompt repeats its phrasing after warmup, so `n_match` 6 catches the ngram-mod chain there and reads ~+17%; on the non-repeating representative battery it was **-11.7%** (`Y-pair-nm6*`), confirming the battery as the scoreboard and showing why the probe is only a screen.

## Quality judge (agent, blind)

Paired full-response captures on the same 5-patch binary for the finalist `n_match` 7 vs shipped `n_match` 8 (port 8081, identical frozen flags except `--spec-ngram-mod-n-match`): 1 run of the 14-case real battery, 1 run of the 30-scenario synthetic battery, and a 14-case deterministic replay (temperature 0, seed 42) per side (`bench/results/ha_Y-judge/`). Rule pass rates: real 12/14 both; synthetic 26/30 both. Deterministic replay: 13/14 identical content+reasoning+calls (only `wikipedia_jimmy_answer` differs in wording). Pairs were randomized (seed 20261225, `blind_key.json`) into blinded A/B sheets (`blind_sheets.md`) and graded against the rubric (correctness; tool calls/args; instruction/voice format; coherence; refusal):

**Verdict: 2 wins / 3 losses / 39 ties over 44 pairs (25 identical).** Wins (candidate 7): `timer_start_call` (candidate calls `intent__HassStartTimer(minutes=15)`, base only promises), `boiling` (candidate obeys the <=12-word cap, base adds a second sentence). Losses: `forecast_followup_answer` (candidate makes a `search_wikipedia` continuing call, base answers honestly that no live forecast is available), `timer_status_answer` (candidate asks the user instead of calling `intent__HassTimerStatus`), `count_r` (candidate writes 7 words vs the <=5 cap). All differences are single-sample sampling wobble at temperature 0.1 on an unchanged target; no systematic quality shift. Full per-pair verdicts in `ha_Y-judge-results.json`.

## Rejected candidates and notes

- **DFlash2 `--spec-draft-n-max` 5/6/8/9/10/11/12:** all <= baseline (2-rep blocks 92-98 tok/s vs 105.7-106.1). `n_max` 8+ acceptance falls to 0.18-0.24 and ms/tok rises; 7 stays the optimum on the 5-patch binary and still sets `n_rs_seq=7` (0 checkpoint restores in every run). The `n_max` 6/8 greedy screens at n_match 5 (94.75 / 88.59) and the clean 2-rep battery blocks (`Y-s1-n6/n8`, 98.45 / 93.30 vs 105.65-106.10 baseline) confirm.
- **ngram `n_match` 3-12:** 4-6 regress on real-battery blocks (-10.8%/-11.7% paired; 4: 101.27 on 3-rep screen); 9-12 flat-to-worse; 7 +0.16% within noise. `SPEC_NGRAM_MATCH=8` stays.
- **ngram `n_max` 3-10, decoupled ngram/draft sizes, ngram `n_min` 0/4/16/64 (and 4/5/6 only at n_match 5/6), draft `n_min` 1/3/5:** flat or worse; shared `SPEC_N_MAX=7` and ngram `n_min` default 48 stay.
- **`--spec-draft-p-min` 0.02-0.9:** flat through 0.15, then monotonically worse (0.3: -10%, 0.5: -20%, 0.9: -35%); off stays.
- **`--spec-draft-p-split` 0.0/1.0:** flat — v1.2.0 parses it but does not use it in the DFlash2 draft path.
- **probabilistic drafting, `--no-spec-draft-backend-sampling`, draft threads/prio/poll/n-ubatch, draft KV q8_0/q4_0:** flat or worse; the DFlash2 backend-sampling flag is a no-op for this head (selector lattice is read from h_nextn on the host).
- **ngram-mod/map-k/simple/k4v alone or stacked; `draft-dflash2` alone; `--override-kv dflash.selector_top_k` 8-32; DFlash2-Q8_0:** all flat or worse; the combo with Q4_0 stays. `selector_top_k=48` fails to load (`n_embd` 2048 < top_k·(top_k+1) = 2352).
- **Memory:** peak `MemTotal − MemFree − Cached` 5829-5958 MB on screening blocks, 6129-6144 MB on the late paired blocks (page cache; both sides equal), `VmSwap` 0 in all 33 `mem_Y-*.json` files. No candidate changed RAM materially; nothing shipped so no new stress test was needed — the deployed stack was left untouched and verified active/HEALTHY after every batch.
- **Deployment state:** primary worktree untouched; jetson `smalltalk-llm` restored with self-test PASSED after each batch, all three services active, `/health` ok, no stray 8081 server; deployed binary md5 `6ca36ae2aa79da857e2d0e3af77e3431`, `/opt/.../serve.sh`, models and `/etc/smalltalk/llm.env` unchanged.

## Reproducing

Analyze the archive with the campaign helper scripts on the Jetson (`/home/tweedge/campaign/y/`: `summarize_y.py`, `greedy_summary.py`, `spec_stats.py`, `y_batch.sh`, `y_greedy_batch.sh`, `y_probe_batch.sh`, `y_quality.sh`). The frozen battery is `bench/ha_real_battery.json`; probe and quality captures used `fast_bench.py`, `capture_quality.py` and `det_battery.py`. No result file older than this experiment was edited.

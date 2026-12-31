# Phase-2 P2-07: retest draft-side quantization (2026-12-30/31)

Goal: determine whether any draft-side quantization still makes sense on the shipped P2-04 stack (llama.cpp v1.2.0 + 6 patches, binary md5 `fd1164669114847bbd7092c1cdc11ff0`; f16 KV; target LFM3-1.7B-QAD-Q4_0-embQ5_K.gguf; derived DFlash2-Q4_0 drafter with a draft-only Q4_0 output head, sha256 `17387242…29bc2`) and whether a candidate clears the phase-2 **>= +2.5%** paired representative-battery gate with quality preserved.

**Outcome: no candidate clears the gate; nothing ships.** The original Option 3 candidate (DSpark-Q8_0 → local Q4_0 from F16, +3.9% paired under the old >= 5% gate, PR #14) is obsolete: experiment 07 replaced DSpark with LiquidAI's official DFlash2-Q4_0 drafter and P2-04 gave that drafter its own derived Q4_0 output head. Retesting on the current stack means quantizing the DFlash2-Q4_0 body itself and/or its Q4_0 draft head lower. Every variant screened lost on the frozen representative battery: IQ4_XS head **-3.96%** paired (4x5 reps), IQ4_NL head **-2.98%** paired (2x3 reps), Q2_K head flat (**-0.62%** paired, 2x2 reps), and the hot-cache probe rejects Q3_K_M body (-0.8%), IQ3_S head (-3.7%), and Q2_0 head (-6.0%) outright. The +2.6-2.9% probe gains for IQ4_XS/IQ4_NL were an artifact of the ngram-heavy single prompt and reversed on the battery. Draft-side quantization is closed: keep the shipped derived Q4_0 head and official DFlash2-Q4_0 body.

## TL;DR

- **Old Option 3 (DSpark-Q8_0 → Q4_0) is not worth redoing.** Its +3.9% paired win existed because DSpark-Q8_0 was the only shipped drafter and Q4_0 cut its ~18-20% draft pass; DSpark is gone. The current drafter is already Q4_0 (official LiquidAI `LFM3-1.7B-DFlash2-Q4_0.gguf`, 232 MB) with a 147 MB derived Q4_0 output head appended by P2-04, which alone added ~+1.2% hot-cache / part of the +3.2% paired P2-04 win. What remains sensible to retest is whether anything *below* Q4_0 on the draft body or the draft head is faster on Orin: lower-bit K/IQ draft heads and a Q3_K_M DFlash2 body (selector kept Q8_0).
- **Hot-cache probe screens (fresh server, port 8081, 200 tokens, temp 0, 2 warmups + 5 reps; shipped flags; `ha_AF-probes/`):**

| draft (`-md`) | size B | probe mean ± sd tok/s | Δ vs baseline | draft ms/call | mean len | verdict |
|---|---:|---:|---:|---:|---:|---|
| shipped `DFlash2-Q4_0-headQ4_0.gguf` (baseline, run 1 / run 2) | 379,404,096 | 308.31 ± 0.45 / 309.10 ± 0.57 | — | 7.40 / 7.31 | 2.31 | baseline |
| `DF2-Q3KM-hQ4_0.gguf` (Q3_K_M body + selector Q8_0 + shipped Q4_0 head) | 355,557,184 | 306.25 ± 0.59 | -0.8% | 8.10 | 2.27 | reject (probe only) |
| `DF2-hQ2_K.gguf` (Q2_K head) | 317,964,096 | 310.32 ± 0.30 | +0.4% | 8.09 | 2.34 | reject (battery flat) |
| `DF2-hIQ4_XS.gguf` (IQ4_XS head, run 1 / run 2) | 371,212,096 | 317.41 ± 1.42 / 317.00 ± 1.50 | +2.9% / +2.6% | 7.86-8.14 | 2.44 | **reject (battery -3.96%)** |
| `DF2-hIQ4_NL.gguf` (IQ4_NL head) | 379,404,096 | 317.97 ± 1.18 | +2.9% | 8.08 | 2.44 | **reject (battery -2.98%)** |
| `DF2-hIQ3_S.gguf` (IQ3_S head) | 344,588,096 | 297.02 ± 0.55 | -3.7% | 8.89 | 2.21 | reject |
| `DF2-hQ2_0.gguf` (Q2_0 head) | 305,676,096 | 290.07 ± 0.45 | -6.0% | 9.83 | 1.99 | reject |

  K-quants (Q3_K/Q2_K) and IQ3_S/IQ4_XS/IQ4_NL land in slower few-row/K-quant paths or lose acceptance on Orin, consistent with P2-05's Q3_K head (-1.1%) and P2-04's Q4_K/Q5_0 head rejects. Only IQ4_XS and IQ4_NL looked promising on the probe, so both advanced to paired representative-battery blocks.
- **Representative battery, paired against the shipped P2-04 baseline (same binary/flags, only `-md` changes; fresh server per 5/3/2-rep block, interleaved):**

| candidate | pairs x reps | all-five mean | cold (repeat 1) | warm (repeats 2-5) | weighted tok/s | total s | paired all-five Δ | peak MB | VmSwap | accuracy |
|---|---:|---:|---:|---:|---:|---:|---:|---|---|---|
| **baseline** (shipped) | 4x5 | **133.69 ± 1.92** | **114.78 ± 0.88** | **138.43 ± 2.27** | 123.12 | 25.50 | — | 5847-5862 | 0 | 227/260 |
| IQ4_XS head | 4x5 | 128.39 ± 5.59 | 112.58 ± 3.74 | 132.34 ± 6.35 | 116.85 | 26.79 | **-3.96% ± 4.28%** | 5842-5860 | 0 | 234/260 |
| **baseline** (shipped) | 2x3 | **130.87 ± 1.32** | **114.00 ± 1.70** | **139.30 ± 1.13** | 118.65 | 27.08 | — | 5859-5869 | 0 | 62/78 |
| IQ4_NL head | 2x3 | 126.97 ± 2.03 | 112.35 ± 2.19 | 134.28 ± 4.14 | 116.95 | 26.52 | **-2.98% ± 0.57%** | 5863-5865 | 0 | 74/78 |
| **baseline** (shipped) | 2x2 | **121.65 ± 1.20** | **113.55 ± 0.92** | **129.75 ± 1.48** | 112.43 | 27.95 | — | 5772-5855 | 0 | 48/52 |
| Q2_K head | 2x2 | 120.93 ± 6.54 | 113.65 ± 2.76 | 128.20 ± 10.32 | 112.43 | 28.17 | **-0.62% ± 4.39%** | 5798-5801 | 0 | 47/52 |

  IQ4_XS: per-pair all-five Δ -0.18, -4.85, -1.18, -9.62% (0/4 faster); cold paired -1.91% ± 3.43%, warm -4.38% ± 4.77%, weighted -5.09% ± 3.31%, total +5.07% ± 4.37%. IQ4_NL: per-pair -3.39, -2.58% (0/2 faster); cold -1.42% ± 3.39%, warm -3.62% ± 2.19%, weighted -1.44% ± 1.89%, total -2.11% ± 1.95%. Q2_K: per-pair -3.73, +2.49% (noise); weighted +0.01% ± 4.67%. Draft acceptance was flat between baseline and candidates in the battery logs (baseline 0.290-0.297 vs IQ4_XS 0.268-0.296; acceptance lines in `ha_AF-manifest.json` `labels.*.log`), so the loss is step time, not acceptance. Accuracy wobble is the usual ±5-10% (13 scored cases per rep).
- **Screen pair (3 reps, 1 pair):** baseline `AF-screen-A1` 129.27 tok/s all-five (cold 120.2, warm 133.8) vs IQ4_XS `AF-screen-BIXS` 124.93 (cold 111.2, warm 131.8), -3.4% — the same negative sign as the paired blocks.
- **RAM / stress:** every block had server `VmSwap` 0 and `MemAvailable` 1.64-1.82 GB; peak 5842-5869 MB (baseline 5847-5869, candidates 5842-5865 — no RAM reduction on the pad because the road KV/feature buffers dominate, and the smaller head saves only 8-73 MB). No RAM-changing candidate shipped, so no full-stack 90 s stress re-run (P2-04 `ha_AB-stress/` remains the current stress evidence: 0 errors, VmSwap 0, MinAvailable 1.34 GB).
- **Incident:** jetson-voice.lan became unreachable at ~00:33 UTC 2026-12-31 in the middle of the `AF-q2k-A2` block (`server-AF-q2k-A2.log` truncated at memory fitting — the same kernel zram-thrash → power-reset failure mode known from Option 5). It recovered on a fresh boot at ~02:36 UTC (uptime 0 min, all three services active + HEALTHY, boot self-test PASSED, VmSwap 0, no stray port-8081 servers, deployed binary md5 `fd1164669114847bbd7092c1cdc11ff0`, target sha256 `8054bd0d…f0c9`, drafter sha256 `17387242…29bc2` unchanged). The interrupted `AF-q2k-A2` block was re-run cleanly 02:37-02:38 UTC with `smalltalk-llm` stopped and trap-restored (server VmSwap 0, all three units active + HEALTHY afterward). The other paired blocks completed before the outage.

## Method

- Baseline = shipped config at main `6a5b5c1`: 6-patch v1.2.0 binary md5 `fd1164669114847bbd7092c1cdc11ff0`, `KV_TYPE=f16`, target `LFM3-1.7B-QAD-Q4_0-embQ5_K.gguf` (sha256 `8054bd0d…f0c9`), drafter `LFM3-1.7B-DFlash2-Q4_0-headQ4_0.gguf` (sha256 `17387242…29bc2`, 379,404,096 B). CTX 16384, `-fa on -b 1024 -ub 256 -t 6`, `--cache-reuse 256`, `--reasoning-budget 160` + budget message, `--prio 2`, spec flags `-md <drafter> --spec-type draft-dflash2,ngram-mod --spec-draft-n-max 7 --spec-draft-n-min 0 --spec-ngram-mod-n-max 7 --spec-ngram-mod-n-match 8`.
- Battery: frozen `/home/tweedge/bench-v120/ha_real_battery.json` via `bench/profile_battery.sh` (`KV_TYPE=f16`) + `bench/ha_benchmark.py`; 5 reps per fresh-server block for the IQ4_XS confirm (4 interleaved pairs, A1 B1 B3 A3 / A2 B2 B4 A4), 3 reps per block for IQ4_NL (2 pairs), 2 reps per block for Q2_K (2 pairs), 3-rep screen pair; `smalltalk-llm` stopped for every slot and restored in a trap (boot, health, self-test, active+HEALTHY); one heavy job at a time.
- Probes: `/home/tweedge/hill/fast_bench.py`, temp 0, 200 tokens, 2 warmups + 5 reps, fresh server on port 8081 with the stack stopped.
- Candidate construction (all on the Jetson, scratch dir `/home/tweedge/campaign/p207/gguf/`, `llama-quantize` md5 `1221e647b127c7765304dbff3b9a308c` already installed at `/home/tweedge/llama120/build/bin/llama-quantize`; artifacts and hashes in `ha_AF-manifest.json` `candidate_artifacts`):
  - Draft heads: `llama-quantize --allow-requantize --token-embedding-type <TYPE> --max-buffer-size 64 LFM3-1.7B-QAD-Q4_0.gguf <emb> Q4_0 6` on the pinned upstream file (only `token_embd.weight` changes; the control `--token-embedding-type Q4_0` reproduces the shipped head sha256 `5bab61a8…4582` byte-for-byte), then the streamed stdlib splicer (`derive_draft_head_stream2.py`, same format as `deps/derive-draft-head.py` but streaming and with IQ4_XS/Q2_0 block entries) splices `output.weight` onto the official `LFM3-1.7B-DFlash2-Q4_0.gguf`.
  - Draft body: `llama-quantize --allow-requantize --tensor-type selector_predecessor.weight=Q8_0 --tensor-type selector_successor.weight=Q8_0 --tensor-type selector_hidden.weight=Q8_0 --max-buffer-size 64 LFM3-1.7B-DFlash2-Q4_0.gguf Q3KM.gguf Q3_K_M 6` (selector tables kept Q8_0 because they are `ggml_get_rows` lookup tables, body Q3_K/Q4_K), then splice the shipped Q4_0 head.

## Variants screened

### Hot-cache probe (fresh server, 200 tok, temp 0, 5 reps)

The shipped drafter's hot-cache baseline this round was 308.31 ± 0.45 and 309.10 ± 0.57 tok/s (P2-04 archive 308.87 ± 0.63, P2-05 309.58/309.02). The single fixed prompt is ngram-heavy (ngram-mod supplies 138/265 drafts at 6.91 accepted/draft; DFlash2 1.27-1.44 accepted/draft), so a slightly shifted draft distribution can raise draft acceptance and inflate the probe: IQ4_XS and IQ4_NL did exactly that (mean len 2.44 vs 2.31; slot acceptance 0.616 vs 0.604) while taking *longer* per draft call (7.86-8.14 ms vs 7.31-7.40 ms). Q3_K_M body, IQ3_S, and Q2_0 lost on both draft-call time and acceptance. That is why the representative battery, not the probe, is the scoreboard.

### Representative battery

`ha_AF-manifest.json` has every per-pair number (`paired_battery.{iq4_xs,iq4_nl,q2_k}`), per-label summaries with cold/warm/all-five (`labels`), probe stats (`probes`), and per-label acceptance/mean-len/checkpoint-restore lines (`labels.*.log`). No checkpoint restores occurred in any block. Room note: all runs happened on the rebooted or settled box with STT/TTS resident and smalltalk-llm stopped for the slot; the 14-case battery's temperature-0.1 sampling noise (±5-10% on accuracy, ±1-6 tok/s on block means) is far smaller than the candidate losses.

## Why nothing ships

- **Every lower-bit draft candidate lost on the paired representative battery.** The gate requires >= +2.5% paired; the best candidate (Q2_K head) was flat (-0.62% ± 4.39%, weighted +0.01%), and the two probe-promising heads (IQ4_XS, IQ4_NL) were clearly negative (-3.96%, -2.98%).
- **Draft-side quantization is at a local optimum on Orin.** Q4_0 is the fastest few-row/decoder format in llama.cpp's CUDA paths for this drafter; K-quants (Q3_K, Q2_K, IQ3_S) and IQ4_XS/NL are slower per byte or lose draft quality (lower acceptance). P2-04 already got the one remaining draft-side win (the Q4_0 head) and P2-05 closed Q3_K.
- **No provenance or bootstrap work needed** because nothing ships: `serve.sh`, `bootstrap.sh`, `deps/derive-draft-head.py`, `deps/patches/`, docs defaults, and the deployed binary/drafter/target are unchanged.

## Quality and determinism

No candidate cleared the speed gate, so no agent blind judge or deterministic replay was run (per the phase-2 protocol, both are gated on a speed candidate). Accuracy is reported for completeness: baseline 227/260 vs IQ4_XS 234/260 (within the usual ±5-10% wobble), baseline 62/78 vs IQ4_NL 74/78 (3-rep sample), baseline 48/52 vs Q2_K 47/52. Speculative decoding verifies every token against the unchanged target, so a different drafter only changes draft proposals and acceptance, not the target distribution; the measured losses here are step-time, not quality.

## Memory, crash-safety, deployment

- All AF battery blocks: server `VmSwap` 0 kB, `MemAvailable` 1.64-1.82 GB, peak `MemTotal − MemFree − Cached` 5772-5869 MB overall (baseline 5772-5869, candidates 5798-5865). No RAM-changing candidate shipped; no stress re-run needed.
- Deployed stack verified after the Jetson reboot and after the re-run: `/opt/smalltalk/llama.cpp/bin/llama-server` md5 `fd1164669114847bbd7092c1cdc11ff0`, `/var/lib/smalltalk/models/LFM3-1.7B-QAD-Q4_0-embQ5_K.gguf` sha256 `8054bd0d…f0c9`, `/var/lib/smalltalk/models/LFM3-1.7B-DFlash2-Q4_0-headQ4_0.gguf` sha256 `17387242…29bc2`, `/etc/smalltalk/llm.env` `KV_TYPE=f16`. All three services active + HEALTHY, VmSwap 0 for every service, no stray 8080/8081 servers.

## Rejected / not pursued

- **DSpark quant retest (PR #14):** obsolete (DSpark replaced by DFlash2 in experiment 07, and P2-04 added the derived draft head).
- **DFlash2-Q8_0 / Q4_K_M body:** already measured in experiment 07 (Q8_0 within noise at +137 MB, Q4_K_M ~-5%); official Q4_0 body stays.
- **DFlash2 body below Q4_0:** Q3_K_M body (selector Q8_0) probed at -0.8% and rejected; lower bodies (Q2_K/IQ) were not pursued further because every lower-bit head already lost decisively and the draft boundary is bandwidth/acceptance bound, not byte bound.
- **Draft-head Q4_K / Q5_0 / Q3_K:** already rejected in P2-04 (Q4_K equal at 308.23 but larger, Q5_0 295.31) and P2-05 (Q3_K 305.72); this round closes IQ4_XS, IQ4_NL, IQ3_S, Q2_K, Q2_0.
- **Draft KV quantization and draft-side flags:** already rejected in experiment 07 and P2-01 (`-ctkd/-ctvd q8_0/q4_0`, `--spec-draft-n-ubatch`, `p-min`, probabilistic, n_max/ngram sweeps); none interact with lower-bit draft weights.

## Shipping changes and provenance

None. `deps/patches/` (6 patches), `deps/build-llamacpp.sh`, `serve.sh`, `bootstrap.sh`, `deps/derive-draft-head.py`, docs defaults and the deployed binary (`/opt/smalltalk/llama.cpp/bin/llama-server`, md5 `fd1164669114847bbd7092c1cdc11ff0`) are unchanged. The Jetson's scratch candidate GGUFs remain in `/home/tweedge/campaign/p207/gguf/` (not shipped).

## Archive

`bench/results/ha_AF-*`: `ha_AF-pair-{A1..A4,B1..B4}` (four interleaved 5-rep IQ4_XS block pairs + mem), `ha_AF-nl-{A1,B1,A2,B2}` (two 3-rep IQ4_NL pairs), `ha_AF-q2k-{A1,B1,A2,B2}` (two 2-rep Q2_K pairs), `ha_AF-screen-{A1,BIXS}` (3-rep screen pair), `ha_AF-probes/` (hot-cache probe outputs, server logs, spec stats and parse summaries for all nine probe labels plus `probe-results.txt`), `ha_AF-manifest.json`, `ha_AF-report.md`. Scratch scripts and candidate GGUFs live in `/home/tweedge/campaign/p207/` on the Jetson (`probe_draft.sh`, `slot107.sh`, `pair_af.sh`, `pairstats_af.py`, `derive_draft_head_stream*.py`, `gguf/`).

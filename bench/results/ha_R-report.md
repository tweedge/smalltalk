# Prefill / TTFT sweep (2026-12-23, experiment 02)

Goal: reduce prefill/TTFT on the real Home Assistant path with quality-neutral llama-server configuration/args only (no kernel patches). No candidate cleared the merge gate; `serve.sh` is unchanged and the shipped defaults stay `N_BATCH=1024`, `UBATCH=256`, `CACHE_REUSE=256`, ctx checkpoints enabled at the default min spacing.

Everything below ran on jetson-voice.lan with STT/TTS resident and `smalltalk-llm` stopped, using `/opt/smalltalk/llama.cpp/bin/llama-server` (v1.2.0 + the 3 local patches, md5 `aa441d9c7aefb12ea94b386a53232221`) and the representative battery (`bench/ha_real_battery.json`) via `bench/profile_battery.sh` + `bench/ha_benchmark.py`, plus the shipped spec flags (`draft-dspark,ngram-mod`, n_max 3, n_min 0, ngram n_max 3, n_match 8). Raw results and the full per-label table are in `bench/results/ha_R-*`, `mem_R-*.json`, and `ha_R-manifest.json`; the per-label summary below is the source for the numbers in `docs/PERFORMANCE.md`.

## TL;DR

- **Batch/ubatch tuning does not help prefill.** The cold 3.6k-token prefix prefill is ~2.25 s at ~1620 tok/s for every ubatch from 128 through 512 and for both `-b 1024` and `-b 2048`; larger ubatch only grows the CUDA compute buffer (5.9-6.0 GB peak at `-ub 512`, 6.6 GB at `-ub 1024`) and does not raise prefill throughput. The small differences in warm TTFT seen with larger ubatch are an artifact: a larger ubatch crosses the last-user-message break point later, so the first checkpoint lands later and the next request reuses fewer tokens.
- **`--cache-reuse` is inert on LFM3** (llama.cpp logs `cache_reuse is not supported by this context, it will be disabled`): 0, 64, 256 and 1024 are all indistinguishable (cold ~2.26-2.29 s, warm ~1090 tok/s).
- **`--checkpoint-min-step 0` gives a reproducible -7% warm TTFT (0.215 -> 0.200 s, warm prompt tokens 2516 -> 2082) on the frozen battery**, but it is an artifact of the battery's user-first cases: they plant a checkpoint at the system+tools boundary, which subsequent assistant-context cases can reuse. Real HA traffic (system + assistant-contextual timestamp + user) sees zero benefit in a fresh-conversation benchmark (prompt_n 260, TTFT 0.261 vs 0.262 s), deterministic outputs diverge on restored checkpoints, and pooled accuracy over 55 reps was 88.3% vs 89.5% for baseline. It is not shipped.
- **`--swa-full`** lets the server reuse chunks with KV shifting and cuts the one multi-turn reuse case, but costs ~200 MB (peak 5924 MB), does not reduce the cold prefill, and the warm TTFT on the battery is within noise; not shipped.
- **Slot save/restore does work** (46-51 MB file, save ~70-150 ms, restore ~60-100 ms, cold 2.29 s -> same-prompt TTFT 0.126 s) but restoring a stale slot for a changed prompt (new date/time in the contextual message) still re-prefills 260 tokens (TTFT 0.364 s), and the restored checkpoint path alters deterministic outputs; not shipped.
- **F16 KV** is slightly faster on the cold prefix (2.20 s, 1660 tok/s vs 2.25 s/1625 tok/s) but doubles KV memory with no warm-path benefit in the battery; q8_0 stays.
- **Threads** (`-t 4/8`, `-tb 1/2/4`), `--poll 0`, `--cache-ram 0`, `--no-cache-idle-slots`, and smaller batches are flat or worse.

## Representative battery numbers

Baseline is 12 independent 5-rep blocks (9 screening blocks `R-base-a..i`, the `R-final-base` checkout, and the 2 interleaved `R-dec-base-*` blocks) = 60 reps; cms0 is 11 blocks (9 `R-cms0-*` + 2 interleaved `R-dec-cms0-*`) = 55 reps. Mean ± stdev are across reps; accuracy is pooled scored cases (13 per rep, timing-only cases excluded).

| config | reps | tok/s | total s | pooled acc | mean TTFT s | warm TTFT s | cold TTFT s | warm prompt tokens | peak MB | VmSwap kB |
|---|---|---|---|---|---|---|---|---|---|---|
| shipped baseline | 60 | 72.8 ± 5.6 | 42.1 ± 3.7 | 89.5% (698/780) | 0.2445 | 0.2154 ± 0.0117 | 2.280 ± 0.017 | 2516 | 5633-5727 | 0 |
| `--checkpoint-min-step 0` | 55 | 73.8 ± 5.9 | 41.9 ± 4.2 | 88.3% (631/715) | 0.2296 | 0.2001 ± 0.0081 | 2.278 ± 0.013 | 2082 | 5636-5737 | 0 |
| `--checkpoint-min-step 0 --ctx-checkpoints 8` | 10 | 73.3 ± 6.2 | 41.9 ± 3.6 | 86.9% (113/130) | 0.2316 | 0.2019 ± 0.0087 | 2.296 ± 0.018 | 2082 | 5628-5683 | 0 |
| `--checkpoint-min-step 0 --ctx-checkpoints 4` | 5 | 72.8 ± 7.0 | 48.4 ± 3.8 | 89.2% (58/65) | 0.6872 | 0.6644 | 2.286 | 13210 | 5638 | 0 |
| `UBATCH=128` + cms0 | 5 | 73.7 ± 6.2 | 41.2 ± 4.2 | 87.7% (57/65) | 0.2316 | 0.2002 | 2.423 | 2004 | 5551 | 0 |
| `--swa-full` | 6 | 72.3 ± 7.0 | 41.9 ± 5.1 | 88.5% (69/78) | 0.2635 | 0.2182 | 2.298 | 2095 | 5873-5924 | 0 |
| `--swa-full --checkpoint-min-step 0` | 5 | 71.8 ± 6.0 | 42.5 ± 5.5 | 90.8% (59/65) | 0.2338 | 0.2071 | 2.316 | 1744 | 5940 | 0 |
| `KV_TYPE=f16` | 1 | 65.1 | 48.0 | 84.6% (11/13) | 0.377 | 0.2352 | 2.226 | 2823 | 5778 | 0 |

The `cms0` accuracy difference on the interleaved decisive pair (10 reps each, identical environment) is within the ±5-10% case wobble: 89.2% (116/130) vs 88.5% (115/130); pooled across all blocks it is 88.3% vs 89.5%, driven by `temperature_weather_call` (23/55 vs 36/60) and `timer_start_call` (49/55 vs 57/60).

## Screening labels (1 rep unless noted)

Full per-label metadata, per-rep files and memory samples are in `ha_R-manifest.json`. `cold` is the first 3649-token prefill from the server log (ms / tok/s); `warm` is the weighted prompt-eval tok/s across the battery's warm cases (the 1-rep numbers carry the usual +-single-digit spread).

| label | config | tok/s | total s | acc | mean TTFT | cold prefill | warm prefill | peak MB |
|---|---|---|---|---|---|---|---|---|
| `R-s1-1024-512` | `-ub 512` | 64.1 | 50.2 | 84.6% | 0.392 | 2252 ms / 1620 | 1174 tok/s | 5968 |
| `R-s1-2048-512` | `-b 2048 -ub 512` | 63.2 | 49.9 | 92.3% | 0.392 | 2215 ms / 1648 | 1173 tok/s | 6085 |
| `R-s1-1024-1024` | `-ub 1024` | 63.0 | 52.8 | 92.3% | 0.532 | 2325 ms / 1570 | 1320 tok/s | 6555 |
| `R-s1-2048-1024` | `-b 2048 -ub 1024` | 62.2 | 51.5 | 100.0% | 0.527 | 2281 ms / 1600 | 1338 tok/s | 6560 |
| `R-s1-1024-128` | `-ub 128` | 63.4 | 49.6 | 76.9% | 0.372 | 2391 ms / 1526 | 950 tok/s | 5566 |
| `R-s1-1024-64` | `-ub 64` | 63.5 | 64.3 | 76.9% | 1.338 | 2874 ms / 1270 | 798 tok/s | 5527 |
| `R-s1-512-256` | `-b 512` | 65.8 | 45.7 | 76.9% | 0.384 | 2272 ms / 1606 | 1096 tok/s | 5666 |
| `R-s2-2048-256` | `-b 2048` | 64.3 | 47.3 | 92.3% | 0.381 | 2253 ms / 1633 | 1106 tok/s | 5716 |
| `R-s4-ub160` | `-ub 160` | 65.2 | 48.3 | 92.3% | 0.394 | 2552 ms / 1430 | 953 tok/s | 5612 |
| `R-s4-ub192` | `-ub 192` | 63.9 | 49.7 | 100.0% | 0.391 | 2422 ms / 1507 | 994 tok/s | 5611 |
| `R-s1-creuse1024` | `--cache-reuse 1024` | 64.1 | 47.6 | 84.6% | 0.387 | 2263 ms / 1613 | 1080 tok/s | 5678 |
| `R-s3-creuse0` | `--cache-reuse 0` | 63.6 | 49.9 | 84.6% | 0.385 | 2264 ms / 1612 | 1092 tok/s | 5713 |
| `R-s1-t4` | `THREADS=4` | 64.4 | 50.1 | 84.6% | 0.382 | 2234 ms / 1634 | 1096 tok/s | 5714 |
| `R-s1-t8` | `THREADS=8` | 64.3 | 45.8 | 92.3% | 0.383 | 2238 ms / 1631 | 1091 tok/s | 5762 |
| `R-s7-tb1` | `-tb 1` | 64.1 | 48.9 | 76.9% | 0.385 | 2262 ms / 1614 | 1094 tok/s | 5649 |
| `R-s7-tb2` | `-tb 2` | 62.8 | 49.8 | 84.6% | 0.385 | 2243 ms / 1627 | 1079 tok/s | 5638 |
| `R-s7-tb12` | `-tb 4` | 64.0 | 47.7 | 84.6% | 0.383 | 2230 ms / 1636 | 1087 tok/s | 5644 |
| `R-s1-poll0` | `--poll 0` | 64.4 | 47.2 | 92.3% | 0.381 | 2240 ms / 1629 | 1099 tok/s | 5772 |
| `R-s2-cram0` | `--cache-ram 0` | 64.4 | 46.8 | 84.6% | 0.378 | 2234 ms / 1633 | 1106 tok/s | 5681 |
| `R-s2-noidle` | `--no-cache-idle-slots` | 64.2 | 49.4 | 84.6% | 0.386 | 2259 ms / 1616 | 1086 tok/s | 5683 |
| `R-s2-ctxcp0` | `--ctx-checkpoints 0` | 64.4 | 73.5 | 84.6% | 2.233 | 2198 ms / 1661 | none (no reuse) | 5675 |
| `R-s3-kvf16` | `KV_TYPE=f16` | 65.1 | 48.0 | 84.6% | 0.377 | 2198 ms / 1660 | 1117 tok/s | 5778 |
| `R-s3-faoff` | `-fa off` | - | - | - | - | server exits at load (dflash requires ctx_other) | - | - |
| `R-s5-swafull-cr64` | `--swa-full --cache-reuse 64` | 63.8 | 49.2 | 92.3% | 0.375 | 2260 ms / 1615 | 965 tok/s | 5881 |
| `R-s5-swafull-cr32` | `--swa-full --cache-reuse 32` | 63.3 | 50.0 | 76.9% | 0.394 | 2265 ms / 1611 | 879 tok/s | 5871 |
| `R-s5-ub128-swafull` | `--swa-full -ub 128` | 62.8 | 49.3 | 76.9% | 0.371 | 2409 ms / 1515 | 830 tok/s | 5766 |
| `R-s6-ub384-cms0` | `-ub 384` + cms0 (2 reps) | 68.0 | 45.8 | 100.0% | 0.284 | 2238 ms / 1630 | 989 tok/s | 5867 |
| `R-s6-ub512-cms0` | `-ub 512` + cms0 (2 reps) | 67.4 | 46.4 | 88.5% | 0.288 | 2236 ms / 1632 | 1022 tok/s | 5962 |
| `R-s8-ms64` | `--checkpoint-min-step 64` (2 reps) | 66.9 | 45.8 | 88.5% | 0.282 | 2247 ms / 1624 | 952 tok/s | 5681 |
| `R-s8-ms128` | `--checkpoint-min-step 128` (2 reps) | 66.8 | 45.4 | 88.5% | 0.293 | 2260 ms / 1615 | 1010 tok/s | 5679 |
| `R-s3-swafull` (in 6-rep total above) | `--swa-full` | 64.2 | 48.5 | 92.3% | 0.374 | 2267 ms / 1610 | 974 tok/s | 5873 |
| `R-swafull-b` (in 6-rep total above) | `--swa-full` | 73.9 | 40.5 | 87.7% | 0.241 | 2271 ms / 1607 | 906 tok/s | 5924 |

Note the 1-rep screens run on an otherwise idle slot, so their mean TTFT is dominated by whether rep 1 is cold (-0.38 s) vs reps 2+ warm (-0.21 s); compare per-case warm TTFT and server-log prompt-eval tok/s, not the rep-1 mean, for those.

## Why checkpoint-min-step 0 moves the battery but not real HA

On LFM3 the context has no KV shifting (`cache_reuse is not supported`), and the recurrent short-conv state means older positions cannot be rolled back beyond `n_rs_seq=3`. llama-server's fallback is context checkpoints: when a prompt is evaluated, it snapshots the full state (3.44 MiB per checkpoint on target) at the last user message, then at `4 + n_ubatch` and `4` tokens before the prompt end, spaced at least `--checkpoint-min-step` (default 8192) apart, and restores the newest usable checkpoint on the next prompt with a shared prefix.

The battery's cases are mostly `assistant` (contextual timestamp) -> `user` conversations, so the system+tools prefix ends at a contextual assistant message, not at a user message. With the default min step only the end-of-prompt checkpoints are created; the baseline reuses ~3570-3646 tokens from the *previous full prompt* but still re-prefills 100-600 tokens on each warm request (the shared 3571-token prefix minus where the previous prompt diverged). With `--checkpoint-min-step 0` the `is_user_start` break at the last user message fires for user-first cases, planting a checkpoint at the boundary, and later cases resume from that boundary: warm prompt tokens per rep fall from 2516 to 2082 and warm TTFT from 0.215 to 0.200 s. At the default 8192 spacing, only the end-of-prompt checkpoints exist, so `R-dbg*` logs show the baseline differs from cms0 by which checkpoints get created (`-lv 4` logs, not committed).

But real HA traffic is a fresh conversation each turn: `system` (static tools) -> `assistant` (contextual message carrying the current date/time) -> `user` (utterance). A targeted benchmark replaying exactly that shape (`timestamp_bench.py`, 6 fresh conversations with a changing timestamp per turn, warm server) showed prompt_n 260 and TTFT 0.261 s for base, cms0, `--swa-full`, and `--swa-full --cache-reuse 16` alike: the first differing token is inside the contextual assistant message, so no user-start checkpoint can prefix the new prompt either. A user-first conversation seed followed by timestamped conversations behaves the same for base and cms0 (prompt_n 79, TTFT ~0.165 s). The battery improvement is therefore specific to the battery's stale timestamp cases and does not translate to the real HA fresh-conversation path.

Deterministic replay (temperature 0, fixed seed, 14 cases in sequence) shows base is deterministic run-to-run, while cms0 diverges from base on 6 of 14 cases (`forecast_followup_call`, `forecast_followup_answer`, `timer_capability_answer`, `timer_start_call`, `timer_status_call`, `timer_status_answer`) even when the first token logprob is identical within 0.1-0.2 nats. The restored checkpoint changes later-token trajectories slightly (KV/state rounding vs full recompute); combined with the lower pooled accuracy and the real-HA null effect, cms0 is rejected. `--ctx-checkpoints 4` also breaks reuse, as all checkpoints get evicted before a later case needs one (warm prompt tokens 13,210, total 48.4 s).

## Slot save/restore and persistent cache check

`/slots/0?action=save` / `restore` with `--slot-save-path` writes the full sequence state (46-51 MB for ~3.7k tokens: target KV + 3-4 checkpoints + draft state) in ~70-150 ms and restores it in ~60-100 ms. On a fresh server after a cold run, restoring a slot for the same prompt cuts TTFT from 2.29 s to 0.126 s (4 prompt tokens). However:

- The saved slot includes the exact token sequence; for a new user turn with a changed contextual timestamp, the common prefix is only ~3390 or ~3570 tokens, so the server re-prefills 260+ tokens anyway (TTFT 0.364 s) and still pays the restore wall time.
- Restoring a slot and issuing the same request did not consistently reproduce fresh-server deterministic output (one 192-token replay diverged on case 0, a shorter 64-token replay matched, case 2 matched); restores on a changed prefix behave like checkpoint restores, which diverge in deterministic replay.
- Keeping it fresh across real HA turns would need a host-side hook to POST `/slots/0?action=save` after every request and `/restore` at service start, plus a directory in `/var/lib/smalltalk` — significant new moving parts and state-freshness risk for a one-time 2.3 s cold-start saving, with no warm-path gain. Not shipped.

`--slot-save-path` already exists as an optional env (`SLOT_SAVE_PATH`) in `serve.sh`; no change was made to it.

## Caveats

- These measurements ran over a long session; the TTS service was OOM-killed a few times when a test server on 8081 and the primary stack overlapped (when the host ran out of RAM the kernel picked the TTS python process). systemd restarted it each time; the final state was all three services active with self-tests passing. Benchmark slot memory samples match the historical 5.6-5.7 GB peak with VmSwap 0; re-check the host if you rerun the slot save/restore checks, which temporarily allocate ~50 MB state files.
- The screen labels are 1-rep and only comparable within the same sweep; the baseline and cms0 repeated blocks above are the statistical evidence.
- Accuracy in the representative battery has ±5-10% rep-to-rep wobble; the recurring failures are model behavior, not regressions from these flags.

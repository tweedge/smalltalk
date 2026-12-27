# Phase-2 P2-06: DFlash2 tree verification prototype (2026-12-27)

Goal: prototype exact tree drafting + verification for the shipped LFM3-1.7B stack (llama.cpp v1.2.0 + 6 patches, `KV_TYPE=f16`, derived Q4_0-head DFlash2-Q4_0, Q5_K-embedding target) and decide whether a tree verifier clears the phase-2 **>= +2.5%** paired representative-battery gate with quality preserved and a maintainable patch. Liquid's own runtime drafts a 15-node best-first tree and reports ~5-6 accepted tokens/step versus llama.cpp's chain mean length ~3.3-3.5.

**Outcome: tree verification works end to end and raises accepted tokens/step (paired-battery mean len chain 3.25 -> tree7 3.65, +12.4%; single-rep screen 3.27 -> 3.59, +9.8%), but does not clear the gate on Orin: paired representative battery is +0.56% mean / +1.53% weighted (per-rep paired +0.71% ± 4.46%, six pairs; below the >= +2.5% gate), and the 15-node tree (block 16) is 12.5% slower on the DFlash2-only probe. Nothing ships: no patch, no config, no deploy.** The prototype is archived as `bench/results/ha_AD-tree-verify-prototype.patch` (25 files, 1492 lines; applies cleanly to the 6-patch baseline) with the design, measurements, and follow-ups below. `/home/tweedge/llama120` was restored to the clean 6-patch baseline; the deployed binary is unchanged (`fd1164669114847bbd7092c1cdc11ff0`).

## TL;DR

- **Prototype scope (verified correct):** minimal tree support directly in v1.2.0 for LFM3 hybrid-iSWA + DFlash2. `llama_batch_ext_set_parent` / `llama_tree_batch`; tree validation, logical-depth RoPE positions and ancestor/SWA mask in the KV cache; LFM3 short-conv tree path (per-node windows from `ggml_get_rows` over the committed history + node `bx` rows, per-node snapshot store into the existing recurrent snapshot planes) and a hybrid-iSWA `commit_tree` that removes non-ancestor cells, relabels ancestor cells to `root+depth`, commits the recurrent snapshot and the `rs_idx`; DFlash2 best-first tree proposal over the selector lattice with per-position top-k coverage (`cm[k] = log(top-k mass)` computed in the selector graph, gated by a new `dflash2_tree` context flag so chain mode pays nothing), `--spec-draft-tree-nodes`; host-side exact tree verification (`common_sampler_sample_and_accept_n_tree`: sample at the current node, follow a matching child, stop on miss/EOG, bonus sampled at the last matched node row); server commits the accepted path and re-injects the accepted target features into the draft context.
- **Correctness:** a standalone harness (`tree_test` in `ha_AD-tools/`) decodes a 7-node branched tree (prefix lengths 20/300/700) and compares every node's logits against a fresh sequential decode of its root-to-node path: all argmaxes match; relative max logit difference 1.2-1.8e-2 equals the linear-batch-vs-single-row noise floor (1.4e-2). Post-commit single-token decode and a second round after commit match the sequential reference at the committed position. Commit path, recurrent snapshot commit and tree re-entry verified. Deterministic temp-0 battery: 5/14 cases byte-identical to chain, 9/14 differ (different batch shapes/numerics plus accepted-path differences); rule accuracy in the paired battery 67/78 (85.9%) chain vs 69/78 (88.5%) tree7 (within noise; no quality judge run because speed does not clear the gate).
- **DFlash2-only probe (warm deterministic, temp 0, 200 tokens, 3 reps):** chain7 95.85 ± 0.42 tok/s (acceptance 0.190, mean len 2.33); tree7 98.63 ± 0.55 (+2.90%, acceptance 0.236, mean len 2.62, acc/pos (0.711, 0.434, 0.237, 0.118, 0.053, 0.039, 0.026)); tree15 83.82 ± 0.06 (-12.5%, acceptance 0.134, mean len 2.93 with positions 8-15 all ~0.015 — the extra lattice depth is low-probability and 16-column verify + block-16 draft cost far more than it accepts).
- **Representative battery, paired chain vs tree7 (interleaved ABBA, 3 reps per fresh-server block, 4 blocks):** pooled 127.62 ± 12.74 -> 128.33 ± 11.89 tok/s (**+0.56% pooled**, per-rep paired +0.71% ± 4.46%, six pairs: +1.59, +5.69, -6.38, +2.07, -2.65, +3.95); weighted tokens/s 119.4 -> 121.3 (**+1.53%**); total battery time 26.57 -> 26.20 s (-1.38%); TTFT 0.255 -> 0.256 s; accuracy 67/78 (85.9%) chain vs 69/78 (88.5%) tree7 across the blocks (13 scored cases per rep, excluding the timing-only case); peak 5822-5826 -> 5949-5952 MB (+~125 MB, VmSwap 0). Acceptance improved (0.279 -> 0.343, mean len 3.25 -> 3.65) but the tree verify step costs more per token: target eval 27024 ms/8984 tok = 3.008 ms/tok chain vs 28810 ms/9167 tok = 3.143 ms/tok tree (+4.5%) in the single-rep screen, consistent with the verify microbench (8-column linear 18.07-18.09 ms vs 8-column tree chain/star 18.2-19.6 ms at 2048 prefill, and 15-column linear 23.4-23.7 ms vs tree 23.9 ms). Net gain is below the gate.
- **Why the tree does not pay off on Orin:** the verify GEMMs are bandwidth-bound and 8 columns is already near the minimum-cost batch; LightTree/tree wins on GPU engines where 16 verify columns cost nearly the same as 8, and Liquid's 5-6 accepted tokens/step comes from a full 15-node depth-15 tree. Here a depth-7/8-column 7-node tree buys +0.4 accepted tokens/step (+10%) at ~+5-10% verify-step cost; a 15-node block-16 tree costs +30% verify time (23.3 ms vs 18 ms) and doubles the draft block (~+3 ms), while the extra depth accepts ~0.015 per position — a net loss. ngram-mod also runs first on the templated battery traffic, so tree drafting only applies to the non-ngram fraction.
- **Follow-up if tree verification is revisited:** (1) keep the draft block at 8 (depth 7) and build a 15-node *wide* tree over depth ≤ 7 (the prototype forces block = max(n_max, tree_nodes)+1 = 16 for tree_nodes 15; a wide 15-node depth-7 tree was not tested and would avoid the 16-column verify cost while raising accepted tokens per step); (2) make the tree verify step cost closer to linear by avoiding the per-layer short-conv gather/permute (`ggml_get_rows` over 13 layers × 8 nodes × 7×2048) and the disabled mask row-reuse (`seq_srct`) for tree rows, e.g. a depth-grouped mask or a dedicated tree short-conv kernel; (3) only worth another multi-day round if a 15-node depth-7 tree can reach >+2.5% paired on the representative battery; otherwise the shipped chain remains the Orin optimum.

## Method

- Baseline: shipped configuration at `00b86b2` (P2-04 merged): 6-patch v1.2.0 binary md5 `fd1164669114847bbd7092c1cdc11ff0`, `KV_TYPE=f16`, derived `LFM3-1.7B-DFlash2-Q4_0-headQ4_0.gguf` (sha256 17387242…29bc2), target `LFM3-1.7B-QAD-Q4_0-embQ5_K.gguf` (sha256 8054bd0d…f0c9), CTX 16384, `-fa on -b 1024 -ub 256 -t 6`, `--cache-reuse 256`, `--reasoning-budget 160` + budget message, `--prio 2`, spec flags `-md <drafter> --spec-type draft-dflash2,ngram-mod --spec-draft-n-max 7 --spec-draft-n-min 0 --spec-ngram-mod-n-max 7 --spec-ngram-mod-n-match 8`.
- Prototype binary: `/home/tweedge/llama120/build/bin/llama-server` built incrementally from the 6-patch source with `bench/results/ha_AD-tree-verify-prototype.patch` applied (v1.2.0 + 6 patches + tree patch, md5 not shipped); `--spec-draft-tree-nodes N` enables the tree (7 = 8 verify rows / block 8; 15 = block 16). Chain baseline runs in the same binary with the knob absent (`n_rs_seq` still 7, graph unchanged) or with the baseline 6-patch binary (same numbers within noise; the tree patch only adds code behind the new flag and the `dflash2_tree` context flag).
- Microbenchmark: `tree_bench` (in `ha_AD-tools/`) decodes linear vs tree batches at 2048 prefill, 40 batches × 3 reps, with commit path; verifies cost per verify step and graph reuse (`reused`, `reallocs` all 0).
- DFlash2-only probe: `/home/tweedge/hill/fast_bench.py` with a non-templated prompt ("Write a short paragraph about the history of home automation."), temp 0, 200 tokens, 2 warmups + 3 reps, fresh server on port 8081 with `smalltalk-llm` stopped and restored in a trap (`df2_probe.sh`, `--spec-type draft-dflash2` only so ngram-mod does not mask the tree effect).
- Representative battery: frozen `/home/tweedge/bench-v120/ha_real_battery.json` via `bench/profile_battery.sh` (`KV_TYPE=f16`) + `bench/ha_benchmark.py`; 3 reps per fresh-server block, interleaved ABBA (`AD-AB-A1`, `AD-AB-B1`, `AD-AB-B2`, `AD-AB-A2`, all with the same tree-capable binary and shipped flags); `smalltalk-llm` stopped for every slot and restored in a trap; one heavy job at a time. Early single-rep pairs (`AD-pair-*`) ran before the coverage flag gating made chain pay the selector softmax and are kept only as provenance; the gated ABBA blocks are the clean comparison.
- Determinism: `/home/tweedge/campaign/det_battery.py` (temp 0, seed 42, 14 cases) base vs tree7; correctness harness `tree_test` (C++ against `libllama.a`, sequential reference decode per node path, commit + second-round check, prefixes 20/300/700).
- Memory/swap: battery harness `MemTotal - MemFree - Cached` peak + server `VmSwap`; service `VmSwap` checked after restore.

## Results

### DFlash2-only warm probe (draft-dflash2, temp 0, 200 tokens, 3 reps)

| config | mean ± sd tok/s | Δ vs chain7 | acceptance | mean len |
|---|---:|---:|---:|---:|
| chain7 (shipped chain, 8 rows) | 95.85 ± 0.42 | — | 0.190 | 2.33 |
| tree7 (7 nodes, block 8, 8 verify rows) | 98.63 ± 0.55 | **+2.90%** | 0.236 | 2.62 |
| tree15 (15 nodes, block 16, 16 verify rows) | 83.82 ± 0.06 | **-12.5%** | 0.134 | 2.93 |

tree7 acc/pos = (0.711, 0.434, 0.237, 0.118, 0.053, 0.039, 0.026); tree15 adds positions 8-15 at ~0.015 each (nearly no acceptance beyond depth 7).

### Representative battery: paired chain vs tree7 (interleaved ABBA, 3 reps/block)

| block | chain tok/s | tree7 tok/s | Δ tok/s | chain total s | tree7 total s | chain weighted | tree7 weighted |
|---|---:|---:|---:|---:|---:|---:|---:|
| A1 / B1 | A1 126.47 ± 13.05 | B1 126.50 ± 9.91 | +0.03% | 26.87 | 26.20 | 118.6 | 121.0 |
| B2 / A2 | A2 128.77 ± 15.22 | B2 130.17 ± 15.65 | +1.08% | 26.27 | 26.20 | 120.3 | 121.5 |
| **pooled (n=6)** | **127.62 ± 12.74** | **128.33 ± 11.89** | **+0.56% pooled; +0.71% ± 4.46% paired** | **26.57** | **26.20** | **119.4** | **121.3 (+1.53%)** |

Per-rep paired deltas: +1.59, +5.69, -6.38, +2.07, -2.65, +3.95 (%). Accuracy 67/78 (85.9%) chain vs 69/78 (88.5%) tree7 (per-case wobble identical to earlier experiments); TTFT 0.255 -> 0.256 s; peak 5822-5826 -> 5949-5952 MB (+~125 MB, from the larger tree verify graph/tree buffers), VmSwap 0 both.

Acceptance and eval accounting from the server logs (sum over the 3 reps of each block):

| block | acceptance (print_timing) | mean len | eval rows | eval time ms | ms/token |
|---|---:|---:|---:|---:|---:|
| AD-AB-A1 | 0.275 | 3.213 | 19609 | 79252 | 4.04 (incl. all decode rows) |
| AD-AB-A2 | 0.283 | 3.279 | 19531 | 77469 | 3.97 |
| AD-AB-B1 | 0.345 | 3.630 | 19601 | 77230 | 3.94 |
| AD-AB-B2 | 0.341 | 3.666 | 19565 | 77229 | 3.95 |

(The log `draft acceptance` line divides accepted by generated draft tokens including all 7 tree rows per step; the `statistics` line prints the per-position acceptance used above. `mean len` is the per-task mean of `accepted/total + 1`.)

Single-rep screens (`AD-base7-a` chain 117.0 tok/s total 27.2 s acc 100%; `AD-tree7-a` tree7 115.1 tok/s total 29.0 s acc 84.6% with 2 forecast tool-case failures) show the same sign and the same ~+125 MB memory delta.

### Verify-step microbench (2048 prefill, 40 batches × 3 reps)

| batch | ms/decode (median) | graph reuse |
|---|---:|---:|
| 8 rows linear | 18.09 | 121, 0 reallocs |
| 8 rows tree (chain parents, 7 depth) | 18.23-20.97 (noisy) | 121, 0 reallocs |
| 8 rows tree (star parents) | 19.18-19.58 | 124, 0 reallocs |
| 15 rows linear | 23.71 | 117, 0 reallocs |
| 15 rows tree (chain parents) | 23.92 | 117, 0 reallocs |
| 15 rows tree (star parents) | 26.20 | 123, 1 same-size realloc |

The 7-node tree at 8 columns costs ~0.2-1.5 ms more than 8-row linear; the 15-row tree costs ~+5.4 ms over 8 rows (+30%) before the larger draft block.

### Tree decode correctness (`tree_test`, LFM3-7B target, f16 KV, n_rs_seq 7)

| prefix | worst node rel max logit diff | argmax mismatches | post-commit diff | second round diff |
|---:|---:|---:|---:|---:|
| 20 | 1.74e-2 | 0/8 | 1.32e-2 | 1.51e-2 |
| 300 | 1.64e-2 | 0/8 | 1.33e-2 | 1.51e-2 |
| 700 | 1.80e-2 | 0/8 | 1.24e-2 | 1.51e-2 |

Linear-batch-vs-single-row noise floor: 1.40-1.79e-2 relative max logit difference. Both prefix < SWA window (20/300) and prefix > SWA (700) paths match; the tree mask uses logical depth for RoPE and SWA.

### Determinism (temp-0 real battery, 14 cases, base vs tree7)

5/14 cases byte-identical (all text, reasoning, tool calls); 9/14 differ, e.g. `meaning_of_life_answer` (392 vs 352 text chars), `temperature_retry_timing` (150 vs 151), `temperature_weather_call` (call area `Outbuilding` vs domain `weather`), `timer_start_call` (call vs no call). Differences come from batch-shape numerics and changed accepted paths, not from a distribution change in the verifier (the tree verifier is exact for the target: each node row has the same target distribution as sequential decode along its path, so sampling is distribution-preserving; divergence is the usual temp-0 batching sensitivity). No quality judge was run because the speed gate was not cleared.

## Design summary (prototype patch)

25 files, 1492 lines (`bench/results/ha_AD-tree-verify-prototype.patch`):

- `include/llama.h`, `src/llama-batch.{h,cpp}`, `src/llama-context.{h,cpp}`: `llama_batch_ext_set_parent`, `llama_tree_batch` (root, parent[], depth[], ancestors bitmask, `max_nodes=32`), `ubatch.tree`; `decode()` validates single-sequence tree batches (positions consecutive from `root = pos_max+1`, parent < row, all rows output, tree nodes ≤ `n_rs_seq`), passes tree data through ubatches; `llama_memory_seq_commit_path(ctx, seq, pos_next, leaf)` and `pending_tree` guard.
- `src/llama-kv-cache.{h,cpp}`, `src/llama-kv-cells.h`: tree-aware attention mask (ancestor filter, logical depth for causality/SWA/alibi) and `commit_tree()` (removes non-ancestor cells, `pos_relabel` ancestor cells to `root + depth`); `llama_kv_cache_iswa` commits both base and SWA caches.
- `src/llama-memory-hybrid-iswa.{h,cpp}`: `commit_tree()` commits KV base+SWA, validates the recurrent cell position/seq, sets `rs_idx = n_nodes-1-accepted`, moves `cell.pos` to the leaf depth and clears `rs_max`.
- `src/llama-graph.{h,cpp}`, `src/models/lfm-base.cpp`: logical-depth `inp_pos`; tree short-conv windows via `ggml_get_rows` over the combined history+batch rows, per-node snapshot planes (`tree_snapshot_rows`) written with one `ggml_set_rows`, tree inputs only allocated when `ubatch.tree`; graph reuse includes `bool(ubatch.tree)`.
- `src/models/dflash2.cpp`, `src/llama-cparams.h`, `src/llama-context.{h,cpp}`: selector emits per-position top-k coverage `log(sum top-k probs)` when `cparams.dflash2_tree` is set via `llama_set_dflash2_tree` (chain unchanged; shape key included in graph reuse).
- `common/speculative.{h,cpp}`, `common/sampling.{h,cpp}`, `common/arg.cpp`, `common/common.{h,cpp}`, `tools/server/server-context.cpp`: `--spec-draft-tree-nodes`; DFlash2 best-first tree proposal over the lattice (priority queue, score = parent + transition log-prob + coverage) producing `dp.parents`; `common_sampler_sample_and_accept_n_tree` exact greedy match walk; `commit_tree` draft-context re-injection of the accepted target features; server batch parents, whole-tree verification batch isolation (`min_batch`), accepted-path compaction for token probs, and commit instead of `seq_rm`; tree disabled unless LFM3 + single slot + greedy + `n_rs_seq >= nodes`.
- `src/llama-arch.{h,cpp}`: `llm_arch_supports_tree_decode` (LFM3).

## Rejected / not pursued

- **15-node tree at block 16** (probe -12.5%): verify 16 columns +30% and block-16 draft pass; depth >8 acceptance ~0.015/position.
- **7-node tree at block 8** (paired battery +0.56% / weighted +1.53%): below the >= +2.5% gate; verify step ~10% costlier per token than linear at equal rows (tree short-conv gather/permute, no mask row-reuse, extra graph nodes).
- **Wide 15-node depth-7 tree (block 8)**: not implemented/tested — the prototype raises the draft block to `tree_nodes+1`; this is the most promising follow-up (15 nodes over 7 positions avoids the 16-column verify cost while keeping acceptance depth). Also a tree-aware short-conv kernel and depth-grouped mask row reuse would cut the remaining verify overhead.
- **Whole-tree speculative rejection sampling / hedging**: not needed for the shipped greedy draft + match verify; would be required for probabilistic drafting and is out of scope.

## Shipping changes and provenance

None. `deps/patches/` (6 patches), `deps/build-llamacpp.sh`, `serve.sh`, `bootstrap.sh`, docs defaults and the deployed binary (`fd1164669114847bbd7092c1cdc11ff0`) are unchanged. `/home/tweedge/llama120` was restored to the clean 6-patch v1.2.0 baseline (git status clean; local binary rebuilt md5 `c7533485acfa698ef039728e4174021a`; deployed binary untouched). Jetson stack verified active + HEALTHY, VmSwap 0 for all three services, no stray port-8081 servers. The stray `/home/tweedge/smalltalk/0` file was removed; primary worktree clean at `00b86b2`.

## Archive

`bench/results/ha_AD-*`:
- `ha_AD-tree-verify-prototype.patch` — the full prototype diff against the 6-patch v1.2.0 baseline (applies cleanly; NOT shipped).
- `ha_AD-battery/` — 12 battery JSONs + mem for the 4 paired ABBA blocks (`AD-AB-A1/B1/B2/A2`, 3 reps each), early single-rep pair and screen logs (`AD-pair-A1/B1/B2/A2`, `AD-base7-a`, `AD-tree7-a`), server logs.
- `ha_AD-probes/` — DFlash2-only probes `df2-chain7` (95.85), `df2-tree7` (98.63), `df2-tree15` (83.82) and mixed ngram-mod probes `probe-treeN7`/`probe-treeN15` (ngram-dominated; used only for smoke).
- `ha_AD-det/` — deterministic temp-0 real battery base and tree7 outputs + server logs.
- `ha_AD-tools/` — `tree_test.cpp` (correctness harness), `tree_bench.cpp` (verify-step microbench), `tree_smoke.sh`, `tree_probe.sh`, `tree_battery.sh`, `tree_det.sh`, `df2_probe.sh`, `tree_debug.sh`.

# Verify/draft kernel retune for the DFlash2 8-column verify path (2026-12-25/26, phase-2 experiment P2-03)

Goal: find a quality-preserving, reproducible **>= +2.5%** paired representative-battery speedup on the shipped 6-patch llama.cpp v1.2.0 binary (md5 `fd1164669114847bbd7092c1cdc11ff0`) with the Q5_K target, official DFlash2-Q4_0 drafter, shipped flags, q8_0 16k KV, and reasoning budget 160. Work centered on the 8-column verify graph and the DFlash2 draft/inject passes: per-node GPU profiling, host-phase timers, q8_0 KV flash-attention, few-row MMQ/head microbenchmarks, and the draft selector.

**Outcome: no candidate clears the gate; nothing ships.** The one real kernel candidate — a narrow fused q8_0 K/V-dequant path inside the MMA flash-attention kernel (avoiding the per-call q8_0→F16 cache conversion on the verify path) — is correctness-clean (deterministic 14-case replay **14/14 byte-identical**) and reproducibly faster, but only **+1.81% weighted** on a low-noise temperature-0 greedy representative battery and **+0.84%** on the warm deterministic probe (microbench −0.41 to −0.90 ms/step on the median). That is below the ≥ +2.5% gate, so it is archived as a patch (`bench/results/ha_AA-fused-q8-mma-fa.patch`) and not applied. The native q8_0 tile FA kernel on SM 8.7 was slower. Host-side decode/inject has no remaining lever (steady-state `llama_decode` ~0.40 ms/step, inject 0.23–0.44 ms/call); the earlier T_PROF "inject 2.42 ms/step" was prefill-chunk accounting. `deps/patches/`, `deps/build-llamacpp.sh`, `serve.sh`, `bootstrap.sh` and the deployed binary are unchanged. Raw results are in `bench/results/ha_AA-*`, `ha_AA-manifest.json`, `ha_AA-report.md`, `ha_AA-verify-bench.txt`, `ha_AA-probe-results.txt`, `ha_AA-greedy-results.txt`, `ha_AA-greedy/`, `ha_AA-det/`, `ha_AA-probes/`, `ha_AA-prof-draft/`, `ha_AA-injprof/` and `ha_AA-fused-q8-mma-fa.patch`.

## TL;DR

- **Profile of the shipped 8-column verify graph (temporary env-gated per-node profiler; per-node CUDA-event timing serializes launches, so it is NOT a real step time — read shares/structure only; real `verify_bench` median step 18.24-19.26 ms, min 18.07-19.13 ms):** serialized graph sum 25.28 ms = `MUL_MAT` 19.60 ms + `FLASH_ATTN_EXT` 3.25 ms + other ~2.4 ms (`ha_AA-prof-verify-q8.txt`, graph 17, 345 nodes). Serialized GEMM shares are led by the Q5_K `result_output` head (3.67 ms), `ffn_down` (24 calls, 3.51 ms), `ffn_up` + `ffn_gate` (24 calls each, 3.41 ms each), `conv.in_proj` (13 calls, 1.55 ms), `conv.out_proj` (0.91 ms), `attn.out_proj` (0.79 ms), Q/K/V projections (0.71/0.40/0.33 ms). The GEMMs are at Orin's memory ceiling in the standalone microbench (`bench_q5k2`/`bench_few`: Q4_0 ~59-73 GB/s, Q5_K head ~64 GB/s at N=8; in-graph serialized per-group effective ~62 GB/s for the 7680x2048 FFN pair, ~33-37 GB/s for the 2048x2048 projections where launch/tail overhead is visible).
- **The measurable inefficiency is the q8_0 KV attention conversion.** In the serialized per-node capture the 8-column MMA `FLASH_ATTN_EXT` takes 3.25 ms with q8_0 KV vs 1.58 ms with F16 KV (same graph), and the real `verify_bench` step shows q8_0 KV 18.24/18.53/19.26 ms vs F16 KV 17.38/17.68/17.96 ms at 512/2048/4096 depth (medians), i.e. **~0.9-1.3 ms/step of per-call q8_0→F16 conversion** before the F16 MMA kernel. A narrow fused in-kernel dequant (cp.async staging of raw 136 B q8_0 rows + tile-loader dequant into the swizzled F16 tiles) cuts 0.4–0.9 ms/step at 512/2048/4096 depth on the median (18.24→17.83, 18.53→18.06, 19.26→18.36 ms; 4096 spec-off n_tok=1 flat 15.22→15.19, since single-column decode uses the vec kernel).
- **Fused q8_0 MMA FA result:** deterministic 14-case temp-0 replay **14/14 byte-identical** to baseline (text, reasoning, tool calls); warm deterministic probe **+0.84%** (base 300.13/299.05, cand 301.69/302.48 tok/s, identical acceptance 0.86224 and mean len 6.63); temp-0 greedy representative battery **weighted +1.81%** (base 103.47/145.85/103.89/145.88, cand 105.11/148.40/105.53/149.07; ms/tok 3.543→3.490; identical acceptance 0.3156 and mean len 3.524; total 25.66→25.28 s); sampled 5-rep blocks too noisy to resolve a ~2% delta. Below the ≥ +2.5% gate — rejected, patch archived.
- **Native q8_0 tile FA kernel on SM 8.7 (routing the 8-column q8_0 verify path to v1.2.0's compiled tile kernel): slower** — verify_bench 2048: 18.80–19.00 ms vs base median 18.53 (min 18.43) (tile dequant is SIMT, no tensor cores). Rejected.
- **Draft-only Q4_0 output head (M2): measured, not built** — Q5_K head N=8 2.80 ms (64.4 GB/s) vs Q4_0 2.19 ms (67.3 GB/s), ~0.6 ms/draft pass (~2%) before acceptance/provenance work (new derived drafter GGUF, +147 MB, pinned hash). Too small alone and would change draft proposals.
- **Host side is clean:** `llama_decode` steady state ~0.40 ms/step (loop 0.22 + initbatch 0.08 + balloc 0.02); inject steady-state 0.23–0.44 ms/call; draft decode host 0.65–0.79 ms/call; `sched_reserve`/sync 0.01 ms. P2-02's 2.42 ms/step inject was **prefill chunk injects** (256-token prompt chunks: 50–81 ms each, ~20 per battery rep) billed inside `common_speculative_process`; it is prompt-processing cost, not decode overhead.
- **Not attempted (documented):** LFM3 short-conv fusion (~1.1 ms serialized share of small kernels across 13 layers), fused gate+up in `mmq-few`, upstream #34307 grouped MMVQ, #34747 small-K MMVQ — each individually ~1–2% and none clears the gate alone on the profile.

## Profile findings

Temporary builds (not committed; `/home/tweedge/llama120` restored to the clean 6-patch baseline afterwards) added (a) a per-node CUDA event profiler (`P203_PROF`, serializes launches so absolute totals are inflated; use structure/shares) and (b) host-phase timers (`P203_SP`, `P203_CS`, `P203_INJ`, `P203_DPROF`, `P203_SY3`) for `llama_context::decode` and the speculative loop. One fast_bench run and one representative-battery rep each.

Verify graph (q8_0 KV, 8-column batch, `verify_bench` target-only capture, graph 17, 345 executed nodes; **serialized** per-node sum 25.28 ms — not a real step time, see caveat above), same graph with F16 KV beside it (301 nodes, 23.02 ms serialized):

| op / group | serialized ms | calls | bytes/call and implied rate | note |
|---|---|---|---|---|
| `MUL_MAT` total | 19.60 | 198 | ~1005 MB of weights, ~51 GB/s effective (serialized) | Q4_0 few-row MMQ + Q5_K head; standalone microbench: Q4_0 59–73 GB/s, Q5_K head 64 GB/s at N=8 |
| -> `result_output` (Q5_K head 128000×2048×8) | 3.67 | 1 | 180.22 MB, ~49 GB/s | tied head read once per step |
| -> `ffn_up` / `ffn_gate` (7680×2048×8) | 3.41 / 3.41 | 24 each | 8.85 MB each, ~62 GB/s | Q4_0 |
| -> `ffn_down` (2048×7680×8, `node_54` etc.) | 3.51 | 24 | 8.85 MB each, ~60 GB/s | Q4_0; unnamed `node_*` GEMMs |
| -> `conv.in_proj` (6144×2048×8) | 1.55 | 13 | 7.08 MB each, ~59 GB/s | Q4_0, 3×n_embd output |
| -> `conv.out_proj` (2048×2048×8) | 0.91 | 13 | 2.36 MB each, ~34 GB/s | Q4_0; small shape, launch/tail visible |
| -> `attn.out_proj` (2048×2048×8) | 0.79 | 11 | 2.36 MB each, ~33 GB/s | Q4_0 |
| -> `Qcur`/`Kcur`/`Vcur` | 0.71 / 0.40 / 0.33 | 11 each | 2.36 / 0.59 / 0.59 MB, ~37/16/20 GB/s | Q4_0 |
| `FLASH_ATTN_EXT` (q8_0 KV) | 3.25 | 11 | — | F16 KV same graph: 1.58 ms → **~1.67 ms q8→F16 conversion** |
| other (`MUL`, `GLU`, `SET_ROWS`, `CONCAT`, `CPY`, `SSM_CONV`, `UNARY`, `GET_ROWS`...) | ~2.4 | | | short-conv chain ~1.1 ms |

Standalone `verify_bench` (target-only decode, fixed prefill depth, `swa_full=false`, `RS_SEQ=7`, q8_0 KV, 3×40 batches, median ms/decode — the real step timing; `ha_AA-verify-bench.txt`): baseline 18.24 / 18.53 / 19.26 ms at 512 / 2048 / 4096 depth (min 18.07 / 18.43 / 19.13); F16 KV 17.38 / 17.68 / 17.96 ms (`ha_AA-verify-bench-f16.txt`); spec-off single-column (n_tok=1) 15.22 ms. Fused-q8 candidate: 17.83 / 18.06 / 18.36 ms.

The target-side profile capture comes from `verify_bench` (`ha_AA-prof-verify-q8.txt` / `ha_AA-prof-verify-f16.txt`, graph 17); the server-side per-node capture in `ha_AA-prof-draft/` aborted ~5.6 s after server start (log timestamp 0.05.601, ~1.5 s after the model loaded at 0.04.142) because per-node event synchronization breaks CUDA graph capture during drafting (see `ha_AA-prof-draft/NOTE.txt`) and is not used for numbers.

Host timers (steady state, one battery rep): `llama_decode` ~0.40 ms/step; `LLAMA_PROCESS` inject small (n_chunk ≤ 16) 0.23–0.44 ms/call; inject large (n_chunk = 256 prompt chunks) 50–81 ms/call, 2–17 per 200 calls; `dflash2_decode` host 0.65–0.79 ms/call; `sched_reserve` 0.01 ms (family sync); sampling/accept unchanged from P2-02. The large inject calls are prompt chunk processing for the 3650-token `meaning_of_life_call` prompt (and ~100–600-token prompts), not decode overhead; P2-02's T_PROF average of 2.42 ms/step includes them. No host-side decode lever remains.

## Candidate: fused q8_0 K/V dequant in the MMA FA kernel — rejected (below gate)

Source patch: `bench/results/ha_AA-fused-q8-mma-fa.patch` (md5 `e09acb822ed8e2d6cf29cb8fd657aaa9`, 416 lines): `ggml/src/ggml-cuda/fattn-mma-f16.cuh` (+170/-28), `ggml/src/ggml-cuda/fattn.cu` (+74/-3) and 3 new `template-instances/fattn-mma-q-instance-q8_0-ncols1_{2,4,8}-ncols2_4.cu`. Applies cleanly with `git apply --check` on v1.2.0 + the 6 shipped patches. Design: v1.2.0's MMA FA instantiates only F16/F16 kernels and converts q8_0 K/V to F16 into a compute-buffer scratch on every call; the patch ports the upstream quantized-KV MMA FA idea (unsloth PR #303 / ggml PR #31802) narrowly onto v1.2.0's `type_K`/`type_V` scaffolding: when K/V are q8_0, `Q->ne[0]==128`, `Q->ne[1] in 2..8`, GQA ratio 4, mask `ne[2]==1`, no ALiBi/logit softcap, no kv_rows, `n_kv % 256 == 0` and `ampere_mma_available` (SM 8.7), dispatch the new MMA instances whose loader stages raw rows (136 B per 128-value q8_0 row) with 8 B `cp.async` into shared memory and dequantizes them into the swizzled F16 tiles in-kernel (`nstages=0`; staging replaces multi-stage prefetch), using the tile kernel's q8_0 arithmetic. The F16 copy scratch is skipped. Intermediate builds: synchronous-load variant and an acausal-wrong variant were discarded; a V-dequant offset bug in the first working build produced empty outputs (0/14 identical) and was fixed to `dequantize_V_q8_0<half,8>(row, vals + l, j*QK8_0 + l*2)` → 14/14 identical.

Evidence:

| check | baseline | fused q8_0 | delta |
|---|---|---|---|
| deterministic replay temp 0, 14 cases | — | **14/14 byte-identical** | — |
| warm deterministic probe (`fast_bench`, 200 tok) | 300.13 / 299.05 (mean 299.59) | 301.69 / 302.48 (mean 302.09) | **+0.84%** |
| greedy temp-0 battery weighted tok/s (4 reps, interleaved A B B A) | 103.47, 145.85, 103.89, 145.88 (mean 124.77) | 105.11, 148.40, 105.53, 149.07 (mean 127.03) | **+1.81%** |
| greedy battery ms/tok / total s | 3.543 / 25.66 | 3.490 / 25.28 | −1.5% / −1.5% |
| greedy acceptance / mean len | 0.3156 / 3.524 | 0.3156 / 3.524 (identical) | — |
| verify_bench 512 / 2048 / 4096 depth (median; min in parens) | 18.24 / 18.53 / 19.26 ms (18.07 / 18.43 / 19.13) | 17.83 / 18.06 / 18.36 ms (17.83 / 17.98 / 18.32) | −0.41 / −0.47 / −0.90 ms (min −0.24 / −0.45 / −0.81) |
| verify_bench 4096 spec-off n_tok 1 | 15.21 ms | 15.19 ms | flat |
| sampled 5-rep battery blocks (temp 0.1, unseeded) | 127.54 / 136.44 tok/s | 141.66 / 131.94 tok/s | pooled per-case weighted +3.3%, too noisy to resolve ~2% |
| peak RAM / VmSwap | 5766–5774 MB / 0 | 5763–5779 MB / 0 | unchanged |

Note: verify_bench numbers come from `verify_bench_fusedq8c` (linked to the pre-fix library at 18:55; the V-offset fix changed only address arithmetic, same loop bounds/instruction count); all battery, probe and replay numbers are on the fixed binary `llama-server-fusedq8d` (md5 `9ad5c014605d6a783aca19f7f05e3466`). Verdict: real, clean, byte-identical, but +0.8–1.8% — below the ≥ +2.5% gate. Archived for a future stack; not shipped.

## Rejected / not attempted

- **Native q8_0 tile FA on SM 8.7:** routing the 8-column q8_0 verify path to v1.2.0's compiled q8_0 tile kernel (`verify_bench_q8tile2`) measured 18.80–19.00 ms vs baseline median 18.53 (min 18.43) at 2048 depth (−1.5–2.5%). The tile kernel dequantizes in SIMT (no tensor cores) and is compute-bound on Orin. Rejected.
- **Draft-only Q4_0 output head (M2 idea):** microbench at the actual draft shape (M=128000, K=2048, N=8): Q5_K 2.80 ms (64.4 GB/s) vs Q4_0 2.19 ms (67.3 GB/s) → ~0.6 ms/draft pass (~2% of step) before acceptance revalidation; would need a derived drafter GGUF (bootstrap quantization + pinned hash + ~147 MB) and changes draft proposals/acceptance. Not built (below gate alone, provenance-heavy); could stack with the fused-q8 patch in a follow-up.
- **Host-side decode/inject cuts:** none left (see host timers above).
- **LFM3 short-conv fusion (M6), fused gate+up in `mmq-few`, upstream #34307 grouped MMVQ, #34747 small-K MMVQ:** not attempted this pass; profile shows the short-conv chain ~1.1 ms serialized share (13 layers × ~6 small kernels) and the FFN GEMMs at the Orin bandwidth ceiling (~59–73 GB/s in the standalone microbench), each estimated ~1–2% individually.

## Shipping changes and provenance

None. `deps/patches/` (6 patches), `deps/build-llamacpp.sh`, `serve.sh`, `bootstrap.sh`, docs defaults and the deployed binary (`/opt/smalltalk/llama.cpp/bin/llama-server`, md5 `fd1164669114847bbd7092c1cdc11ff0`) are unchanged. `/home/tweedge/llama120` was restored to the clean 6-patch baseline (clean git tree; rebuilt local binary md5 `5b3da2c738fd090d92f2ccd0321b976f`, deployed binary untouched). Jetson stack verified active + HEALTHY, VmSwap 0, no stray port-8081 servers. The fused-q8 patch is preserved as `bench/results/ha_AA-fused-q8-mma-fa.patch` with manifest entry for a future combined attempt.

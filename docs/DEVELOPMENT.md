# Development

How to build, test, and benchmark smalltalk on a Jetson. For deployment and runtime commands, see [Operations](OPERATIONS.md).

## Repository layout

- `bootstrap.sh`, `clean.sh`: one-shot provisioning and the optional desktop cleanup for a Jetson.
- `services/`: the three services, one directory each with `serve.sh`, `selftest.py`, `stress.py`, and supporting modules.
- `deps/`: pinned build scripts for llama.cpp, whisper.cpp, and ONNX Runtime, plus `limit-jobs.sh`, the llama.cpp patches under `deps/patches/`, and `derive-draft-head.py` (the stdlib GGUF rewriter that appends the draft-only Q4_0 output head to the official DFlash2 drafter).
- `scripts/`: extra GGUF fetches (`fetch-models.sh`) and the `tegrastats` logger.
- `bench/`: the Home Assistant benchmark battery, sweep drivers, and archived results.
- `systemd/`: service units installed by `bootstrap.sh`.
- `docs/`: operations, configuration, performance notes, and this guide.
- `AGENTS.md`: conventions and institutional knowledge for agents and contributors.

## Dependency builds

`bootstrap.sh` calls the three scripts in `deps/`:

- `deps/build-llamacpp.sh`: llama.cpp `v1.2.0` (`7b923e60af`, includes Orin single-column MMVQ #31268), built with CUDA, `GGML_CUDA_FA_ALL_QUANTS`, CUDA graphs, and `GGML_CUDA_NO_VMM`, installed to `/opt/smalltalk/llama.cpp` (`llama-server` plus `llama-quantize`, which `bootstrap.sh` uses to derive the shipped Q5_K-embedding target). Applies six local patches: the Orin MMVQ→MMQ crossover extension (`deps/patches/mmvq-orin-crossover.patch`), the upstream #33019 small-k gate/up read-splitting backport (`deps/patches/mmvq-smallk-split-gateup.patch`), Q4_0 support in the few-row MMQ verify kernel (`deps/patches/mmq-few-q4_0.patch`), the CPU penalties sampler index fast path backported from upstream PR #33509 (`deps/patches/sampler-penalties-index.patch`), the DFlash2 inject/draft graph arena backport from upstream PR #35740 (`deps/patches/dflash2-arena-reuse.patch`), and the sampler top-k-from-raw-logits fast path (extending upstream PR #32458 to leading penalties) plus verify-clone gate (`deps/patches/sampler-topk-fastpath.patch`). Build needs `cuda-nvml-dev-12-6` (bootstrap installs it); the embedded web UI is disabled with `LLAMA_USE_PREBUILT_UI=OFF` (no UI download in the build).
- `deps/build-whispercpp.sh`: whisper.cpp `v1.9.6` (`96ec4d98`), built with CUDA and `GGML_CUDA_NO_VMM`, installed with `whisper-server` and its shared libraries to `/opt/smalltalk/whisper.cpp`.
- `deps/build-onnxruntime.sh`: ONNX Runtime `1.22.0` with the CUDA execution provider, packaged as a wheel in `/opt/smalltalk/cache`.

`deps/limit-jobs.sh` enforces the RAM guard: `JOBS=1` by default, `JOBS=2` tested maximum on 8 GB, and `JOBS>2` refused unless `--force` or `--force-jobs` is given. The local patch in `deps/patches/mmvq-orin-crossover.patch` extends the Orin MMVQ to MMQ crossover to IQ and simple quants, worth 4 to 10 percent on speculative verify batches. The local `deps/patches/sampler-penalties-index.patch` avoids a full-vocabulary hash scan in the CPU penalties sampler on the common ID-ordered candidate list, worth ~20% on the representative battery (`bench/results/ha_T-report.md`). `deps/patches/dflash2-arena-reuse.patch` keeps the DFlash2 inject and draft graphs reusable across the alternating passes, worth ~+6% paired on the representative battery (`bench/results/ha_X-report.md`). `deps/patches/sampler-topk-fastpath.patch` takes the top-k candidates straight from the raw logits when the default chain's leading active samplers are penalties and top-k (and skips the per-verify-step sampler clone when no target checkpoint restore can happen), worth +7-8% paired on the representative battery and +14% on the hot-cache spec probe (`bench/results/ha_Z-report.md`).

## Benchmarks

The Home Assistant battery lives in `bench/ha_benchmark.py` and `bench/ha_battery.json`; archived results are in `bench/results/`. Run it against a live service:

```bash
python3 bench/ha_benchmark.py --base-url http://127.0.0.1:8080 \
    --model <alias from /v1/models> --label my-run
```

`bench/ha_real_battery.json` is a second, representative battery built from real Home Assistant Assist requests captured on 2026-12-20 through the optional LLM request log (see [Operations](OPERATIONS.md#sampling-real-llm-requests)). It holds the real 17-tool set, real system prompt with household details sanitized, and 14 scripted requests (including multi-turn tool loops) replayed as-is. Run it the same way:

```bash
python3 bench/ha_benchmark.py --base-url http://127.0.0.1:8080 \
    --model <alias from /v1/models> --label real-run \
    --battery bench/ha_real_battery.json
```

Cases are scored on tool call / answer content / brevity; tool calls must name a tool declared in the request, and numeric arguments match exactly. Trajectory-only steps (such as a retry after an unavailable sensor) are marked `timing` and are excluded from the accuracy denominator. The system prompt lists the prompt's own tool names as HA captured them, including `llm__GetDateTime`, which HA did not expose in `tools`; calling it counts as an undeclared tool. Do not edit existing cases to make a sweep look better; add new cases instead.

For like-for-like sweeps, `bench/profile_battery.sh` starts `llama-server` with `serve.sh`'s exact flags, refuses to run if a server already owns the port, runs a memory watchdog, and writes `mem_<label>.json`. `bench/sweep_frontier.sh` drives the LFM3 quant, spec, and reasoning stages on top of it. `scripts/fetch-models.sh` pulls extra LFM3 GGUFs for quant/drafter matrices. `bootstrap.sh` also derives the shipped Q5_K-embedding target from the pinned upstream QAD-Q4_0 file with `llama-quantize` (built by `deps/build-llamacpp.sh`), derives the shipped Q4_0-draft-head DFlash2 drafter from the pinned official DFlash2-Q4_0 file with `llama-quantize` + `deps/derive-draft-head.py`, and verifies both SHA-256 hashes. The ad-hoc probes `bench/bench_openai.py` and `bench/quality_check.py` remain for quick checks. Never edit an archived result file; add a new label instead. The measurements and methodology are in [Performance notes](PERFORMANCE.md).

## Testing

Service self-tests run at every start and can be run by hand with the commands in [Operations](OPERATIONS.md#self-tests). The TTS self-test calls `services/3-tts-wyoming-kokoro-82m/test_clean.py`, which can also be run directly:

```bash
python3 services/3-tts-wyoming-kokoro-82m/test_clean.py
```

Unit tests are stdlib `unittest` and type-checked with mypy (`mypy.ini`), covering the STT service, the LLM request-logging proxy, and the frozen representative battery's shape/sanitation/scoring:

```bash
python3 -m unittest discover -s tests -p 'test_*.py' -v
python3 -m mypy --no-incremental
```

The integration test runs the real `serve.sh` against a built whisper-server and checked-in WAV fixtures in `tests/fixtures/`:

```bash
WHISPER_SERVER_BIN=/path/to/whisper-server WHISPER_LIB=/path/to/lib \
STT_MODEL_PATH=/path/to/ggml-tiny.en.bin \
python3 -m unittest discover -s tests -p 'test_stt_integration.py' -v
```

CI (`.github/workflows/ci.yml`) runs mypy, unit tests, shell/Python syntax checks, and an integration job that builds whisper.cpp (CPU) and fetches the tiny.en model. Run `bash -n` on shell files after editing them; `shellcheck` cleanliness is welcome but not enforced.

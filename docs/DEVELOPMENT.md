# Development

How to build, test, and benchmark smalltalk on a Jetson. For deployment and runtime commands, see [Operations](OPERATIONS.md).

## Repository layout

- `bootstrap.sh`, `clean.sh`: one-shot provisioning and the optional desktop cleanup for a Jetson.
- `services/`: the three services, one directory each with `serve.sh`, `selftest.py`, `stress.py`, and supporting modules.
- `deps/`: pinned build scripts for llama.cpp, CTranslate2, and ONNX Runtime, plus `limit-jobs.sh` and the local llama.cpp patch.
- `scripts/`: extra model fetches and quant recipes.
- `bench/`: the Home Assistant benchmark battery, sweep drivers, and archived results.
- `systemd/`: service units installed by `bootstrap.sh`.
- `docs/`: operations, configuration, performance notes, and this guide.
- `AGENTS.md`: conventions and institutional knowledge for agents and contributors.

## Dependency builds

`bootstrap.sh` calls the three scripts in `deps/`:

- `deps/build-llamacpp.sh`: llama.cpp `v0.9.0` (`cd959bae99`), built with CUDA, `GGML_CUDA_FA_ALL_QUANTS`, CUDA graphs, and `GGML_CUDA_NO_VMM`, installed to `/opt/smalltalk/llama.cpp`.
- `deps/build-ctranslate2.sh`: CTranslate2 `4.5.0` with CUDA, cuDNN, and OpenBLAS, packaged as a wheel in `/opt/smalltalk/cache`.
- `deps/build-onnxruntime.sh`: ONNX Runtime `1.22.0` with the CUDA execution provider, packaged as a wheel in `/opt/smalltalk/cache`.

`deps/limit-jobs.sh` enforces the RAM guard: `JOBS=1` by default, `JOBS=2` tested maximum on 8 GB, and `JOBS>2` refused unless `--force` or `--force-jobs` is given. The local patch in `deps/patches/mmvq-orin-crossover.patch` extends the Orin MMVQ to MMQ crossover to IQ and simple quants, worth 4 to 10 percent on speculative verify batches.

## Benchmarks

The Home Assistant battery lives in `bench/ha_benchmark.py` and `bench/ha_battery.json`; archived results are in `bench/results/`. Run it against a live service:

```bash
python3 bench/ha_benchmark.py --base-url http://127.0.0.1:8080 \
    --model <alias from /v1/models> --label my-run
```

For like-for-like sweeps, `bench/profile_battery.sh` starts `llama-server` with `serve.sh`'s exact flags, refuses to run if a server already owns the port, runs a memory watchdog, and writes `mem_<label>.json`. `bench/sweep_frontier.sh` drives the LFM3 quant, spec, and reasoning stages on top of it.

The older interactive sweeps are `bench/bench_openai.py`, `bench/quality_check.py`, and `bench/matrix.sh`. `scripts/fetch-models.sh` pulls extra GGUFs for quant matrices, and `scripts/quantize-8b-variants.sh` holds the custom 8B recipes. Never edit an archived result file; add a new label instead. The measurements and methodology are in [Performance notes](PERFORMANCE.md).

## Testing

Service self-tests run at every start and can be run by hand with the commands in [Operations](OPERATIONS.md#self-tests). The TTS self-test calls `services/3-tts-wyoming-kokoro-82m/test_clean.py`, which can also be run directly:

```bash
python3 services/3-tts-wyoming-kokoro-82m/test_clean.py
```

Run `bash -n` on shell files after editing them. There is no repository lint gate; `shellcheck` cleanliness is welcome but not enforced.

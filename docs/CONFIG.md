# Configuration

Every environment variable, bootstrap flag, and runtime config file for smalltalk. Change these only after reading the defaults; the shipped configuration is the one measured in [Performance notes](PERFORMANCE.md).

## Bootstrap flags and environment

`bootstrap.sh` accepts:

- `--skip-build`: reuse wheels and binaries already in `/opt/smalltalk/cache`.
- `--no-reboot`: do not reboot at the end; services start anyway.
- `--force-jobs`: allow `JOBS>2`. Only sensible on a 16 GB device such as a Jetson Orin NX.

`JOBS` controls build parallelism and defaults to 1. `JOBS=2` is the tested maximum on the 8 GB Orin Nano Super; `JOBS>2` is refused unless `--force-jobs` is passed. The build scripts enforce the same guard through `deps/limit-jobs.sh` (`--force` is the direct-script equivalent of `--force-jobs`).

`bootstrap.sh` writes the env files once and preserves local edits on later runs:

- `/etc/smalltalk/llm.env`
- `/etc/smalltalk/stt.env`
- `/etc/smalltalk/tts.env`

It rewrites `/etc/sysctl.d/90-smalltalk.conf` (sets `vm.swappiness=10`) on every run.

If an existing `/etc/smalltalk/llm.env` contains a legacy `LLM_MODEL=` line or lacks `REASONING_BUDGET_MESSAGE=`, `bootstrap.sh` rewrites it with the current defaults; it appends `LOG_REQUESTS=off` to files that predate the logging proxy and heals a legacy `KV_TYPE=q8_0` line to `KV_TYPE=f16`. A legacy CTranslate2 `stt.env` is rewritten for whisper.cpp. The systemd units also set `MemorySwapMax=0` and run as the `smalltalk` user in the `video` and `render` groups.

Restart the matching service after editing an env file.

## LLM service

`/etc/smalltalk/llm.env` is read by `smalltalk-llm.service`. Defaults come from `services/2-llm-llama.cpp-smalltalk-managed/serve.sh`:

- `PORT=8080`, `HOST=0.0.0.0`: OpenAI-compatible HTTP listen address.
- `MODEL_PATH=/var/lib/smalltalk/models/LFM3-1.7B-QAD-Q4_0-embQ5_K.gguf`: target model (derived at bootstrap from the pinned upstream `LFM3-1.7B-QAD-Q4_0.gguf` by requantizing only its tied `token_embd.weight` from Q6_K to Q5_K; all other tensors are byte-identical).
- `DRAFT_PATH=/var/lib/smalltalk/models/LFM3-1.7B-DFlash2-Q4_0-headQ4_0.gguf`: the derived matched DFlash2 drafter (379 MB). It is LiquidAI's official `LFM3-1.7B-DFlash2-Q4_0.gguf` (232 MB, pinned by SHA-256 in `bootstrap.sh`) with a draft-only Q4_0 `output.weight` appended by `deps/derive-draft-head.py` (spliced from a Q4_0 requantization of the pinned upstream `LFM3-1.7B-QAD-Q4_0.gguf`'s tied `token_embd.weight`, hash-verified `17387242…29bc2`). The official file has no `output.weight` and llama.cpp then borrows the target's Q5_K head for the draft pass; the draft-only Q4_0 head is faster (Q5_K 2.80 ms vs Q4_0 2.19 ms at N=8 on Orin). The official file stays on disk as the derivation source; both must stay paired with the target model family.
- `ALIAS=LFM3-1.7B-QAD-Q4_0`: model id returned by `/v1/models` and accepted by requests. It stays `LFM3-1.7B-QAD-Q4_0` even though the target file is the derived `-embQ5_K` GGUF, so Home Assistant and existing clients do not change.
- `CTX=16384`: context ceiling in tokens.
- `REASONING_BUDGET=160`: cap on LFM3's thinking pass. `0` or `off` disables thinking; the shipped value keeps the wrap-up inside a voice-length answer.
- `REASONING_BUDGET_MESSAGE`: wrap-up text injected when the reasoning budget force-closes thinking. Required; do not remove.
- `SPEC=auto`: `auto`, `on`, or `off` for speculative decoding.
- `SPEC_TYPE=draft-dflash2,ngram-mod`: comma-combined DFlash2 block drafter and n-gram speculation.
- `SPEC_N_MAX=7`: DFlash2 draft block length and `ngram-mod` block size. With `draft-dflash2` the representative battery measured 6/7 as the optimum (n_max 6/7 ~109-120 tok/s vs n_max 8 ~93, n_max 9/11 slower); n_max also sets the LFM3 recurrent rollback snapshot window (`n_rs_seq = n_max`), so 7-token drafts run without checkpoint replay. The earlier DSpark `n_max=3` optimum (mean len ~2.2) does not apply to DFlash2 (mean len ~3.35 at n_max 7).
- `SPEC_NGRAM_MATCH=8`: `ngram-mod` lookup key length (`--spec-ngram-mod-n-match`; llama.cpp's default 24). A 24-token key rarely matches short HA turns; 7-8 is the measured flat optimum on both DSpark and DFlash2 (3-6 and 10+ regress; 8 raised the old DSpark battery from 70.1 to 75.1 tok/s). Note: the LFM3-1.7B GGUF embeds `general.sampling.penalty_repeat=1.1`/`top_k=50`/`temp=0.1`, which llama.cpp uses as request defaults when the request sends no sampling override (as HA does); `deps/patches/sampler-penalties-index.patch` makes the CPU penalties pass over that default cheap.
- `SPEC_EXTRA`: extra flags passed only when speculation is enabled.
- `N_BATCH=1024`, `UBATCH=256`: logical and physical batch sizes.
- `KV_TYPE=f16`: KV-cache precision (`f16` or `q8_0`). Shipped `f16`: the 8-column verify attention dequantized a q8_0 cache to F16 every call (~0.9-1.3 ms/step); f16 fits the ~1.3-1.5 GB memory headroom (~+125 MB peak) and is ~+1.85% paired on the representative battery. `q8_0` is the smaller-RAM fallback.
- `CACHE_REUSE=256`: prompt-cache reuse window for the Home Assistant prefix.
- `THREADS`: CPU threads; defaults to `$(nproc)`.
- `PRIO=2`: llama-server process priority (`--prio`).
- `LOG_REQUESTS=off`: when `on`, starts `llm_log_proxy.py` on `PORT` in front of llama-server (moved to `127.0.0.1:PORT+1`) and appends one JSON record per chat/completion request to `LOG_DIR/requests.jsonl`.
- `LOG_DIR=/var/lib/smalltalk/llm-logs`: request log directory (only created/used when logging is on).
- `LOG_MAX_MB=50`: size at which `requests.jsonl` rotates to `requests.jsonl.1` (one rotated file kept).
- `API_KEY`, `API_KEY_FILE`: optional API key or file containing one.
- `TEMPLATE_FILE`, `REASONING_FORMAT`: optional chat-template override and reasoning format passed to llama-server.
- `SLOT_SAVE_PATH`, `EXTRA_ARGS`: optional slot-save directory and extra llama-server arguments.
- `SELF_TEST=on`: run the self-test at service start.
- `SELF_TEST_STRICT=off`: when `on`, a failed self-test kills the service.
- `LLAMA_BIN=/opt/smalltalk/llama.cpp/bin/llama-server`, `SELFTEST=/opt/smalltalk/services/2-llm-llama.cpp-smalltalk-managed/selftest.py`: path overrides for development.

## STT service

`/etc/smalltalk/stt.env` is read by `smalltalk-stt.service`. Defaults come from `services/1-stt-wyoming-whisper-tiny/serve.sh`, `stt_service.py`, and `whisper_client.py`:

- `PORT=10300`, `HOST=0.0.0.0`: Wyoming listen address.
- `WHISPER_HOST=127.0.0.1`, `WHISPER_PORT=10301`: internal whisper-server listen address (not exposed).
- `MODEL_PATH=/var/lib/smalltalk/stt/ggml-tiny.en.bin`, `MODEL_NAME=tiny.en`: whisper.cpp model and the name advertised via Wyoming `describe`.
- `LANGUAGE=en`: language passed to whisper-server. `tiny.en` is English-only; the server forces `en` for non-multilingual models.
- `BEAM_SIZE=5`: Whisper beam width.
- `THREADS`: CPU threads; defaults to `$(nproc)`.
- `INITIAL_PROMPT`: optional initial prompt passed to whisper-server (empty by default).
- `REQUEST_TIMEOUT=120`: seconds the adapter waits for a whisper-server response.
- `MAX_AUDIO_SECONDS=120`: maximum buffered utterance length; longer streams get an `audio-too-long` error. Accepted PCM format is 16-bit mono at 8000-48000 Hz (resampled to 16 kHz).
- `WARMUP_RUNS=2`: CUDA warmup transcription rounds before the self-test.
- `SELF_TEST=on`, `SELF_TEST_STRICT=off`: same behavior as the LLM service.
- `WHISPER_BIN=/opt/smalltalk/whisper.cpp/bin/whisper-server`, `WHISPER_LIB=/opt/smalltalk/whisper.cpp/lib`, `SELFTEST`, `WARMUP`, `SERVICE`, `PYTHON`: path overrides for development.

## TTS service

`/etc/smalltalk/tts.env` is read by `smalltalk-tts.service`. Defaults come from `services/3-tts-wyoming-kokoro-82m/serve.sh` and `kokoro_wyoming.py`:

- `WYOMING_PORT=10210`: Wyoming listen port.
- `KOKORO_QUANTIZATION=fp16`: model precision. `fp16` is the fetched and validated build; `int8` is slower on this GPU and `fp32` uses more RAM.
- `KOKORO_VOICE=af_heart`: default voice. Any of the 53 Kokoro voices works.
- `KOKORO_SPEED=1.0`: speaking speed; must be between 0.5 and 2.0.
- `KOKORO_GPU_MEM_MB=1024`: CUDA arena cap. Sized for a full 503-phoneme batch; lowering it risks mid-answer allocation failures.
- `KOKORO_MODEL_DIR=/var/lib/smalltalk/tts`: directory holding the ONNX model and `voices.npy`.
- `SELF_TEST=on`, `SELF_TEST_STRICT=off`: same behavior as the LLM service.
- `VENV=/opt/smalltalk/venv-tts`, `SELFTEST`: path overrides for development.

## System settings

`bootstrap.sh` sets the `MAXN_SUPER` power mode through `nvpmodel` and never pins clocks. It also writes `/etc/sysctl.d/90-smalltalk.conf` with `vm.swappiness=10`. Both are intentional; the rationale is in [Performance notes](PERFORMANCE.md) and [AGENTS.md](../AGENTS.md).

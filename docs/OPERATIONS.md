# Operations

How the shipped stack is laid out, how to run it day to day, and what to check when something breaks. Read this after the README's quick start.

## Services

- `services/1-stt-wyoming-whisper-tiny`: speech to text (whisper.cpp tiny.en, CUDA) behind a thin Wyoming adapter on `tcp/10300`, unit `smalltalk-stt.service`.
- `services/2-llm-llama.cpp-smalltalk-managed`: text to text (LFM3-1.7B QAD-Q4_0 with a derived Q5_K tied embedding, plus LiquidAI's DFlash2-Q4_0 drafter) over OpenAI HTTP on `tcp/8080`, unit `smalltalk-llm.service`.
- `services/3-tts-wyoming-kokoro-82m`: text to speech (Kokoro-82M fp16, CUDA, streaming) over Wyoming on `tcp/10210`, unit `smalltalk-tts.service`.

The numeric prefix encodes pipeline order and startup order. The LLM service directory stays model-agnostic; the model lives in `serve.sh` and `/etc/smalltalk/llm.env`.

## How it works

All three services start at boot, restart on failure, and run as the unprivileged `smalltalk` user in the `video` and `render` groups. Both groups matter: without `render`, CUDA silently reports zero devices and everything downstream fails with unhelpful errors.

**STT** is [whisper.cpp](https://github.com/ggml-org/whisper.cpp) v1.9.6 on CUDA, built locally into `/opt/smalltalk/whisper.cpp`. `serve.sh` runs `whisper-server` on localhost (`127.0.0.1:10301`) with the `tiny.en` F16 model, language fixed to `en`, and beam 5, and runs the stdlib-only Python adapter `stt_service.py` in front of it to speak Wyoming on `tcp/10300`. On start it waits for whisper-server health, warms CUDA with two transcription round-trips, then runs its self-test.

**LLM** is `llama-server` pinned at llama.cpp v1.2.0 (includes Orin single-column MMVQ tuning #31268; LFM3 needs b11960 or newer) plus local patches (`mmvq-orin-crossover.patch`, `mmvq-smallk-split-gateup.patch` backporting upstream #33019, `mmq-few-q4_0.patch`, `sampler-penalties-index.patch` backporting upstream #33509, `dflash2-arena-reuse.patch` backporting upstream #35740, `sampler-topk-fastpath.patch` extending upstream #32458 to leading penalties plus the verify-clone gate), built with `GGML_CUDA_FA_ALL_QUANTS`, CUDA graphs, and `GGML_CUDA_NO_VMM` (the Jetson iGPU VMM workaround); the same build also installs `llama-quantize`. `serve.sh` fixes the model to LFM3-1.7B QAD-Q4_0 with a derived Q5_K tied embedding (`LFM3-1.7B-QAD-Q4_0-embQ5_K.gguf`, made at bootstrap from the pinned upstream QAD-Q4_0 file by requantizing only `token_embd.weight` from Q6_K to Q5_K) with LiquidAI's official DFlash2-Q4_0 drafter derived at bootstrap by appending a draft-only Q4_0 output head (`LFM3-1.7B-DFlash2-Q4_0-headQ4_0.gguf`, made from the pinned official `LFM3-1.7B-DFlash2-Q4_0.gguf` with `deps/derive-draft-head.py`), and `/etc/smalltalk/llm.env` tunes it. Speculation comma-combines `draft-dflash2` and `ngram-mod` with `SPEC_N_MAX=7` for both draft block length and ngram block size, and `SPEC_NGRAM_MATCH=8` for the ngram-mod lookup key. The server runs a single slot because LFM2/LFM3 short-conv state corrupts under co-batching, and this stack has one caller anyway. It uses an f16 KV cache (`KV_TYPE=f16`), `--cache-reuse 256` for the Home Assistant prefix (llama.cpp falls back to plain LCP prefix reuse on LFM3), and a reasoning budget that keeps thinking bounded.

**TTS** is [kokoro-onnx](https://github.com/thewh1teagle/kokoro-onnx) 0.5.0 on a locally built ONNX Runtime 1.22 with the CUDA execution provider. The Wyoming wrapper is vendored into the service directory, based on [nullable-eth/kokoro-wyoming](https://github.com/nullable-eth/kokoro-wyoming). It streams audio at the first sentence boundary, strips markdown, thinking blocks, tool JSON, and stray angle brackets before phonemization, and pre-sizes its CUDA arena with a full 503-phoneme batch at boot so no request can grow it into an OOM. Synthesis is serialized behind a lock; concurrent requests queue instead of fighting over the arena cap.

## Day-2 operations

```bash
journalctl -u smalltalk-llm -f          # logs
systemctl restart smalltalk-tts         # bounce one service
free -h; swapon --show                  # RAM and swap picture
for p in $(pgrep -f '/opt/smalltalk/services/.*/serve.sh'); do
  grep -H VmSwap "/proc/$p/status"      # should be zero for every service
done
```

On disk:

```
/opt/smalltalk/          builds, virtualenvs, service code, pinned wheels (cache/)
/var/lib/smalltalk/      models and caches, owned by smalltalk
/etc/smalltalk/          per-service env files (llm.env, stt.env, tts.env)
/etc/systemd/system/     smalltalk-{llm,stt,tts}.service
```

The env files are the supported tuning surface. They are written once by `bootstrap.sh` and preserved on re-runs, so local edits survive. `REASONING_BUDGET`, `CTX`, `MODEL_PATH`, and `DRAFT_PATH` are the ones most people touch; `stt.env` and `tts.env` expose the model, beam size, voice, speed, and arena cap. See [Configuration](CONFIG.md) for every variable.

Every service unit sets `MemorySwapMax=0`, and `bootstrap.sh` sets `vm.swappiness=10` in `/etc/sysctl.d/90-smalltalk.conf`. Nothing should be swapped by construction. If `VmSwap` is not zero, something is wrong; check `free -h` and whether another process is eating the budget.

## Sampling real LLM requests

LLM request logging is optional and off by default. Enable it to record real Home Assistant conversations for building a representative benchmark battery:

```bash
grep -q '^LOG_REQUESTS=' /etc/smalltalk/llm.env || echo 'LOG_REQUESTS=off' | sudo tee -a /etc/smalltalk/llm.env
sudo sed -i 's/^LOG_REQUESTS=.*/LOG_REQUESTS=on/' /etc/smalltalk/llm.env
sudo systemctl restart smalltalk-llm
```

With logging on, `serve.sh` runs llama-server on `127.0.0.1:8081` and starts `llm_log_proxy.py` on the normal port (`0.0.0.0:8080`). The proxy passes every request through unchanged (including streaming SSE and `/v1/models`, `/health`, `/metrics`) and appends one JSON line per chat/completion request to `/var/lib/smalltalk/llm-logs/requests.jsonl` with the request messages/tools, the response content/reasoning/tool calls, status, timing, and token timings. Startup self-tests send `X-Smalltalk-No-Log: 1` and are not recorded.

The log contains raw prompts, tool definitions, and replies; the directory is mode `0700` and the file `0600`, owned by the `smalltalk` service user (readable with `sudo` or as `smalltalk`), and rotates to `requests.jsonl.1` at `LOG_MAX_MB` (default 50). Inspect it with `jq` (not installed by `bootstrap.sh`; install it separately if needed) or `python3`:

```bash
sudo python3 -c 'import json
for l in open("/var/lib/smalltalk/llm-logs/requests.jsonl"):
    r = json.loads(l).get("request")
    if isinstance(r, dict):
        for m in r.get("messages") or []:
            if isinstance(m, dict) and m.get("role") == "user":
                print(m.get("content"))' | sort | uniq -c | sort -rn
```

Each record also has `.response.tool_calls`, `.response.content`, `.response.reasoning`, `.duration_ms`, and `.response.timings`. When sampling is done, set `LOG_REQUESTS=off` in `/etc/smalltalk/llm.env` and restart `smalltalk-llm`; the proxy is not started and the log file is left in place.

`bench/ha_real_battery.json` is a frozen representative battery built from the 2026-12-20 capture (sanitized to remove household details). Recorded samples stay on the box; only the sanitized battery is committed.

## Self-tests

Each service ships a stdlib-only, end-to-end self-test that runs at every start (`SELF_TEST=on`) and can be run by hand:

```bash
sudo -u smalltalk python3 \
    /opt/smalltalk/services/1-stt-wyoming-whisper-tiny/selftest.py

sudo -u smalltalk python3 \
    /opt/smalltalk/services/2-llm-llama.cpp-smalltalk-managed/selftest.py

sudo -u smalltalk /opt/smalltalk/venv-tts/bin/python3 \
    /opt/smalltalk/services/3-tts-wyoming-kokoro-82m/selftest.py
```

The STT test synthesizes "turn on the kitchen lights" with espeak-ng and requires the transcript to contain "kitchen" and "lights". The LLM test checks the model list, warmup completions, streaming speed, forced and automatic tool calls like the ones `hass_local_openai_llm` uses, and prompt-cache behavior. The TTS test runs the text-sanitation unit tests, covers plain and streaming synthesis, and sends a worst-case 503-phoneme long-form batch, asserting 24 kHz audio, plausible duration, non-silence RMS, and a first streaming chunk under 3 seconds (10 seconds for the long-form gate).

Set `SELF_TEST_STRICT=on` in an env file to make a failed self-test kill the service instead of only logging the failure.

## Troubleshooting

- **The build thrashes or the machine wedges.** You raised `JOBS`. Go back to 1, or 2 at most on this board.
- **The STT service exits at boot.** Check `journalctl -u smalltalk-stt` for a missing model file (`/var/lib/smalltalk/stt/ggml-tiny.en.bin`) or whisper-server; re-running `bootstrap.sh` fetches and hash-verifies the model. Startup log lines from `whisper-server` are expected alongside the adapter's.
- **The LLM service exits at boot.** Check `journalctl -u smalltalk-llm` for a missing model file. The shipped target is the derived `LFM3-1.7B-QAD-Q4_0-embQ5_K.gguf` and the derived drafter `LFM3-1.7B-DFlash2-Q4_0-headQ4_0.gguf`; re-running `bootstrap.sh` fetches and hash-verifies the upstream `LFM3-1.7B-QAD-Q4_0.gguf` and the official `LFM3-1.7B-DFlash2-Q4_0.gguf`, derives the Q5_K-embedding GGUF with `llama-quantize` and the Q4_0-draft-head drafter with `llama-quantize` + `deps/derive-draft-head.py`, and hash-verifies both results.
- **CUDA reports zero devices.** The service user is missing the `video` or `render` group. Run `usermod -aG video,render smalltalk` and restart the services.
- **A service is down or restart-looping.** Check its log, then run the matching self-test above by hand; it prints the actual failure instead of the systemd wrapper.
- **The first reply after a restart is very slow.** That is a cold prompt cache. The static HA Assist prefix (~3.8k tokens) prefills in ~3.3 seconds cold versus ~0.4 seconds on a warm follow-up; it is a one-time cost per context change.
- **The TTS dies mid-answer.** Check whether the arena cap was lowered or a second synthesis was allowed to run concurrently. The default `KOKORO_GPU_MEM_MB=1024` is sized for a full 503-phoneme batch, and the service serializes synthesis for a reason.
- **Home Assistant gets no tool calls.** Confirm the model alias from `/v1/models` and run the LLM self-test's tool-calling probe. If tool selection looks wrong for simple commands, a nudge in HA's own tool descriptions is the fix, not a server change.
- **Home Assistant hears nothing.** Confirm its Wyoming STT endpoint points at `tcp://<jetson-ip>:10300`, then run the STT self-test. If transcripts work but replies do not, check the LLM endpoint and the model alias.

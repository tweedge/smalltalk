# smalltalk

[![License](https://img.shields.io/github/license/tweedge/smalltalk)](https://github.com/tweedge/smalltalk)
[![hey i'm tweedge](https://chris.partridge.tech/images/badges/blog.svg)](https://chris.partridge.tech)
[![i do nerd stuff](https://chris.partridge.tech/images/badges/mastodon.svg)](https://cybersecurity.theater/@tweedge)
[![come say hi](https://chris.partridge.tech/images/badges/bluesky.svg)](https://bsky.app/profile/tweedge.net)

smalltalk is a local voice assistant stack for the **NVIDIA Jetson Orin Nano Super (8 GB)**: Whisper tiny/en for speech-to-text, [LFM3-1.7B](https://huggingface.co/LiquidAI/LFM3-1.7B-GGUF) with [DFlash2](https://huggingface.co/LiquidAI/LFM3-1.7B-DFlash2-GGUF) speculative decoding for the assistant, and Kokoro-82M for text-to-speech. All three build locally at pinned versions, run natively under systemd, and stay resident in RAM with zero swap. On this box, a page in swap is latency you can hear.

It serves one caller: Home Assistant's Assist pipeline through [hass_local_openai_llm](https://github.com/skye-harris/hass_local_openai_llm) or a Home Assistant Voice device, where the gap between "user stops talking" and "assistant starts talking" is the whole experience.

## Performance

Decode speed on the frozen 14-request representative Home Assistant battery (cold and warm) and on the fixed single-prompt probe (hot), measured with the full voice stack resident. Speculative decoding keeps its n-gram table and prompt prefix cache inside the `llama-server` process, so the cache state matters:

| cache state | what it measures | original v0.9.0 | current | total improvement |
|---|---|---:|---:|---:|
| **Cold cache** | first pass over the 14 requests on a fresh server (first prompt prefix cold; n-gram table has not seen the battery traffic) | 54.05 tok/s | 115.98 tok/s | **+114.6% (2.15×)** |
| **Warm cache** | mean of repeats 2-5 on the same server (n-gram table and prompt prefix warmed by the previous pass over the same battery) | 60.74 tok/s | 137.88 tok/s | **+127.0% (2.27×)** |
| **Hot cache** | one fixed prompt repeated: two warmups then five timed 200-token runs, temperature 0 (fully warm prompt and n-gram caches for that prompt) | 114.48 tok/s | 308.87 tok/s | **+169.8% (2.70×)** |

The five-repeat mean that earlier docs quoted (59.41 → 133.50 tok/s, +124.7%) mixes cold and warm cache and is not a first-pass number. Cold is the conservative first-pass speed, warm is repeated traffic within one server lifetime, and hot is the single-prompt ceiling; real household traffic sits between cold and warm depending on how often phrasing repeats. Methodology, per-change breakdown, and the hot-cache baseline note are in [Performance notes](docs/PERFORMANCE.md#cache-states-and-current-headline).

## Quick start

On a Jetson Orin Nano Super (8 GB) running JetPack 6.x (L4T r36.x, CUDA 12.6) with about 20 GB of free disk and network access:

```bash
git clone https://github.com/tweedge/smalltalk.git
cd smalltalk
sudo ./bootstrap.sh
```

The first build takes one to two hours. `bootstrap.sh` installs the build toolchain, CUDA 12.6, and cuDNN; builds llama.cpp, whisper.cpp, and ONNX Runtime into `/opt/smalltalk`; creates one pinned virtualenv; downloads the model files (LFM3, Kokoro, and whisper tiny.en) with SHA-256 checks into `/var/lib/smalltalk`; installs three systemd services with `MemorySwapMax=0`; sets the `MAXN_SUPER` power mode; waits for each service's self-test; and reboots. Re-running it is safe and idempotent.

Flags are `--skip-build`, `--no-reboot`, and `--force-jobs`. The build is RAM-bound: `JOBS=1` is the default and safe on 8 GB, `JOBS=2` is the tested maximum, and `JOBS>2` needs `--force-jobs` and a 16 GB board.

On a headless machine, `clean.sh` optionally removes the GNOME desktop and idle services. `bootstrap.sh` never calls it; run it with no arguments for a dry run, then add `--apply` to remove.

## Connect Home Assistant

- **Local OpenAI LLM:** `http://<jetson-ip>:8080/v1`, server type `llama.cpp`, API key blank. The model alias is `LFM3-1.7B-QAD-Q4_0`; confirm it with `curl http://<jetson-ip>:8080/v1/models`.
- **Wyoming STT:** `tcp://<jetson-ip>:10300`.
- **Wyoming TTS:** `tcp://<jetson-ip>:10210`, default voice `af_heart`. All 53 Kokoro voices work; prefixes are `a` (US English), `b` (UK English), `j` (Japanese), `z` (Chinese), `e` (Spanish), `f` (French), `h` (Hindi), `i` (Italian), and `p` (Brazilian Portuguese).

A quick check from the Jetson itself:

```bash
curl -s http://127.0.0.1:8080/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"LFM3-1.7B-QAD-Q4_0","messages":[{"role":"user","content":"Say hello."}]}'
```

## Common changes

Tuning lives in `/etc/smalltalk/llm.env`, `/etc/smalltalk/stt.env`, and `/etc/smalltalk/tts.env`. `bootstrap.sh` writes them once and preserves local edits on re-runs. The usual knobs are `KOKORO_VOICE` and `KOKORO_SPEED` in `tts.env`, and `REASONING_BUDGET` in `llm.env` (default 160 tokens). See [Configuration](docs/CONFIG.md) for every variable.

The LLM ships as one fixed configuration: LFM3-1.7B QAD-Q4_0 with a derived Q5_K tied embedding/output head, LiquidAI's official DFlash2-Q4_0 drafter with a derived draft-only Q4_0 output head, `draft-dflash2,ngram-mod` speculation (`SPEC_N_MAX=7`, `SPEC_NGRAM_MATCH=8`), 16k f16 KV context. The model shootout, RAM and power numbers, and rejected experiments are in [Performance notes](docs/PERFORMANCE.md).

```bash
journalctl -u smalltalk-llm -f       # logs
systemctl restart smalltalk-tts      # restart one service
```

## Where the rest lives

- [Operations](docs/OPERATIONS.md): service layout, day-2 commands, self-tests, troubleshooting.
- [Configuration](docs/CONFIG.md): every environment variable and bootstrap flag.
- [Performance notes](docs/PERFORMANCE.md): measurements, model shootout, RAM, power, rejected experiments.
- [Development](docs/DEVELOPMENT.md): build scripts, benchmarks, repository layout.
- [AGENTS.md](AGENTS.md): conventions and institutional knowledge for agents and contributors.

## License

MIT. This project is not affiliated with NVIDIA, LiquidAI, or the upstream projects it builds on. Model weights and those upstream projects keep their own licenses.

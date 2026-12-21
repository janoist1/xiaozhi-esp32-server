# Mikrobi local TTS service (Mac, Apple Silicon)

Small HTTP service that runs two Hungarian TTS engines on the Mac and streams raw PCM
to the voice server on the Raspberry Pi.

- `zonos`: [mlx-community/ZONOS3-Mini](https://huggingface.co/mlx-community/ZONOS3-Mini)
  (Apache-2.0) via `mlx-audio`, 44.1 kHz, built-in voices only (no cloning).
- `piper`: `hu_HU-imre-medium` from `rhasspy/piper-voices` via `piper-tts`, 22.05 kHz.

## Setup (once)

```bash
mkdir -p ~/.cache/mikrobi-tts && cd ~/.cache/mikrobi-tts
uv venv --python 3.12 venv
VIRTUAL_ENV=~/.cache/mikrobi-tts/venv uv pip install mlx-audio piper-tts aiohttp
venv/bin/python -c "from huggingface_hub import snapshot_download; snapshot_download('mlx-community/ZONOS3-Mini')"
venv/bin/python -m piper.download_voices --download-dir models/piper hu_HU-imre-medium
```

Tested with mlx-audio 0.6.12, mlx 0.32.5, piper-tts 1.9.2, aiohttp, Python 3.12.

## Run

```bash
./run-mac.sh                                  # foreground, port 8766
MIKROBI_TTS_TOKEN=secret ./run-mac.sh         # require "Authorization: Bearer secret"
nohup ./run-mac.sh > ~/.cache/mikrobi-tts/server.log 2>&1 &   # background
```

Default port is **8766** (8765 is taken by an unrelated process on the dev Mac);
override with `MIKROBI_TTS_PORT`. Other env vars are documented at the top of
`server.py` (`MIKROBI_TTS_ZONOS_VOICE`, `MIKROBI_TTS_ZONOS_BASE_RATE`,
`MIKROBI_TTS_ENGINES`, ...). `run-mac.sh` sets `HF_HUB_OFFLINE=1`.

## HTTP contract

| Method | Path | Result |
|---|---|---|
| GET | `/health` | `{"ok": true, "engines": ["zonos", "piper"]}` |
| GET | `/v1/voices` | `{"zonos": [27 ids], "piper": ["hu_HU-imre-medium"]}` |
| POST | `/v1/tts` | body `{"engine","text","voice","speed","language"}` → chunked raw s16le mono PCM, `Content-Type: audio/L16`, `X-Sample-Rate: 44100` (zonos) / `22050` (piper) |

- Errors are JSON `{"error": "..."}` with 400/401/413/500, always before any audio
  (headers are only sent once the first audio chunk exists).
- If a failure happens after audio started, the stream just ends early (logged).
- If the client disconnects, generation stops at the next chunk.
- `voice: null` → default (`liesel` for zonos). `speed` in [0.5, 2.0]; `< 1` is slower.
- With `MIKROBI_TTS_TOKEN` set, all endpoints (including `/health`) need the bearer token.
- Each engine has one dedicated worker thread: requests are serialized per engine
  (queued, not rejected); zonos and piper can run in parallel.

```bash
curl -s -X POST localhost:8766/v1/tts -H 'Content-Type: application/json' \
  -d '{"engine":"zonos","text":"Szia! Mikrobi vagyok.","voice":null,"speed":1.0,"language":"hu"}' \
  | ffplay -f s16le -ar 44100 -ch_layout mono -
```

## ZONOS3 and Hungarian

- ZONOS3 has **no language token**: the language is inferred from the text itself.
  `lang_code` in mlx-audio only selects the built-in text normalizer, which is disabled
  (`text_normalization=False`); numbers must arrive already spelled out.
- There is no Hungarian built-in voice. Built-in voices are per-language speaker
  embeddings (de, it, fr, pt, es, en, hi, te, zh, ko); there are no Czech/Polish ones.
  The speaker embedding carries the accent.
- `speed`: mlx-audio maps speed to the `speaking_rate` condition (UTF-8 bytes/s)
  against an English baseline of 15.19, which made Hungarian *faster* at speed 0.88.
  Measured unconditioned Hungarian ≈ 12–13 bytes/s, so the server uses
  `speaking_rate = 12.5 * speed` and leaves it unconditioned at speed 1.0.
  Measured on one sentence (median of 4): 0.88 → 7.97 s, 1.0 → 6.93 s, 1.15 → 6.07 s.

## Measured (M1 Pro, 2026-12-21)

Warm model, over HTTP on localhost, median of 3 runs. TTFA = time to first body byte.

| Engine / voice | Sentence | TTFA | Total | Audio | RTF |
|---|---|---|---|---|---|
| zonos liesel | s1 greeting | 215 ms | 1.65 s | 4.27 s | 0.40 |
| zonos liesel | s2 story | 195 ms | 2.72 s | 7.40 s | 0.38 |
| zonos liesel | s3 error | 201 ms | 2.44 s | 6.13 s | 0.39 |
| zonos liesel | s4 transit | 206 ms | 3.44 s | 9.07 s | 0.38 |
| zonos wolfgang | s1–s4 | 197–221 ms | 1.69–3.66 s | 5.4–10.2 s | 0.37–0.39 |
| piper imre | s1 | 30 ms | 0.09 s | 3.31 s | 0.03 |
| piper imre | s2 | 117 ms | 0.12 s | 4.78 s | 0.02 |
| piper imre | s3 | 75 ms | 0.14 s | 5.19 s | 0.03 |
| piper imre | s4 | 172 ms | 0.17 s | 7.27 s | 0.02 |

- **ZONOS TTFA after idle**: ~0.8–1.0 s when the GPU was idle for ≥2 s before the
  request (prefill goes from ~0.07 s to ~0.4–0.5 s; GPU clock ramp). Back-to-back
  requests get ~0.2 s. Expect ~0.8 s for the first sentence of a reply in practice.
- Piper synthesizes per sentence, so TTFA ≈ time to synthesize the first sentence.
- Concurrency: 3 parallel zonos requests are served one after another
  (TTFA 0.85 / 2.28 / 3.87 s); a parallel piper request was unaffected (0.18 s).
- Memory (physical footprint incl. Metal buffers, `vmmap -summary`): ~1.5–1.7 GB
  steady, 2.3 GB peak after the benchmark. `ps` RSS is misleading for MLX.
- Cold start (process start → `/health` answers, both engines loaded and warmed up,
  models in HF cache): 5.3–6.0 s.

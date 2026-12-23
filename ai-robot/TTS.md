# TTS: several engines, chosen per device

Code: `core/providers/tts/multi.py` (router), `core/providers/tts/engines.py` (engines),
`core/utils/hu_normalize.py` (Hungarian normalizer), `core/utils/tts_select.py` (selection + metrics),
`core/utils/tts_cache.py` (phrase cache), `plugins_func/functions/tts_voice.py` (voice command),
`core/admin/tts.py` (admin API). Tests: `tests/test_tts_multi.py`, `tests/test_hu_normalize.py`.
Measurements, licenses and prices: `docs/TTS.md` in the ai-robot repo.

## How it works

- `selected_module.TTS: MultiTTS` with `type: multi`. Until that switch the server runs exactly as before
  (`AzureTTS`, `type: azure`); nothing here changes the existing Azure provider except a log label.
  A device profile in `households.yaml` that pins `modules.TTS` overrides `selected_module` for that device:
  switch the profile to `MultiTTS` too, or that device keeps its pinned provider.
- The router reuses the Azure streaming worker (segmenting, per-sentence emotion, turn timing, abort,
  `robot_fx`, Opus) and only replaces `_post()`. Every segment:
  1. engine + voice for this device from `data/admin/tts_voices.json` (no entry: `default`);
  2. story mode (only a real tale, see "Starting a mode" in [KIDS_MODES.md](docs/KIDS_MODES.md)): tempo offset + the sentence pause (`story_mode.pause_ms`, 1000 ms now, admin Mese tab,
     `story_tempo` shifts it). SSML engines (Azure, Google WaveNet) get `<prosody>` + `<break>`; the others a
     speed factor and the pause as inserted silence;
  3. `hu_normalize` for engines with `normalize: true` (Piper, ZONOS3; Azure/Google read digits well);
  4. phrases of another language (`conn.foreign_speech`, set by the language mode) get their own `<lang>` part, only for an Azure
     voice called "Multilingual"; other engines read the plain text;
  5. short texts (<= `cache.max_chars`) from `data/tts_cache/` (sha1 of engine, voice, style, rate, text);
  6. first audio must arrive within the engine's `first_audio_timeout`, otherwise / on error the next
     engine in `fallback` (then `default`) speaks; logged as `TTS <engine> failed ...; falling back to piper`,
     and the failed engine is skipped for `cooldown_seconds`;
  7. one log line per segment: `TTS piper/hu_HU-imre-medium dev=..ee:ff chars=42 first=0.21s total=0.30s FALLBACK`
     and counters in `data/tts_metrics.json` (per day x device x engine: chars, segments, errors, fallbacks,
     cache hits, first-audio avg/max). The admin shows the last 31 days with a list-price cost estimate.
- Voice command: `tts_voice` (loaded only with the router): next / set (by name: "Imre", "Noémi") /
  default / list. Dev-only engines (Edge) are never offered. Stored per device like the admin choice.
- Admin Beállítások: engine + voice dropdowns per device, Mentés / Meghallgatás / Mese-minta (WAV made on the
  server), Vissza az alapra, usage table. Engine configs never reach the browser.

## Config keys (TTS.MultiTTS)

| key | default | meaning |
|---|---|---|
| `default` | first engine | engine for devices without a selection |
| `fallback` | the first `piper` engine | list, tried in order after the selected engine |
| `cooldown_seconds` | 60 | skip a failed engine this long |
| `cache` | `{enabled: true, max_chars: 60, max_files: 400, dir: data/tts_cache}` | phrase cache |
| `robot_fx`, `first_segment_min_chars`, `first_segment_force_chars`, `soft_segment_max_chars` | as `azure` | |
| `engines.<name>` | | engine config, see below |

Every engine: `type`, `label`, `voices` (`{id: name}` or `[{id, name}]`), `voice` (default voice), `rate`,
`pitch` (percent, the engine's own base), `normalize`, `first_audio_timeout`, `price_per_m`.

| type | keys | secret from |
|---|---|---|
| `azure` | `region`, `speak_lang` | `AZURE_SPEECH_KEY`, `AZURE_SPEECH_REGION` env (or `api_key`) |
| `google` | (voice name decides SSML: Chirp3-HD gets plain text) | `GOOGLE_TTS_API_KEY` env (or `api_key`) |
| `piper` | `model_dir` (sherpa-onnx VITS folder), `num_threads`, or `backend: http` + `url` | none |
| `zonos` | `url` of the local TTS service, `read_timeout` | `MIKROBI_TTS_TOKEN` env (or `token`) |
| `edge` | | none (dev only, no commercial license) |
| `openai` | `base_url`, `model` (gpt-4o-mini-tts), `instructions` | `OPENAI_API_KEY` env (or `api_key`) |
| `elevenlabs` | `model` (eleven_flash_v2_5), `voices` (account voice ids) | `ELEVENLABS_API_KEY` env (or `api_key`) |

Minimal Pi config (needs the user's approval, `.config.yaml` is not in git):

```yaml
selected_module:
  TTS: MultiTTS
TTS:
  MultiTTS:
    type: multi
    language: Hungarian
    output_dir: tmp/
    default: azure
    fallback: [piper]
    engines:
      azure: {type: azure, rate: <the AzureTTS rate>, voices: {hu-HU-NoemiNeural: Noémi, hu-HU-TamasNeural: Tamás}}
      piper: {type: piper, model_dir: data/tts/vits-piper-hu_HU-imre-medium, voices: {hu_HU-imre-medium: Imre}}
```

If `AzureTTS` has `robot_fx` or other segment keys, copy them to `MultiTTS`.

## Piper model on the Pi

No image change: sherpa-onnx is already in the image. The model (79 MB with espeak-ng-data) goes to the add-on
data folder (`/config/tts/` on the Pi = `data/tts/` in the container):

```bash
curl -L -o imre.tar.bz2 https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/vits-piper-hu_HU-imre-medium.tar.bz2
tar xjf imre.tar.bz2 && rm imre.tar.bz2   # -> vits-piper-hu_HU-imre-medium/
```

The model loads in the background when the router starts (about 2.5 s on the Mac) and runs one warm-up
sentence, so it is ready as a fallback.

## Local TTS service (ZONOS3-Mini, Piper over HTTP)

`ai-robot/tools/tts_server/` (README there): an HTTP service on the Mac (MLX). Contract:
`POST /v1/tts {engine, text, voice, speed, language}` -> raw 16-bit mono PCM, streamed, `X-Sample-Rate` header;
`GET /v1/voices`, `GET /health`. The Pi reaches it over the LAN (`url: http://<mac>:8766`); when the Mac sleeps
the router falls back to Piper after one connection error and skips ZONOS for `cooldown_seconds`.

## A/B samples

`ai-robot/tools/tts_samples.py --engines engines.yaml --out <dir> [--asr]`: the same 10 sentences with every
engine/voice, blind folders A, B, C..., `KEY.md`, `results.json` (first audio, total, optional Azure STT
character error rate as an intelligibility proxy).

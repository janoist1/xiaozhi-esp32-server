"""ai-robot: streaming "robot voice" effect for 16-bit mono PCM (used by tts_azure.py).

Stateful, so it can be fed the TTS stream chunk by chunk (call reset() between utterances):
  comb:  feedback comb filter y[n] = x[n] + fb*y[n-D]  -> metallic resonance at 1000/D_ms Hz
  ring:  ring modulation x * ((1-mix) + mix*sin(2*pi*f*t)) -> "Dalek" tremble
  crush: quantize to N bits -> slightly digital/gritty
Config (TTS section): robot_fx: {comb_ms, comb_fb, comb_mix, ring_hz, ring_mix, crush_bits, gain}
"""
import numpy as np


class RobotFx:
    def __init__(self, sample_rate=24000, comb_ms=0.0, comb_fb=0.5, comb_mix=0.5, ring_hz=0.0, ring_mix=0.3,
                 crush_bits=0, gain=1.0):
        self.sr = sample_rate
        self.d = int(sample_rate * comb_ms / 1000) if comb_ms else 0
        self.fb, self.comb_mix = float(comb_fb), float(comb_mix)
        self.ring_hz, self.ring_mix = float(ring_hz), float(ring_mix)
        self.crush = int(crush_bits or 0)
        self.gain = float(gain)
        self.reset()

    @classmethod
    def from_config(cls, cfg, sample_rate):
        if not cfg:
            return None
        keys = ("comb_ms", "comb_fb", "comb_mix", "ring_hz", "ring_mix", "crush_bits", "gain")
        return cls(sample_rate, **{k: cfg[k] for k in keys if k in cfg})

    def reset(self):
        self.hist = np.zeros(self.d, np.float32)  # last D output samples of the comb
        self.phase = 0.0
        self.tail = b""  # odd byte carried between chunks

    def process(self, pcm: bytes) -> bytes:
        pcm = self.tail + pcm
        if len(pcm) % 2:
            self.tail, pcm = pcm[-1:], pcm[:-1]
        else:
            self.tail = b""
        if not pcm:
            return b""
        x = np.frombuffer(pcm, np.int16).astype(np.float32) / 32768.0
        y = x
        if self.d:
            out = np.empty_like(x)
            buf = np.concatenate([self.hist, out])  # buf[i + d] = out[i]
            d = self.d
            for s in range(0, len(x), d):  # blocks of <= D samples are independent -> vectorized
                e = min(s + d, len(x))
                buf[d + s:d + e] = x[s:e] + self.fb * buf[s:e]
            wet = buf[d:]
            self.hist = buf[-d:].copy()
            y = (1 - self.comb_mix) * x + self.comb_mix * wet * (1 - self.fb)
        if self.ring_hz:
            t = self.phase + np.arange(len(y), dtype=np.float64) * (2 * np.pi * self.ring_hz / self.sr)
            self.phase = float((t[-1] + 2 * np.pi * self.ring_hz / self.sr) % (2 * np.pi)) if len(t) else self.phase
            y = y * ((1 - self.ring_mix) + self.ring_mix * np.sin(t)).astype(np.float32)
        if self.crush:
            q = float(2 ** (self.crush - 1))
            y = np.round(y * q) / q
        y = np.clip(y * self.gain, -1.0, 1.0)
        return (y * 32767).astype(np.int16).tobytes()

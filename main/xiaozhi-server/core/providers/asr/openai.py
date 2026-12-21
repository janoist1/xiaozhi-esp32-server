import asyncio
import time
import os
from config.logger import setup_logging
from typing import Optional, Tuple, List
from core.providers.asr.dto.dto import InterfaceType
from core.ota import consent
from core.providers.asr.base import ASRProviderBase

import requests
import wave
import numpy as np


def _normalize_wav(path: str, target_dbfs: float = -3.0, max_gain_db: float = 24.0) -> str:
    """ai-robot patch: the robot's mic records very quietly (peaks around -28 dBFS); boost to a target peak."""
    try:
        with wave.open(path, "rb") as w:
            params = w.getparams()
            pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32)
        peak = float(np.max(np.abs(pcm))) if pcm.size else 0.0
        if peak < 1:
            return path
        gain_db = min(max_gain_db, target_dbfs - 20 * np.log10(peak / 32768.0))
        if gain_db <= 0.5:
            return path
        out = np.clip(pcm * (10 ** (gain_db / 20)), -32768, 32767).astype(np.int16)
        norm_path = path[:-4] + "_norm.wav"
        with wave.open(norm_path, "wb") as w:
            w.setparams(params)
            w.writeframes(out.tobytes())
        logger.bind(tag=TAG).debug(f"ASR input normalized: +{gain_db:.1f} dB")
        return norm_path
    except Exception as e:
        logger.bind(tag=TAG).warning(f"normalize failed: {e}")
        return path

TAG = __name__
logger = setup_logging()

class ASRProvider(ASRProviderBase):
    def __init__(self, config: dict, delete_audio_file: bool):
        self.interface_type = InterfaceType.NON_STREAM
        self.api_key = config.get("api_key")
        self.api_url = config.get("base_url")
        self.model = config.get("model_name")
        # ai-robot patch: force the transcription language (short Hungarian clips were detected as Chinese)
        self.language = config.get("language")
        self.prompt = config.get("prompt")
        self.output_dir = config.get("output_dir")
        self.delete_audio_file = delete_audio_file

        os.makedirs(self.output_dir, exist_ok=True)

    def requires_file(self) -> bool:
        return True

    async def speech_to_text(self, opus_data: List[bytes], session_id: str, artifacts=None) -> Tuple[Optional[str], Optional[str]]:
        if artifacts is not None and consent.recognizing_reply.get():
            return await asyncio.to_thread(self._transcribe_consent, artifacts.file_path)

        file_path = None
        try:
            if artifacts is None:
                return "", None
            file_path = artifacts.file_path

            logger.bind(tag=TAG).info(f"file path: {file_path}")
            headers = {
                "Authorization": f"Bearer {self.api_key}",
            }

            # 使用data参数传递模型名称
            data = {
                "model": self.model
            }
            if self.language:
                data["language"] = self.language
            if self.prompt:
                data["prompt"] = self.prompt


            upload_path = _normalize_wav(file_path)
            with open(upload_path, "rb") as audio_file:  # 使用with语句确保文件关闭
                files = {
                    "file": audio_file
                }

                start_time = time.time()
                response = requests.post(
                    self.api_url,
                    files=files,
                    data=data,
                    headers=headers
                )
                logger.bind(tag=TAG).debug(
                    f"语音识别耗时: {time.time() - start_time:.3f}s | 结果: {response.text}"
                )

            if response.status_code == 200:
                text = response.json().get("text", "")
                return text, file_path
            else:
                raise Exception(f"API请求失败: {response.status_code} - {response.text}")

        except Exception as e:
            logger.bind(tag=TAG).error(f"语音识别失败: {e}")
            return "", None

    def _transcribe_consent(self, path):
        normalized_path = path[:-4] + "_norm.wav"
        try:
            headers = {"Authorization": f"Bearer {self.api_key}"}
            data = {"model": self.model}
            if self.language:
                data["language"] = self.language
            if self.prompt:
                data["prompt"] = self.prompt
            with open(_normalize_wav(path), "rb") as audio_file:
                response = requests.post(self.api_url, files={"file": audio_file}, data=data,
                                         headers=headers, timeout=(3, 8))
            response.raise_for_status()
            return response.json().get("text", ""), path
        except Exception as exc:
            logger.bind(tag=TAG).error(f"OTA ASR failed: {type(exc).__name__}")
            return "", None
        finally:
            try:
                os.unlink(normalized_path)
            except FileNotFoundError:
                pass
            except OSError as exc:
                logger.bind(tag=TAG).warning(f"ASR normalized file cleanup failed: {type(exc).__name__}")

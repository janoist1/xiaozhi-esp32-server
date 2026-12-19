"""Bound OpenAI calls before the provider is shared or wrapped for metering."""
import math

import httpx
import openai
from config.logger import setup_logging

TAG = __name__
logger = setup_logging()
DEFAULT_TIMEOUT = {"connect": 3, "read": 20, "write": 5, "pool": 2}


def _timeout(value):
    # Accept both upstream formats. A null phase would disable its timeout.
    phases = DEFAULT_TIMEOUT.copy()
    for name in phases:
        seconds = value.get(name) if isinstance(value, dict) else value
        if isinstance(seconds, (int, float)) and 0 < seconds < math.inf:
            phases[name] = seconds
    return httpx.Timeout(**phases)


def selected_llm_config(config):
    """The config entry of the selected LLM, or {} (never raises: hardening must not break a connection)."""
    try:
        return config["LLM"][config["selected_module"]["LLM"]] or {}
    except (KeyError, TypeError):
        return {}


def harden_llm_client(llm, llm_cfg):
    llm_cfg = llm_cfg if isinstance(llm_cfg, dict) else {}
    client = getattr(llm, "client", None)
    if not isinstance(client, openai.OpenAI):
        logger.bind(tag=TAG).debug("Skipping non-OpenAI LLM client")
        return

    timeout = _timeout(llm_cfg.get("timeout"))
    retries = llm_cfg.get("max_retries", 0)
    if not isinstance(retries, int) or retries < 0:
        retries = 0
    try:
        llm.client = client.with_options(max_retries=retries, timeout=timeout)
    except Exception as e:
        logger.bind(tag=TAG).debug(f"Cannot set LLM client options: {type(e).__name__}")
        return
    logger.bind(tag=TAG).info(f"LLM client timeout={timeout}, max_retries={retries}")

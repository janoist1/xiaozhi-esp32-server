"""Mikrobi's opt-in signed firmware distribution service."""


PREFIX = "/xiaozhi/ota/v1"
BOOTSTRAP_PREFIX = PREFIX + "/bootstrap/"


def create_ota(config, scopes=None):
    if (config.get("ota") or {}).get("enabled") is not True:
        return None
    from core.ota.store import OtaStore

    return OtaStore(config, scopes)

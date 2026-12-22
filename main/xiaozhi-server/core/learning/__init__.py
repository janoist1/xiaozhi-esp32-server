"""Learning mode: child profiles, topic hints and the lesson that steers ordinary chat turns."""


def settings(config):
    """The `learning` section. `learning: false` turns it off; anything else that is no mapping counts as off too."""
    value = (config or {}).get("learning")
    if value is None or value is True:
        return {}
    return value if isinstance(value, dict) else {"enabled": False}

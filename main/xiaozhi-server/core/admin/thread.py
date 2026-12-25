"""The thread of a conversation on the admin page (tab "Fonal"): the switch, and how the last days went. See ai-robot/docs/THREAD.md."""
from core import thread_settings, usage_machine
from core.thread_note import figures

DAYS = 14
MODES = {
    "off": ("Ki", "Robi csak a beszélgetés szövegéből dolgozik, jegyzet nélkül."),
    "watch": ("Csak figyel", "Készül a jegyzet, és az Előzményekben látszik, de Robi nem olvassa. Így is fogyaszt a keretből."),
    "on": ("Be", "Robi a jegyzetet is olvassa: a hiányzó részt kérdezi, és nem kéri kétszer egymás után, hogy mondják újra."),
}


def view():
    return {"mode": thread_settings.mode(), "modes": [{"name": name, "label": label, "note": note} for name, (label, note) in MODES.items()]}


def store(body):
    if set(body) != {"mode"} or not isinstance(body["mode"], str):
        raise ValueError("Unknown setting")
    thread_settings.store(body["mode"])


def days(service, config):
    """The figures of this robot's last days with turns, newest first. The gateway only knows what the keeper cost for the whole server."""
    dates = sorted(service.history.dates(), reverse=True)[:DAYS]
    costs = usage_machine.gateway(config, 60)[1].get("days", {}) if dates else {}
    found = []
    for day in dates:
        cost = (costs.get(day) or {}).get("purposes", {}).get("thread") or {}
        found.append({"date": day, **figures.of_day(service.history.read(day)), "usd": cost.get("usd")})
    return {"days": [day for day in found if day["turns"]]}

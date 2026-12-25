"""The owner's settings for the end of a turn (tab "Beszédvég"). Server-wide, see core/turn_settings.py."""
from statistics import median

from core import turn_settings, turn_stats

# In the order of the page: name -> (label, what it means).
SITUATIONS = {
    "talk": ("Beszélgetés", "Kérdés, köszönés, rövid kérés után."),
    "telling": ("Mesélés, hosszabb mondat", "Amikor a gyerek elmond valamit, és lehet, hogy folytatja."),
    "yes_no": ("Igen vagy nem", "Robi eldöntendő kérdést tett fel."),
    "quiz": ("Kvíz", "Kvízkérdés és nyelvi kör közben."),
    "riddle": ("Találós kérdés", "Találós kérdés és szókitaláló közben."),
    "lesson": ("Tanulás", "Tanulós kérdés, például fejszámolás után."),
    "game": ("Játék", "Lépés memóriában vagy amőbában."),
    "tale": ("Kérdés mese közben", "Robi a mesében kérdez valamit."),
}
WORDS = {
    "order": ("Teljes parancs", "Több szavas kérés, például „tedd fel a rénszarvast”."),
    "half_order": ("Hiányos parancs igen/nem kérdés után", "Nem derül ki, mire vonatkozik, például „tedd fel”."),
    "command": ("Rövid parancs", "Állj, hangerő, lámpa, „mondd újra”."),
    "answer": ("Helyes válasz", "Jó megfejtés, feladás vagy segítségkérés."),
    "guess": ("Rossz, de teljes tipp", "Egész válasz, csak nem az. Sosem hosszabb, mint a játék saját várakozása."),
    "move": ("Teljes lépés a táblán", "Egyértelmű mező, például „bal felső”."),
    "no": ("Egyetlen „nem”", "Eldöntendő kérdésre; gyakran jön utána magyarázat."),
    "thinking": ("Gondolkodás", "„Várj”, „ööö”, „gondolkodom” után."),
    "incomplete": ("Félbemaradt mondat", "Névelővel, kötőszóval vagy hiányzó résszel végződik."),
    "vocative": ("Megszólítás", "Csak a robot neve hangzott el, például „Robi”."),
    "empty": ("Hang szavak nélkül", "Hallatszik valami, de még nincs szöveg."),
    "failed": ("Hibás felismerés", "A beszédfelismerő megszakadt, a szöveg később jön."),
}
OTHER = {"filler": ("Várakozó mondat kezdete", "Ennyi csend után szólal meg a „Hm, gondolkodom”. A forduló vége után legalább 2,5 másodperc.")}
SWITCHES = {
    "overhear": ("Hallgatózás gondolkodás közben", "Amit a gyerek Robi első hangja előtt még hozzátesz, bekerül a Fonal jegyzetébe, és a következő válasznál számít. A választ nem kezdi újra. Csak bekapcsolt Fonallal működik, sima beszélgetésben. Közben a gomb megnyomása bezárja a beszélgetést."),
    "repair": ("Folytatás gondolkodás közben", "Ha a gyerek még Robi első hangja előtt folytatja, a két rész egy kérdés lesz, és Robi újrakezdi a választ. A hallgatózás mellett nem számít. Közben a gomb megnyomása bezárja a beszélgetést."),
    "adapt": ("Alkalmazkodó várakozás", "Aki közben továbbmondta, annak Robi abban a beszélgetésben hosszabban vár, legfeljebb 1,8-szor annyit."),
    "early": ("Előre gondolkodás", "Robi már a várakozás alatt elkezdi kitalálni a választ, és eldobja, ha a gyerek folytatja. Sima beszélgetésben gyorsít; az eldobott válasz is fogyaszt a keretből. Lent látszik, mennyit számít."),
    "words": ("Mondatvég zajban", "Ha körülötte mások beszélnek, nem vár csendre: akkor is válaszol, ha elfogytak a szavak. Ha elhangzott a neve, 1,2 másodperc után, különben 8 másodperctől és 1,6 másodperc után. Kikapcsolva zajban akár 30 másodpercig is várhat."),
    "doze": ("Elalvás, ha nem hozzá beszélnek", "Ha egymás után két mondat nem neki szólt, szó nélkül elalszik, és a nevére ébred. Csak bekapcsolt Fonallal működik, játék, tanulás és mese közben nem."),
}
WAITS = {**SITUATIONS, **WORDS, **OTHER}


def _params(config):
    """turn_end of the selected recogniser, or None if it does not end the turns itself."""
    name = (config.get("selected_module") or {}).get("ASR")
    entry = (config.get("ASR") or {}).get(name) or {}
    return entry.get("turn_end") or {} if entry.get("type", name) == "azure_stream" else None


def _seconds(ms):
    return round(ms / 1000, 2)


def view(config):
    params = _params(config)
    if params is None:
        return {"available": False}
    base, page = turn_settings.defaults(params)[0], turn_settings.chosen()
    base["early"] = config.get("early_start") is True

    def row(name, label, note):
        default = base["filler"] if name == "filler" else base["waits"][name]
        own = page.get("filler") if name == "filler" else page["waits"].get(name)
        low, high = turn_settings.limits(name)
        return {"name": name, "label": label, "note": note, "value": _seconds(default if own is None else own), "default": _seconds(default),
                "changed": own is not None, "min": _seconds(low), "max": _seconds(high)}

    return {"available": True,
            "groups": [{"title": title, "rows": [row(name, *text) for name, text in names.items()]}
                       for title, names in (("Mi a helyzet", SITUATIONS), ("Mit mondott", WORDS), ("Robi hangja", OTHER))],
            "switches": [{"name": name, "label": label, "note": note, "value": page.get(name, base[name]), "default": base[name], "changed": name in page}
                         for name, (label, note) in SWITCHES.items()]}


def _number(seconds):
    return f"{seconds:g}".replace(".", ",")


def problem(body):
    """What is wrong with a change in seconds, for the owner to read. None: nothing."""
    if not body or set(body) - {"waits", *SWITCHES} or not isinstance(body.get("waits", {}), dict):
        return "Ismeretlen beállítás."
    for name, value in body.get("waits", {}).items():
        if name not in WAITS:
            return "Ismeretlen beállítás."
        low, high = (ms / 1000 for ms in turn_settings.limits(name))
        if value is not None and (type(value) not in (int, float) or not low <= value <= high):
            return f"„{WAITS[name][0]}”: {_number(low)} és {_number(high)} másodperc közötti szám kell."
    if any(name in body and body[name] is not None and not isinstance(body[name], bool) for name in SWITCHES):
        return "A kapcsoló csak be- vagy kikapcsolt lehet."
    return None


def store(body):
    """body: {"waits": {name: seconds or None}, "repair": bool or None, "adapt": ...}, already checked with problem()."""
    waits = {name: None if value is None else round(value * 1000) for name, value in body.get("waits", {}).items()}
    change = {name: body[name] for name in SWITCHES if name in body}
    if "filler" in waits:
        change["filler"] = waits.pop("filler")
    turn_settings.store({**change, "waits": waits})


# --- The numbers of one household (core/turn_stats.py) ---------------------------------------------------------------------

_KINDS = {"complete": "Egyéb teljes mondat", "telling": SITUATIONS["telling"][0], **{name: label for name, (label, _) in WORDS.items()}}


def household(service):
    """As the recogniser counts."""
    return getattr(getattr(service, "scope", None), "household", None) or turn_stats.NO_HOUSEHOLD


def _waits(values):
    """How many, the median, and what nine of ten stay under, in seconds."""
    values = sorted(values)
    return {"turns": len(values), "median": round(median(values), 1) if values else None,
            "slow": round(values[int(0.9 * (len(values) - 1))], 1) if values else None}


def stats(house):
    data = turn_stats.read(house)
    rows = []
    for key, counts in data["counts"].items():
        situation, _, kind = key.partition("/")
        rows.append({"situation": SITUATIONS.get(situation, (situation,))[0], "kind": _KINDS.get(kind, kind), **counts})
    rows.sort(key=lambda row: (-row["cut"], -row["turns"]))
    early = data.get("early") or {}
    return {"early": {"on": _waits(early.get("on", ())), "off": _waits(early.get("off", ())), "drafts": early.get("drafts", 0), "used": early.get("used", 0)},
            "since": data["since"], "edges": list(turn_stats.PAUSES), "rows": rows}

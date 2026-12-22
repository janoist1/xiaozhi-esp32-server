"""ai-robot: what Mikrobi knows about the people in a household (storage and prompt text, no server imports).

Kept in one JSON file (default data/family.json), per household:
  {"households": {"home": {"members": [
      {"name": "Peti", "source": "introduced", "relation": "Anna öccse", "age": 7, "age_set": "2026-12-20",
       "facts": ["szereti a dínókat"], "heard": ["van egy kutyája"], "updated": "2026-12-20"}]}}}
"introduced" people are acquaintances; "heard" ones (and "heard" facts) were only talked about and stay
unconfirmed until an introduction. An introduction always wins over hearsay.
The family_memory tool writes it; the prompt gets render() as the <family> block at the start of each
conversation. Adults can edit the file by hand (it is re-read when it changes). Never commit it.
"""

import copy
import datetime as _dt
import json
import os
import re
import tempfile
import threading
import unicodedata

MAX_MEMBERS = 24
MAX_FACTS = 8
MAX_TEXT = 120
MAX_NAME = 40
INTRODUCED = "introduced"  # they introduced themselves, or were introduced to Mikrobi: an acquaintance
LANGUAGE = "learning_language"  # "en" or "de", chosen by the child in the language mode
HEARD = "heard"            # someone talked about them: remembered, but not an acquaintance yet


def _clean(text, limit):
    text = unicodedata.normalize("NFC", str(text or ""))
    text = re.sub(r"\s+", " ", text).strip().strip(".")
    return text[:limit].strip()


def _key(text):
    """Case- and accent-insensitive key for matching names and facts ("Péti" == "peti")."""
    text = unicodedata.normalize("NFD", _clean(text, 200).lower())
    return "".join(c for c in text if not unicodedata.combining(c))


def _today(today=None):
    return today or _dt.date.today()


def current_age(member, today=None):
    """The stored age moved forward by the whole years since it was said, or None."""
    age = member.get("age")
    if not isinstance(age, int):
        return None
    try:
        said = _dt.date.fromisoformat(member.get("age_set") or "")
    except ValueError:
        return age
    t = _today(today)
    years = t.year - said.year - ((t.month, t.day) < (said.month, said.day))
    return age + max(years, 0)


class FamilyStore:
    def __init__(self, path=None, *, scoped=False):
        self.scoped = scoped
        self.path = path or os.getenv("FAMILY_MEMORY_FILE") or "data/family.json"
        self._lock = threading.Lock()
        self.on_forget = None
        self.on_rename = None
        self._cache = (None, None)  # (mtime, data)

    # --- file ---------------------------------------------------------------
    def _check_path(self):
        if self.scoped and os.path.realpath(self.path) != os.path.abspath(self.path):
            raise ValueError("Symlink in family store")

    def _load(self):
        self._check_path()
        try:
            mtime = os.path.getmtime(self.path)
        except OSError:
            return {"households": {}}
        if self._cache[0] == mtime:
            return self._cache[1]
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            data = None
        if not isinstance(data, dict) or not isinstance(data.get("households"), dict):
            data = {"households": {}}
        self._cache = (mtime, data)
        return data

    def _save(self, data):
        self._check_path()
        folder = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(folder, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".family.", dir=folder)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        self._cache = (os.path.getmtime(self.path), data)

    def members(self, household):
        hh = self._load()["households"].get(household) or {}
        members = hh.get("members")
        return [m for m in members if isinstance(m, dict) and m.get("name")] if isinstance(members, list) else []

    def households(self):
        return list(self._load()["households"])

    def replace_member(self, household, original, member):
        """Admin edits replace one member atomically, sharing the tool's lock and limits."""
        def clean(value, limit):
            if not isinstance(value, str) or len(value.strip()) > limit:
                raise ValueError("Invalid text")
            return _clean(value, limit)

        name = clean(member["name"], MAX_NAME)
        relation = clean(member.get("relation", ""), MAX_TEXT)
        age = member.get("age")
        facts = member.get("facts", [])
        if not name or not isinstance(facts, list) or len(facts) > MAX_FACTS:
            raise ValueError("Invalid member")
        if age is not None and (type(age) is not int or not 0 <= age <= 120):
            raise ValueError("Invalid age")
        facts = [clean(f, MAX_TEXT) for f in facts]
        if not all(facts) or len({_key(f) for f in facts}) != len(facts):
            raise ValueError("Invalid facts")
        # Levels: "introduced" (acquaintance) or "heard" (only talked about), plus unconfirmed "heard" facts.
        source = member.get("source")
        if source not in (None, INTRODUCED, HEARD):
            raise ValueError("Invalid source")
        heard = member.get("heard")
        if heard is not None:
            if not isinstance(heard, list) or len(heard) > MAX_FACTS:
                raise ValueError("Invalid heard")
            heard = [clean(f, MAX_TEXT) for f in heard]
            keys = {_key(f) for f in facts}
            if not all(heard) or len({_key(f) for f in heard}) != len(heard) or keys & {_key(f) for f in heard}:
                raise ValueError("Invalid heard")
        with self._lock:
            data = copy.deepcopy(self._load())
            members = data["households"].setdefault(household, {}).setdefault("members", [])
            target = next((m for m in members if m["name"] == original), None)
            if original is not None and target is None:
                raise KeyError("member")
            if any(m is not target and _key(m["name"]) == _key(name) for m in members):
                raise ValueError("Duplicate name")
            if target is None:
                if len(members) >= MAX_MEMBERS:
                    raise ValueError("Too many members")
                target = {}
                members.append(target)
            day = _today().isoformat()
            if age is None:
                target.pop("age", None)
                target.pop("age_set", None)
                target.pop("age_verified", None)
            elif current_age(target) != age:
                # Only a new or changed age in the admin panel has known provenance.
                target.update(age=age, age_set=day, age_verified=True)
            target.update(name=name, relation=relation, facts=facts, updated=day)
            # A person the owner adds in the panel is an acquaintance unless marked otherwise.
            target["source"] = source or target.get("source") or INTRODUCED
            if heard is not None:
                if heard:
                    target["heard"] = heard
                else:
                    target.pop("heard", None)
            self._save_member(data, household, original, name)

    def _save_member(self, data, household, original, name):
        if original and original != name and self.on_rename:
            self.on_rename(household, original, name, lambda: self._save(data))
        else:
            self._save(data)

    # --- changes --------------------------------------------------------------
    def remember(self, household, name, relation="", age=None, fact="", source=HEARD, today=None):
        """Add or update one person. Returns (ok, short Hungarian status for the LLM).

        source=introduced (they introduced themselves or were introduced): the person becomes an acquaintance,
        relation/age are overwritten, the fact is confirmed. source=heard (someone talked about them): never
        overrides what an introduction said; facts go to the "heard" list until confirmed.
        """
        name = _clean(name, MAX_NAME)
        if not name:
            return False, "Hiányzik a név, nem mentettem semmit."
        source = INTRODUCED if source == INTRODUCED else HEARD
        relation, fact = _clean(relation, MAX_TEXT), _clean(fact, MAX_TEXT)
        try:
            age = int(age) if age not in (None, "") else None
        except (TypeError, ValueError):
            age = None
        if age is not None and not 0 <= age <= 120:
            age = None
        day = _today(today).isoformat()
        with self._lock:
            data = json.loads(json.dumps(self._load()))  # private copy
            hh = data["households"].setdefault(household, {})
            members = hh.get("members") if isinstance(hh.get("members"), list) else []
            hh["members"] = members
            member = next((m for m in members if isinstance(m, dict) and _key(m.get("name")) == _key(name)), None)
            if member is None:
                if len(members) >= MAX_MEMBERS:
                    return False, "Már túl sok embert jegyeztem meg, nem fér el több."
                member = {"name": name, "source": source, "facts": []}
                members.append(member)
            original = member["name"]
            primary = level(member) == INTRODUCED
            if source == INTRODUCED:
                member["source"] = INTRODUCED
                if _key(name) == _key(member["name"]):
                    member["name"] = name  # the person's own spelling wins
            overwrite = source == INTRODUCED or not primary
            if relation and (overwrite or not member.get("relation")):
                member["relation"] = relation
            if age is not None and (overwrite or not isinstance(member.get("age"), int)):
                member["age"], member["age_set"] = age, day
                member.pop("age_verified", None)
            facts = [f for f in member.get("facts") or [] if isinstance(f, str)]
            heard = [f for f in member.get("heard") or [] if isinstance(f, str)]
            if fact:
                if source == INTRODUCED:
                    heard = [f for f in heard if _key(f) != _key(fact)]  # confirmed now
                    if _key(fact) not in {_key(f) for f in facts}:
                        facts.append(fact)
                elif _key(fact) not in {_key(f) for f in facts + heard}:
                    heard.append(fact)
            member["facts"] = facts[-MAX_FACTS:]
            if heard:
                member["heard"] = heard[-MAX_FACTS:]
            else:
                member.pop("heard", None)
            member["updated"] = day
            self._save_member(data, household, original, member["name"])
        if level(member) == INTRODUCED:
            return True, f"Megjegyeztem, ismerős: {describe(member, today)}"
        return True, f"Megjegyeztem, de csak hallottam róla, még nem mutatkozott be: {describe(member, today)}"

    def set_language(self, household, name, language):
        """The foreign language a child learns with Mikrobi. A child known only from a learning profile gets an entry.

        False when nothing was stored."""
        if next((m for m in self.members(household) if _key(m["name"]) == _key(name)), None) is None:
            ok, _ = self.remember(household, name, source=INTRODUCED)
            if not ok:
                return False
        with self._lock:
            data = copy.deepcopy(self._load())
            member = next((m for m in data["households"][household]["members"] if _key(m.get("name")) == _key(name)), None)
            if member is None:
                return False  # A name longer than the store keeps.
            member[LANGUAGE] = language
            self._save(data)
            return True

    def forget(self, household, name, fact=""):
        """Forget one fact about a person (confirmed or heard), or the whole person when fact is empty."""
        name, fact = _clean(name, MAX_NAME), _clean(fact, MAX_TEXT)
        with self._lock:
            data = json.loads(json.dumps(self._load()))
            members = (data["households"].get(household) or {}).get("members")
            members = members if isinstance(members, list) else []
            member = next((m for m in members if isinstance(m, dict) and _key(m.get("name")) == _key(name)), None)
            if member is None:
                return False, f"{name or 'Őt'} nem ismerem, nincs mit elfelejteni."
            if not fact:
                members.remove(member)
                if self.on_forget:
                    self.on_forget(household, member["name"])
                self._save(data)
                return True, f"Elfelejtettem mindent, amit {member['name']} személyről tudtam."
            changed = False
            for field in ("facts", "heard"):
                items = member.get(field) or []
                keep = [f for f in items if _key(fact) not in _key(f)]
                changed |= len(keep) != len(items)
                member[field] = keep
            if not member.get("heard"):
                member.pop("heard", None)
            if not changed:
                return False, f"Ezt nem tudtam {member['name']} személyről, nincs mit elfelejteni."
            self._save(data)
            return True, f"Elfelejtettem. Most ennyit tudok: {describe(member)}"


def level(member):
    """introduced (an acquaintance) or heard; entries from before the levels count as introduced."""
    return HEARD if member.get("source") == HEARD else INTRODUCED


def describe(member, today=None):
    parts = [member.get("relation") or ""]
    age = current_age(member, today)
    if age is not None:
        parts.append(f"{age} éves")
    parts += [f for f in member.get("facts") or [] if isinstance(f, str)]
    heard = [f for f in member.get("heard") or [] if isinstance(f, str)]
    text = ", ".join(p for p in parts if p)
    if heard:
        text = (text + "; " if text else "") + "hallottam: " + ", ".join(heard)
    return f"{member['name']}: {text}" if text else member["name"]


def render(members, today=None):
    """Prompt lines: acquaintances first, then people Mikrobi only heard about."""
    lines = [f"- {describe(m, today)}" for m in members if level(m) == INTRODUCED]
    lines += [f"- (csak hallottam róla, még nem mutatkozott be) {describe(m, today)}"
              for m in members if level(m) == HEARD]
    return "\n".join(lines)

# The tool, digest worker and admin must serialize read-modify-write on the same store.
_stores = {}
_stores_lock = threading.Lock()


def configured_store(config):
    path = ((config.get("plugins") or {}).get("family_memory") or {}).get("file") or None
    with _stores_lock:
        if path not in _stores:
            _stores[path] = FamilyStore(path, scoped=bool(config.get('_scope_root')))
        return _stores[path]

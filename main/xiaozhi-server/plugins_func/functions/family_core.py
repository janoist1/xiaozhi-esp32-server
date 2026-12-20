"""ai-robot: what Mikrobi knows about the people in a household (storage and prompt text, no server imports).

Kept in one JSON file (default data/family.json), per household:
  {"households": {"home": {"members": [
      {"name": "Peti", "relation": "Anna öccse", "age": 7, "age_set": "2026-12-20",
       "facts": ["szereti a dínókat"], "updated": "2026-12-20"}]}}}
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
    def __init__(self, path=None):
        self.path = path or os.getenv("FAMILY_MEMORY_FILE") or "data/family.json"
        self._lock = threading.Lock()
        self._cache = (None, None)  # (mtime, data)

    # --- file ---------------------------------------------------------------
    def _load(self):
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
            elif current_age(target) != age:
                target.update(age=age, age_set=day)
            target.update(name=name, relation=relation, facts=facts, updated=day)
            self._save(data)

    # --- changes --------------------------------------------------------------
    def remember(self, household, name, relation="", age=None, fact="", today=None):
        """Add or update one person. Returns (ok, short Hungarian status for the LLM)."""
        name = _clean(name, MAX_NAME)
        if not name:
            return False, "Hiányzik a név, nem mentettem semmit."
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
                member = {"name": name, "facts": []}
                members.append(member)
            if relation:
                member["relation"] = relation
            if age is not None:
                member["age"], member["age_set"] = age, day
            if fact:
                facts = [f for f in member.get("facts") or [] if isinstance(f, str)]
                if _key(fact) not in {_key(f) for f in facts}:
                    facts.append(fact)
                member["facts"] = facts[-MAX_FACTS:]
            member["updated"] = day
            self._save(data)
        return True, f"Megjegyeztem: {describe(member, today)}"

    def forget(self, household, name, fact=""):
        """Forget one fact about a person, or the whole person when fact is empty."""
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
                self._save(data)
                return True, f"Elfelejtettem mindent, amit {member['name']} személyről tudtam."
            facts = member.get("facts") or []
            keep = [f for f in facts if _key(fact) not in _key(f)]
            if len(keep) == len(facts):
                return False, f"Ezt nem tudtam {member['name']} személyről, nincs mit elfelejteni."
            member["facts"] = keep
            self._save(data)
            return True, f"Elfelejtettem. Most ennyit tudok: {describe(member)}"


def describe(member, today=None):
    parts = [member.get("relation") or ""]
    age = current_age(member, today)
    if age is not None:
        parts.append(f"{age} éves")
    parts += [f for f in member.get("facts") or [] if isinstance(f, str)]
    text = ", ".join(p for p in parts if p)
    return f"{member['name']}: {text}" if text else member["name"]


def render(members, today=None):
    """Prompt lines, one per person ("- Peti: Anna öccse, 7 éves, szereti a dínókat")."""
    return "\n".join(f"- {describe(m, today)}" for m in members)


# The tool, digest worker and admin must serialize read-modify-write on the same store.
_stores = {}
_stores_lock = threading.Lock()


def configured_store(config):
    path = ((config.get("plugins") or {}).get("family_memory") or {}).get("file") or None
    with _stores_lock:
        if path not in _stores:
            _stores[path] = FamilyStore(path)
        return _stores[path]

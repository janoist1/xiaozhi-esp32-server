"""The learning mode exactly as it was before the children's modes, for `kids: {enabled: false}`.

Grades 1-8 only, no age from speech, no pre-school level, the first topic list."""
from core.kids.listener import family_of, heard, household_of, introduced
from core import voiceid
from plugins_func.functions import family_core

from . import catalog
from .first_topics import SUBJECTS as FIRST

LAST_GRADE = 8
TIPS = {"answer": "Never give away the answer in the reply that asks.", "miss": "second miss "}


def _grade(value):
    return value if value and value <= LAST_GRADE else None


def grade_in(text):
    return _grade(catalog.find_grade(text))


def bare_grade(text):
    return _grade(catalog.bare_grade(text))


def grade_for_age(age):
    return min(age - 6, LAST_GRADE) if isinstance(age, int) and age >= 7 else 1 if age == 6 else None


def topics(subject, grade):
    return FIRST[subject]["topics"][catalog.band(grade)]


def look_up(conn, services, text, speaker):
    """(household, name, certain, profile, grade)"""
    household = household_of(conn, services)
    if not household:
        return "", "", False, None, None
    profiles, family = services.learning.children(household), family_of(conn, services, household)
    names = [p["name"] for p in profiles] + [m["name"] for m in family]
    name, certain = introduced(text, names), True
    if not name:
        name, certain = heard(conn, speaker)
    if not name and len(profiles) == 1 and not voiceid.enabled(conn):
        name, certain = profiles[0]["name"], True
    key = family_core._key(name) if name else None
    profile = next((p for p in profiles if key and family_core._key(p["name"]) == key), None)
    member = next((m for m in family if key and family_core._key(m["name"]) == key), None)
    grade = grade_in(text) or _grade((profile or {}).get("grade"))
    if grade is None and member:
        grade = grade_for_age(family_core.current_age(member))
    return household, name, certain, profile, grade

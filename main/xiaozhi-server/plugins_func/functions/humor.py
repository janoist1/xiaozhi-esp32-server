"""Local catalog replies. Leave the tool registry free for external tools with the same names."""

from dataclasses import dataclass

from core.utils.humor import PickCommit, pick
from core.utils.story_mode import ends_sentence


@dataclass(frozen=True)
class CatalogReply:
    response: str
    commit: PickCommit | None = None


def tell_joke(conn, category=None, age=None, topic=None, *, _speaker=None):
    item, relaxed, commit = pick(conn, "jokes", category, age, topic, speaker=_speaker)
    if not item:
        return CatalogReply("Most nem találtam neked való viccet.")
    intro = "Erről most nincs viccem, mondok egy másikat. " if relaxed else ""
    pause = "\n" if ends_sentence(item["setup"]) else "…\n"
    return CatalogReply(f'{intro}{item["setup"]}{pause}{item["punchline"]}', commit)


def get_riddle(conn, category=None, age=None, topic=None, difficulty=None, *, _speaker=None, _band=None):
    item, relaxed, commit = pick(conn, "riddles", category, age, topic, difficulty, speaker=_speaker, band=_band)
    if not item:
        return CatalogReply("Most nem találtam neked való találós kérdést.")
    intro = "Erről most nincs találós kérdésem, mondok egy másikat. " if relaxed else ""
    return CatalogReply(intro + item["question"], commit)

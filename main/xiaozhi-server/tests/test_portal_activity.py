"""The numbers of the portal's first page."""
from collections import Counter
from datetime import date, timedelta

from core.portal import activity
from core.utils.history_store import HistoryStore


def turn(at, said="", mode=None, move=None, item="", tools=(), talk="a", user="Igen."):
    row = dict(ts=f"2026-12-20T10:{at // 60:02}:{at % 60:02}+01:00", session_id=talk, user=user, assistant=said, tools=[dict(name=n) for n in tools])
    return {**row, "kids": dict(mode=mode, move=move, item=item)} if mode else row


def test_kind():
    assert activity.kind(turn(0)) == "chat"
    assert activity.kind(turn(0, mode="game", item="chess")) == "chess"
    assert activity.kind(turn(0, mode="story", tools=["board_show"])) == "tale"
    assert activity.kind(turn(0, tools=["get_time", "self_bag_magic"])) == "bag"
    assert activity.kind(dict(turn(0), kids=dict(mode="something new"))) == "chat"


def test_lengths_stop_after_a_pause_and_between_talks():
    rows = [turn(0, "x" * 130), turn(20, "x" * 130), turn(900, "x" * 130), turn(1000, "x" * 13, talk="b")]
    assert activity.lengths(rows) == [20, 10 + activity.PAUSE, 10 + activity.LAST, 1 + activity.LAST]


def test_what_came_of_it():
    rows = [turn(0, mode="story", move="ask_age"), turn(10, mode="story"), turn(20, mode="story"), turn(30, mode="riddle", move="get_riddle"),
            turn(40, mode="riddle", move="correct"), turn(50, mode="quiz", move="quiz"), turn(60, mode="game", move="game", item="memory"),
            turn(70, mode="game", move="game", item="chess"), turn(80, mode="game", move="game_move", item="chess"), turn(90, tools=["board_show"])]
    made = activity.summary(rows)["made"]
    assert {k: v for k, v in made.items() if v} == dict(tale=1, riddle=1, solved=1, quiz=1, game=1, chess=1, drawing=1)
    assert activity.results(made, 2)[1] == dict(count=2, name="találós és kvízkérdés", more="1 jó megfejtéssel")
    assert activity.results(Counter(), 0) == []


def test_curious_questions():
    def curious(text):
        return activity.summary([turn(0, user=text)])["made"]["question"]
    for text in ("Miért kék az ég?", "Robi, mi az a vulkán?", "Milyen messze van a Hold?", "És hogyan működik a repülő?"):
        assert curious(text), text
    for text in ("Miért?", "Miért nem hallasz?", "Mennyi az idő?", "Mesélj!", "Mit tudsz?"):
        assert not curious(text), text


def test_overview_and_ideas():
    today = date(2026, 12, 25)
    days = {"2026-12-01": "story", "2026-12-24": "riddle", "2026-12-26": "quiz"}
    found = activity.overview(lambda d: activity.summary([turn(0, "x" * 1300, mode=days[d])]), list(days), 0, today)
    assert [d["minutes"] for d in found["days"]] == [0, 0, 0, 0, 0, 2, 0] and found["days"][-1]["date"] == "2026-12-25"
    assert found["together"] == 2 and [r["name"] for r in found["week"]] == ["Találós kérdés"] and len(found["ever"]) == 2
    assert found["since"] == "2026-12-01"
    assert len(found["ideas"]) == 2 and all(i["fresh"] for i in found["ideas"])
    assert found["ideas"] != activity.overview(None, [], 0, today + timedelta(days=2))["ideas"]
    everything = Counter(dict.fromkeys(activity.IDEAS, 9))
    assert activity.ideas(everything - Counter(quiz=8), everything, today)[0] == dict(name="Kvíz", say="Játsszunk kvízt!", fresh=False)
    assert activity.overview(None, [], 0, today)["since"] is None


def test_long_list_is_folded():
    rows = activity.split(Counter({what: 600 - i for i, what in enumerate(activity.NAMES)}))
    assert len(rows) == activity.ROWS and rows[-1]["name"] == "Egyéb" and rows[-1]["minutes"] == 39


def test_digest_follows_the_file(tmp_path):
    store = HistoryStore(dict(history=dict(dir=str(tmp_path))))
    calls = []

    def count(rows):
        calls.append(1)
        return len(rows)
    try:
        for n in (1, 2):
            store.append(dict(ts="2026-12-20T10:00:00+01:00", id=str(n), user="a", assistant="b"))
            store.pending.join()
            assert store.digest("2026-12-20", "k", count) == store.digest("2026-12-20", "k", count) == n
        assert len(calls) == 2
        store.delete_matching("2026-12-20", lambda r: r["id"] == "1")
        assert store.digest("2026-12-20", "k", count) == 1
        store.delete_all()
        assert store.digest("2026-12-20", "k", count) == 0
    finally:
        store.close()

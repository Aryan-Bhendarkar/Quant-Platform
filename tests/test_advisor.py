"""The morning advisor: one web-search opinion a day, logged, scored later, never traded."""

import ast
import json
import subprocess
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import polars as pl
import pytest

from pipelines import advisor
from pipelines.news import news_job
from qp.data import announcements as ann
from qp.data.calendar import IST
from qp.llm import claude

MORNING = datetime(2026, 12, 14, 7, 30, tzinfo=IST)  # a Monday
LIST = ["AAA", "BBB", "CCC"]
EVENING = datetime(2026, 12, 14, 19, 30, tzinfo=IST)
SUNDAY = datetime(2026, 12, 13, 7, 30, tzinfo=IST)


def pick(symbol: str, stance: str = "buy", horizon: int = 5) -> dict[str, Any]:
    return {
        "symbol": symbol,
        "stance": stance,
        "horizon_sessions": horizon,
        "confidence": 0.6,
        "reason": "order book grew",
        "sources": ["https://x.test/a"],
    }


class Model:
    def __init__(self, picks: list[dict[str, Any]] | None = None, searches: int = 1) -> None:
        self.picks = [pick("AAA")] if picks is None else picks
        self.searches = searches
        self.calls: list[dict[str, Any]] = []

    def __call__(self, argv: list[str], **kwargs: Any) -> "subprocess.CompletedProcess[str]":
        self.calls.append({"argv": argv, **kwargs})
        body = {
            "structured_output": {"picks": self.picks, "research_next": ["check AAA debt"]},
            "modelUsage": {"m": {"webSearchRequests": self.searches}},
            "duration_ms": 5,
        }
        return subprocess.CompletedProcess(argv, 0, json.dumps(body), "")


@pytest.fixture(autouse=True)
def _claude_on_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(claude.shutil, "which", lambda _: "claude")


def run(tmp_path: Path, model: Model, now: datetime = MORNING) -> str:
    with ann.NewsStore(tmp_path / "state.duckdb") as store:
        return advisor.advise(store, tmp_path, LIST, now=now, cap=80, runner=model)


def note(tmp_path: Path) -> dict[str, Any]:
    path = tmp_path / "reports" / "advisor" / f"{MORNING.date()}.json"
    return dict(json.loads(path.read_text(encoding="utf-8")))


def test_a_morning_run_writes_the_opinion_once(tmp_path: Path) -> None:
    model = Model()
    assert run(tmp_path, model) == "1 pick(s)"
    assert run(tmp_path, model, MORNING + timedelta(hours=1)) == "already stored"
    assert len(model.calls) == 1
    assert note(tmp_path)["picks"] == [pick("AAA")]
    assert "check AAA debt" in (tmp_path / "reports" / "advisor" / "latest.md").read_text(
        encoding="utf-8"
    )
    with ann.NewsStore(tmp_path / "state.duckdb") as store:
        assert store.read_calls_on(MORNING.date()) == 1  # inside the daily call cap


@pytest.mark.parametrize(
    "now",
    [MORNING.replace(hour=19), MORNING - timedelta(days=1)],  # evening, Sunday
)
def test_it_speaks_only_on_weekday_mornings(tmp_path: Path, now: datetime) -> None:
    model = Model()
    assert run(tmp_path, model, now) == "not a weekday morning"
    assert model.calls == []


def test_only_the_date_and_the_public_list_are_sent(tmp_path: Path) -> None:
    model = Model()
    run(tmp_path, model)
    sent = json.loads(model.calls[0]["input"])
    assert sent == {"date": "2026-12-14", "symbols": LIST}


def test_a_symbol_off_the_list_and_a_malformed_pick_are_dropped(tmp_path: Path) -> None:
    run(tmp_path, Model([pick("ZZZ"), pick("BBB") | {"confidence": 7}, pick("CCC")]))
    assert [p["symbol"] for p in note(tmp_path)["picks"]] == ["CCC"]


def test_an_opinion_without_a_web_search_is_refused(tmp_path: Path) -> None:
    with pytest.raises(claude.ClaudeError):
        run(tmp_path, Model(searches=0))
    assert not (tmp_path / "reports").exists()


def prices(days: list[date], paths: dict[str, list[tuple[float, float]]]) -> pl.DataFrame:
    rows = [
        (symbol, day, opened, closed)
        for symbol, path in paths.items()
        for day, (opened, closed) in zip(days, path, strict=True)
    ]
    return pl.DataFrame(rows, schema=["symbol", "date", "open", "close"], orient="row")


DAYS = [date(2026, 12, 14) + timedelta(days=i) for i in range(4)]  # Mon..Thu


def test_a_pick_is_scored_from_the_next_open_against_the_list_s_median() -> None:
    made = {"date": "2026-12-14", "symbols": LIST, "picks": [pick("AAA", horizon=2)]}
    table = prices(
        DAYS,
        {
            "AAA": [(50, 50), (100, 105), (105, 110), (110, 999)],
            "BBB": [(10, 10), (10, 10), (10, 10.2), (10, 10)],
            "CCC": [(20, 20), (20, 20), (20, 20), (20, 20)],
        },
    )
    [row] = advisor.score([made], table).to_dicts()
    assert row["entry"] == DAYS[1]  # never the day the pick was made
    assert row["exit"] == DAYS[2]
    assert row["pick_return"] == pytest.approx(0.10)
    assert row["list_median"] == pytest.approx(0.02)
    assert row["score"] == pytest.approx(0.10 - 0.02 - advisor.ROUND_TRIP_COST)


def test_an_avoid_scores_when_the_name_lags_and_a_watch_is_not_scored() -> None:
    made = {
        "date": "2026-12-14",
        "symbols": LIST,
        "picks": [pick("BBB", "avoid", 1), pick("CCC", "watch", 1)],
    }
    table = prices(
        DAYS,
        {
            "AAA": [(10, 10)] * 3 + [(10, 10)],
            "BBB": [(10, 10), (10, 9), (9, 9), (9, 9)],
            "CCC": [(10, 10)] * 4,
        },
    )
    [row] = advisor.score([made], table).to_dicts()
    assert (row["symbol"], row["score"]) == ("BBB", pytest.approx(0.10))


def test_a_pick_not_yet_due_is_left_out_and_a_suspect_move_is_named_not_scored() -> None:
    made = {
        "date": "2026-12-14",
        "symbols": LIST,
        "picks": [pick("AAA", horizon=20), pick("BBB", horizon=2)],
    }
    table = prices(
        DAYS,
        {
            "AAA": [(10, 10)] * 4,
            "BBB": [(10, 10), (10, 10), (5, 5), (5, 5)],
            "CCC": [(10, 10)] * 4,
        },
    )
    rows = advisor.score([made], table).to_dicts()
    # the one not yet due is left out; the suspect one is listed, not quietly dropped
    assert [(r["symbol"], r["status"], r["score"]) for r in rows] == [("BBB", "suspect_move", None)]


class NoFilings:
    def get_json(self, url: str) -> list[dict[str, Any]]:
        return []


def test_the_news_job_runs_it_and_keeps_a_call_for_it(tmp_path: Path) -> None:
    job = news_job(
        tmp_path,
        latest=lambda: date(2026, 12, 11),
        symbols=lambda _: LIST,
        transport=NoFilings,
        now=lambda: MORNING,
        runner=Model(),
        feed_get=lambda _: b'<?xml version="1.0"?><rss version="2.0"><channel/></rss>',
        advise=True,
    )
    job()
    assert note(tmp_path)["picks"] == [pick("AAA")]


def test_a_pick_with_no_price_is_named_not_dropped() -> None:
    made = {"date": "2026-12-14", "symbols": LIST, "picks": [pick("AAA", horizon=2)]}
    table = prices(DAYS, {"BBB": [(10, 10)] * 4, "CCC": [(10, 10)] * 4})
    [row] = advisor.score([made], table).to_dicts()
    assert (row["status"], row["score"]) == ("missing_price", None)


def test_a_used_up_cap_is_silent_once_the_opinion_is_stored(tmp_path: Path) -> None:
    run(tmp_path, Model())
    with ann.NewsStore(tmp_path / "state.duckdb") as store:
        for _ in range(80):
            store.record_read_call("AAA", MORNING)
    assert run(tmp_path, Model(), MORNING.replace(hour=19)) == "not a weekday morning"
    assert run(tmp_path, Model(), MORNING + timedelta(hours=1)) == "already stored"


def test_a_used_up_cap_stops_the_call(tmp_path: Path) -> None:
    with ann.NewsStore(tmp_path / "state.duckdb") as store:
        for _ in range(80):
            store.record_read_call("AAA", MORNING)
    model = Model()
    with pytest.raises(claude.ClaudeError, match="cap"):
        run(tmp_path, model)
    assert model.calls == []


def test_a_report_that_could_not_be_written_is_tried_again(tmp_path: Path) -> None:
    (tmp_path / "reports").write_text("in the way", encoding="utf-8")
    with pytest.raises(OSError):
        run(tmp_path, Model())
    (tmp_path / "reports").unlink()
    assert run(tmp_path, Model(), MORNING + timedelta(hours=1)) == "1 pick(s)"


def test_one_pick_a_symbol_contradictions_dropped_and_five_a_stance(tmp_path: Path) -> None:
    names = [f"S{i}" for i in range(8)]
    said = [pick("AAA"), pick("AAA"), pick("BBB"), pick("BBB", "avoid")]
    said += [pick(n, "watch") for n in names]
    with ann.NewsStore(tmp_path / "state.duckdb") as store:
        advisor.advise(store, tmp_path, [*LIST, *names], now=MORNING, cap=80, runner=Model(said))
    kept = [(p["symbol"], p["stance"]) for p in note(tmp_path)["picks"]]
    assert kept == [("AAA", "buy"), *((n, "watch") for n in names[:5])]


def test_an_answer_with_no_usable_pick_is_refused(tmp_path: Path) -> None:
    with pytest.raises(claude.ClaudeError):
        run(tmp_path, Model([pick("ZZZ")]))


def test_a_run_already_long_skips_the_opinion(tmp_path: Path) -> None:
    model = Model()
    job = news_job(
        tmp_path,
        latest=lambda: date(2026, 12, 11),
        symbols=lambda _: LIST,
        transport=NoFilings,
        now=lambda: MORNING,
        runner=model,
        feed_get=lambda _: b'<?xml version="1.0"?><rss version="2.0"><channel/></rss>',
        run_age=lambda: 21 * 60.0,
        advise=True,
    )
    assert "advisor failed" in job()
    assert not (tmp_path / "reports" / "advisor").exists()


def test_a_long_run_is_silent_when_no_opinion_was_due(tmp_path: Path) -> None:
    with ann.NewsStore(tmp_path / "state.duckdb") as store:

        def ask(now: datetime) -> str:
            return advisor.advise(
                store, tmp_path, LIST, now=now, cap=80, too_late=True, runner=Model()
            )

        assert ask(EVENING) == "not a weekday morning"
        advisor.advise(store, tmp_path, LIST, now=MORNING, cap=80, runner=Model())
        assert ask(MORNING) == "already stored"


def test_the_advisor_cannot_reach_execution() -> None:
    tree = ast.parse(Path(advisor.__file__).read_text(encoding="utf-8"))
    imported = [n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
    imported += [a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names]
    assert not [m for m in imported if m.startswith("qp.execution")]

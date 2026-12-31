"""Client for NSE's bhavcopy MCP server, and the nightly close cross-check. No network.

Fixtures in tests/fixtures/nse_mcp/ keep the recorded response shapes; their values are made up.
"""

import json
from datetime import date, datetime
from pathlib import Path
from typing import Any

import polars as pl
import pytest

from pipelines.steps import default_steps
from qp.data import nse_mcp
from qp.data.calendar import IST
from qp.data.nse_mcp import NseMcp, NseMcpError, check_closes
from qp.data.store import import_file
from test_prices import NEW_HEADER, NEW_ROW, write

FIXTURES = Path(__file__).parent / "fixtures" / "nse_mcp"
TODAY = date(2030, 1, 6)
SESSION = date(2030, 1, 3)


def recorded(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def envelope(payload: Any, *, is_error: bool = False) -> dict[str, Any]:
    text = payload if isinstance(payload, str) else json.dumps(payload)
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {"isError": is_error, "content": [{"type": "text", "text": text}]},
    }


class Transport:
    """Answers by tool name; records every request body."""

    def __init__(self, replies: dict[str, Any]) -> None:
        self.replies = replies
        self.bodies: list[dict[str, Any]] = []

    def __call__(self, url: str, body: dict[str, Any]) -> Any:
        self.bodies.append(body)
        reply = self.replies[body["params"]["name"]]
        if isinstance(reply, Exception):
            raise reply
        return reply


def client(transport: Any, tmp: Path | None = None, sleeps: list[float] | None = None) -> NseMcp:
    ticks = iter(float(n) for n in range(10_000))
    return NseMcp(
        tmp,
        transport=transport,
        clock=lambda: next(ticks),
        sleep=(sleeps if sleeps is not None else []).append,
        today=lambda: TODAY,
    )


def test_stock_history_keeps_only_eq_rows() -> None:
    transport = Transport({"get_stock_history": recorded("stock_history")})
    frame = client(transport).stock_history("AAA", end=SESSION, months=1)
    assert frame["series"].unique().to_list() == ["EQ"]
    assert frame.select("date", "close", "volume").rows() == [
        (date(2030, 1, 2), 101.05, 1000),
        (date(2030, 1, 3), 102.4, 1500),
    ]
    assert transport.bodies[0]["method"] == "tools/call"
    assert transport.bodies[0]["params"] == {
        "name": "get_stock_history",
        "arguments": {"symbol": "AAA", "months": 1, "endDate": "2030-01-03"},
    }


def test_limits_per_call_are_enforced_before_any_request() -> None:
    transport = Transport({})
    api = client(transport)
    with pytest.raises(NseMcpError, match="3 months"):
        api.stock_history("AAA", end=SESSION, months=4)
    with pytest.raises(NseMcpError, match="50"):
        api.bulk_quote([f"S{n}" for n in range(51)])
    assert transport.bodies == []


@pytest.mark.parametrize("tool", ["force_gc", "get_something_new"])
def test_only_listed_read_tools_can_be_called(tool: str) -> None:
    transport = Transport({})
    with pytest.raises(NseMcpError, match="not allowed"):
        client(transport).call(tool, {})
    assert transport.bodies == []


def test_calls_are_at_most_one_per_second() -> None:
    sleeps: list[float] = []
    api = client(Transport({"get_market_breadth": envelope({"advances": 1})}), sleeps=sleeps)
    for day in (1, 2, 3):
        api.market_breadth(date(2030, 1, day))
    assert sleeps and all(0 < pause <= nse_mcp.MIN_INTERVAL for pause in sleeps)


def test_network_errors_are_retried_with_backoff_then_reported() -> None:
    attempts: list[int] = []

    def flaky(url: str, body: dict[str, Any]) -> Any:
        attempts.append(1)
        if len(attempts) < 3:
            raise OSError("reset")
        return envelope({"advances": 5})

    sleeps: list[float] = []
    assert client(flaky, sleeps=sleeps).market_breadth(SESSION) == {"advances": 5}
    assert [s for s in sleeps if s >= 1] == list(nse_mcp.RETRY_WAITS[:2])

    def down(url: str, body: dict[str, Any]) -> Any:
        raise OSError("down")

    with pytest.raises(NseMcpError, match="unreachable"):
        client(down).market_breadth(SESSION)


def test_tool_errors_are_reported() -> None:
    api = client(Transport({"get_market_mood": envelope("no data", is_error=True)}))
    with pytest.raises(NseMcpError, match="no data"):
        api.market_mood(SESSION)
    rpc = client(
        Transport({"get_market_mood": {"jsonrpc": "2.0", "id": 1, "error": {"message": "bad"}}})
    )
    with pytest.raises(NseMcpError, match="bad"):
        rpc.market_mood(SESSION)


def test_corporate_action_lookup_failures_are_errors_not_empty() -> None:
    api = client(Transport({"get_corporate_actions": envelope({"error": "NSE lookup failed"})}))
    with pytest.raises(NseMcpError, match="lookup failed"):
        api.corporate_actions("AAA", date(2029, 1, 1), SESSION)


def test_corporate_actions_follow_the_recorded_shape() -> None:
    reply = {
        "symbol": "AAA",
        "count": 1,
        "actions": [
            {
                "exDate": "2030-01-02",
                "actionType": "BONUS",
                "purpose": "Bonus 1:1",
                "adjustmentFactor": 0.5,
            }
        ],
    }
    api = client(Transport({"get_corporate_actions": envelope(reply)}))
    actions = api.corporate_actions("AAA", date(2029, 1, 1), SESSION)
    assert actions == reply["actions"]


def test_past_dated_answers_are_cached_and_latest_ones_are_not(tmp_path: Path) -> None:
    first = Transport(
        {"get_stock_history": recorded("stock_history"), "get_bulk_quote": recorded("bulk_quote")}
    )
    api = client(first, tmp_path)
    api.stock_history("AAA", end=SESSION, months=1)
    api.bulk_quote(["AAA"])
    down = Transport({"get_stock_history": OSError("down"), "get_bulk_quote": OSError("down")})
    again = client(down, tmp_path)
    assert again.stock_history("AAA", end=SESSION, months=1).height == 2  # from the cache
    with pytest.raises(NseMcpError):
        again.bulk_quote(["AAA"])  # "latest" answers change: never cached
    assert len(down.bodies) == 3  # one bulk-quote call, retried


def stored(close: float = 102.4, volume: int = 1500) -> pl.DataFrame:
    return pl.DataFrame({"symbol": ["AAA"], "close": [close], "volume": [volume]})


def test_matching_closes_pass() -> None:
    api = client(Transport({"get_bulk_quote": recorded("bulk_quote")}))
    report = check_closes(api, stored(), SESSION)
    assert (report.checked, report.mismatches, report.unverified) == (1, {}, [])


@pytest.mark.leakage
def test_a_bulk_quote_mismatch_is_rechecked_on_eq_history_before_failing() -> None:
    bulk = recorded("bulk_quote")
    text = bulk["result"]["content"][0]["text"].replace("102.4", "5.0")  # another series' quote
    bulk["result"]["content"][0]["text"] = text
    api = client(
        Transport({"get_bulk_quote": bulk, "get_stock_history": recorded("stock_history")})
    )
    report = check_closes(api, stored(), SESSION)
    assert report.mismatches == {}
    assert report.checked == 1


@pytest.mark.leakage
def test_a_confirmed_mismatch_is_reported() -> None:
    api = client(
        Transport(
            {
                "get_bulk_quote": recorded("bulk_quote"),
                "get_stock_history": recorded("stock_history"),
            }
        )
    )
    report = check_closes(api, stored(close=110.0), SESSION)
    assert report.mismatches == {"AAA": (110.0, 102.4)}


NO_HISTORY = envelope({"symbol": "X", "data": []})


@pytest.mark.leakage
def test_quotes_for_another_day_missing_or_unknown_are_rechecked_then_unverified() -> None:
    bulk = recorded("bulk_quote")  # AAA ok, OLD for another day, NONE "not found"
    api = client(Transport({"get_bulk_quote": bulk, "get_stock_history": NO_HISTORY}))
    frame = pl.DataFrame(
        {
            "symbol": ["AAA", "GONE", "NONE", "OLD"],
            "close": [102.4, 1.0, 1.0, 50.0],
            "volume": [1500, 1, 1, 100],
        }
    )
    report = check_closes(api, frame, SESSION)
    assert report.checked == 1
    assert sorted(report.unverified) == ["GONE", "NONE", "OLD"]  # GONE: absent from the reply
    assert report.status == "incomplete"


@pytest.mark.leakage
def test_nothing_checked_is_never_ok() -> None:
    api = client(
        Transport({"get_bulk_quote": envelope({"quotes": []}), "get_stock_history": NO_HISTORY})
    )
    report = check_closes(api, stored(), SESSION)
    assert (report.checked, report.status) == (0, "incomplete")


def test_volume_only_differences_are_warnings() -> None:
    api = client(
        Transport(
            {
                "get_bulk_quote": recorded("bulk_quote"),
                "get_stock_history": recorded("stock_history"),
            }
        )
    )
    report = check_closes(api, stored(volume=1400), SESSION)
    assert (report.status, report.volume_only, report.mismatches) == ("ok", ["AAA"], {})


def test_malformed_replies_are_check_errors() -> None:
    weird = {"jsonrpc": "2.0", "id": 1, "result": {"content": "oops"}}
    with pytest.raises(NseMcpError):
        client(Transport({"get_market_mood": weird})).market_mood(SESSION)


def test_error_answers_are_not_cached_and_corrupt_cache_is_ignored(tmp_path: Path) -> None:
    failed = Transport({"get_corporate_actions": envelope({"error": "NSE lookup failed"})})
    with pytest.raises(NseMcpError):
        client(failed, tmp_path).corporate_actions("AAA", date(2029, 1, 1), SESSION)
    assert list(tmp_path.glob("*.json")) == []
    ok = Transport({"get_stock_history": recorded("stock_history")})
    client(ok, tmp_path).stock_history("AAA", end=SESSION, months=1)
    (cached,) = tmp_path.glob("*.json")
    cached.write_text("{broken", encoding="utf-8")
    assert client(ok, tmp_path).stock_history("AAA", end=SESSION, months=1).height == 2


def nse_step(data: Path, transport: Any) -> Any:
    steps = default_steps(
        data,
        nse=lambda: client(transport, data / "cache"),
        etfs=[],
        previous_session=lambda day: SESSION,
        now=lambda: datetime(2030, 1, 6, 19, 30, tzinfo=IST),
    )
    run = next(s for s in steps if s.name == "nse_check").run
    assert run is not None
    return run


def seed(data: Path, close: str, also: str | None = None) -> None:
    """A bhavcopy for SESSION: AAA at `close`, volume 1500; `also` at the right close 102.40."""

    def row(symbol: str, value: str) -> str:
        return (
            NEW_ROW.replace("2026-12-07,2026-12-07", "2030-01-03,2030-01-03")
            .replace(",AAA,", f",{symbol},")
            .replace(",21.00,21.05,20.50,", f",{value},21.05,20.50,")
            .replace(",22.00,19.00,", ",200.00,19.00,")
            .replace(",500,", ",1500,")
        )

    rows = [row("AAA", close)] + ([row(also, "102.40")] if also else [])
    import_file(write(data / "BhavCopy_NSE_CM_0_0_0_20300103_F_0000.csv", NEW_HEADER, *rows), data)


def test_nightly_step_passes_and_writes_its_report(tmp_path: Path) -> None:
    seed(tmp_path, "102.40")
    run = nse_step(tmp_path, Transport({"get_bulk_quote": recorded("bulk_quote")}))
    run(TODAY)
    report = json.loads((tmp_path / "checks" / "nse_mcp" / "2030-01-03.json").read_text())
    assert report["status"] == "ok"
    assert report["checked"] == 1


@pytest.mark.leakage
def test_nightly_step_fails_the_run_on_a_confirmed_mismatch(tmp_path: Path) -> None:
    seed(tmp_path, "110.00")
    transport = Transport(
        {"get_bulk_quote": recorded("bulk_quote"), "get_stock_history": recorded("stock_history")}
    )
    with pytest.raises(RuntimeError, match="AAA"):
        nse_step(tmp_path, transport)(TODAY)
    report = json.loads((tmp_path / "checks" / "nse_mcp" / "2030-01-03.json").read_text())
    assert report["status"] == "suspect"


def test_nightly_step_skips_when_nse_is_unreachable(tmp_path: Path) -> None:
    seed(tmp_path, "102.40")
    nse_step(tmp_path, Transport({"get_bulk_quote": OSError("down")}))(TODAY)
    report = json.loads((tmp_path / "checks" / "nse_mcp" / "2030-01-03.json").read_text())
    assert report["status"] == "skipped"


@pytest.mark.leakage
def test_a_suspect_session_stays_suspect_until_a_check_passes(tmp_path: Path) -> None:
    seed(tmp_path, "110.00")
    confirm = Transport(
        {"get_bulk_quote": recorded("bulk_quote"), "get_stock_history": recorded("stock_history")}
    )
    with pytest.raises(RuntimeError):
        nse_step(tmp_path, confirm)(TODAY)
    later = Transport({"get_bulk_quote": envelope({"quotes": []}), "get_stock_history": NO_HISTORY})
    with pytest.raises(RuntimeError, match="still suspect"):
        nse_step(tmp_path, later)(TODAY)  # next day: nothing confirmable, must not turn "ok"
    report = json.loads((tmp_path / "checks" / "nse_mcp" / "2030-01-03.json").read_text())
    assert report["status"] == "suspect"


@pytest.mark.leakage
def test_three_sessions_without_a_passing_check_alert_and_do_not_stop_the_run(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "checks" / "nse_mcp"
    folder.mkdir(parents=True)
    for day in ("2030-01-01", "2030-01-02"):
        (folder / f"{day}.json").write_text(json.dumps({"status": "skipped"}), encoding="utf-8")
    seed(tmp_path, "102.40")
    note = nse_step(tmp_path, Transport({"get_bulk_quote": OSError("down")}))(TODAY)
    assert note is not None and "has not passed for 3 sessions" in note


@pytest.mark.leakage
def test_an_older_session_is_checked_on_a_fixed_sample(tmp_path: Path) -> None:
    old_quotes = envelope(
        {
            "quotes": [
                {"symbol": f"S{n:02}", "close": 1.0, "volume": 1, "date": "2030-01-06"}
                for n in range(40)
            ]
        }
    )
    frame = pl.DataFrame(
        {"symbol": [f"S{n:02}" for n in range(40)], "close": [102.4] * 40, "volume": [1500] * 40}
    )
    first = Transport(
        {"get_bulk_quote": old_quotes, "get_stock_history": recorded("stock_history")}
    )
    report = check_closes(client(first), frame, SESSION)
    assert (report.checked, report.not_sampled, report.unverified) == (30, 10, [])
    assert report.status == "sampled"
    again = Transport(
        {"get_bulk_quote": old_quotes, "get_stock_history": recorded("stock_history")}
    )
    check_closes(client(again), frame, SESSION)
    sampled = [
        b["params"]["arguments"]["symbol"]
        for b in first.bodies
        if b["params"]["name"] == "get_stock_history"
    ]
    resampled = [
        b["params"]["arguments"]["symbol"]
        for b in again.bodies
        if b["params"]["name"] == "get_stock_history"
    ]
    assert sampled == resampled  # the same sample each time


def test_earlier_mismatches_are_rechecked_first() -> None:
    old_quotes = envelope({"quotes": []})
    frame = pl.DataFrame(
        {"symbol": [f"S{n:02}" for n in range(40)], "close": [102.4] * 40, "volume": [1500] * 40}
    )
    transport = Transport(
        {"get_bulk_quote": old_quotes, "get_stock_history": recorded("stock_history")}
    )
    check_closes(client(transport), frame, SESSION, priority=["S39"])
    history = [
        b["params"]["arguments"]["symbol"]
        for b in transport.bodies
        if b["params"]["name"] == "get_stock_history"
    ]
    assert history[0] == "S39"


@pytest.mark.leakage
def test_a_suspect_session_clears_once_the_owner_accepts_the_difference(tmp_path: Path) -> None:
    seed(tmp_path, "110.00", also="BBB")  # AAA stored wrong, BBB right
    confirm = Transport(
        {"get_bulk_quote": recorded("bulk_quote"), "get_stock_history": recorded("stock_history")}
    )
    with pytest.raises(RuntimeError):
        nse_step(tmp_path, confirm)(TODAY)
    folder = tmp_path / "checks" / "nse_mcp"
    (folder / "accepted.json").write_text(
        json.dumps({"2030-01-03": {"AAA": "NSE corrected the close; checked by hand"}}),
        encoding="utf-8",
    )
    nse_step(tmp_path, confirm)(TODAY)
    report = json.loads((folder / "2030-01-03.json").read_text())
    assert report["status"] == "ok"
    assert report["accepted"] == {"AAA": "NSE corrected the close; checked by hand"}


def test_sampled_checks_count_as_passing_for_the_three_in_a_row_rule(tmp_path: Path) -> None:
    folder = tmp_path / "checks" / "nse_mcp"
    folder.mkdir(parents=True)
    (folder / "2030-01-01.json").write_text(json.dumps({"status": "skipped"}), encoding="utf-8")
    (folder / "2030-01-02.json").write_text(json.dumps({"status": "sampled"}), encoding="utf-8")
    seed(tmp_path, "102.40")
    nse_step(tmp_path, Transport({"get_bulk_quote": OSError("down")}))(TODAY)  # no raise


def test_history_without_the_eq_row_for_the_day_is_not_cached(tmp_path: Path) -> None:
    only_w3 = envelope(
        {
            "symbol": "AAA",
            "data": [
                {
                    "symbol": "AAA",
                    "series": "W3",
                    "open": 5,
                    "high": 5,
                    "low": 5,
                    "close": 5,
                    "prevClose": 5,
                    "volume": 1,
                    "date": "2030-01-03",
                }
            ],
        }
    )
    client(Transport({"get_stock_history": only_w3}), tmp_path).stock_history(
        "AAA", end=SESSION, months=1
    )
    assert list(tmp_path.glob("*.json")) == []


@pytest.mark.leakage
def test_sampling_on_a_normal_night_does_not_pass(tmp_path: Path) -> None:
    seed(tmp_path, "102.40")
    steps = default_steps(
        tmp_path,
        nse=lambda: client(
            Transport(
                {
                    "get_bulk_quote": envelope({"quotes": []}),
                    "get_stock_history": recorded("stock_history"),
                }
            ),
            tmp_path / "cache",
        ),
        previous_session=lambda day: SESSION,
        latest=lambda: TODAY,  # TODAY is the session being processed: a normal night
        etfs=[],
        now=lambda: datetime(2030, 1, 6, 19, 30, tzinfo=IST),
    )
    run = next(s for s in steps if s.name == "nse_check").run
    assert run is not None
    run(TODAY)
    report = json.loads((tmp_path / "checks" / "nse_mcp" / "2030-01-03.json").read_text())
    assert (report["status"], report["lag_problem"]) == ("incomplete", True)


def test_a_run_after_the_session_day_is_not_a_normal_night(tmp_path: Path) -> None:
    """P0-24: NSE's bulk quotes move on at the next session, so a run on a later day (the next
    morning, a weekend) sees a sample and must pass (ok or sampled), not fail as a lag problem."""
    seed(tmp_path, "102.40")
    steps = default_steps(
        tmp_path,
        nse=lambda: client(
            Transport(
                {
                    "get_bulk_quote": envelope({"quotes": []}),
                    "get_stock_history": recorded("stock_history"),
                }
            ),
            tmp_path / "cache",
        ),
        previous_session=lambda day: SESSION,
        latest=lambda: TODAY,  # TODAY is still the latest completed session...
        etfs=[],
        now=lambda: datetime(2030, 1, 7, 9, 30, tzinfo=IST),  # ...but it is the next morning
    )
    run = next(s for s in steps if s.name == "nse_check").run
    assert run is not None
    run(TODAY)
    report = json.loads((tmp_path / "checks" / "nse_mcp" / "2030-01-03.json").read_text())
    assert report["status"] in {"ok", "sampled"}  # a pass, as the evening run would be
    assert report["lag_problem"] is False


def test_a_wrong_close_on_a_later_day_run_is_still_suspect(tmp_path: Path) -> None:
    """P0-24 must not hide a bad close: the relaxed lag rule only applies to a passing check."""
    seed(tmp_path, "103.00")  # NSE's recorded close is 102.40
    steps = default_steps(
        tmp_path,
        nse=lambda: client(
            Transport(
                {
                    "get_bulk_quote": envelope({"quotes": []}),
                    "get_stock_history": recorded("stock_history"),
                }
            ),
            tmp_path / "cache",
        ),
        previous_session=lambda day: SESSION,
        latest=lambda: TODAY,
        etfs=[],
        now=lambda: datetime(2030, 1, 7, 9, 30, tzinfo=IST),
    )
    run = next(s for s in steps if s.name == "nse_check").run
    assert run is not None
    with pytest.raises(RuntimeError, match="differ from NSE"):
        run(TODAY)


def test_earlier_mismatches_are_all_rechecked_beyond_the_cap() -> None:
    frame = pl.DataFrame(
        {"symbol": [f"S{n:02}" for n in range(40)], "close": [102.4] * 40, "volume": [1500] * 40}
    )
    transport = Transport(
        {"get_bulk_quote": envelope({"quotes": []}), "get_stock_history": recorded("stock_history")}
    )
    required = [f"S{n:02}" for n in range(35)]
    report = check_closes(client(transport), frame, SESSION, required=required)
    history = {
        b["params"]["arguments"]["symbol"]
        for b in transport.bodies
        if b["params"]["name"] == "get_stock_history"
    }
    assert set(required) <= history
    assert report.checked == 40  # 35 required + 5 sampled (cap 30 applies to the rest)

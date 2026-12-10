"""SmartAPI daily candles, the broker price store and the bhavcopy cross-check.

No network: a fake transport records requests. Credentials and prices are made up.
"""

import base64
import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import polars as pl
import pytest
from typer.testing import CliRunner

from qp import cli
from qp.data import smartapi
from qp.data.smartapi import (
    Credentials,
    SmartApiClient,
    SmartApiError,
    candles_frame,
    cross_check,
    read_broker_prices,
    store_broker_prices,
    tokens_from_scrip_master,
    totp,
)
from qp.data.store import import_file
from test_prices import NEW_HEADER, NEW_ROW, write

RFC_SECRET = base64.b32encode(b"12345678901234567890").decode()
CREDS = Credentials(
    api_key="key-S3CR3T1", client_code="A1", pin="pin-S3CR3T2", totp_secret=RFC_SECRET
)
DAY = date(2026, 12, 7)
FETCHED = datetime(2026, 12, 7, 14, 0, tzinfo=UTC)  # 19:30 IST the same evening


@pytest.mark.parametrize(
    ("unix", "code"),
    [(59, "287082"), (1111111109, "081804"), (1234567890, "005924"), (2000000000, "279037")],
)
def test_totp_matches_rfc_6238_vectors(unix: int, code: str) -> None:
    # RFC 6238 appendix B, SHA-1, last six digits of the eight-digit values
    assert totp(RFC_SECRET, datetime.fromtimestamp(unix, UTC)) == code


def test_credentials_report_missing_names_only(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in smartapi.ENV_NAMES.values():
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SMARTAPI_PIN", "pin-S3CR3T2")
    with pytest.raises(SmartApiError) as error:
        Credentials.from_env()
    assert "SMARTAPI_API_KEY" in str(error.value)
    assert "S3CR3T" not in str(error.value)


def test_credentials_repr_hides_values() -> None:
    assert "S3CR3T" not in repr(CREDS)
    assert RFC_SECRET not in repr(CREDS)


class FakeTransport:
    def __init__(self, responses: dict[str, Any]) -> None:
        self.responses = responses
        self.calls: list[tuple[str, dict[str, str], dict[str, Any]]] = []

    def __call__(self, url: str, headers: dict[str, str], body: dict[str, Any]) -> Any:
        self.calls.append((url, headers, body))
        for suffix, response in self.responses.items():
            if url.endswith(suffix):
                return response
        raise AssertionError(url)


LOGIN_OK = {"status": True, "message": "SUCCESS", "data": {"jwtToken": "jwt-S3CR3T3"}}
CANDLES_OK = {
    "status": True,
    "message": "SUCCESS",
    "data": [
        ["2026-12-04T00:00:00+05:30", 10.0, 11.0, 9.5, 10.5, 1000],
        ["2026-12-07T00:00:00+05:30", 10.5, 12.0, 10.0, 11.5, 2000],
    ],
}
LOGOUT_OK = {"status": True, "message": "SUCCESS", "data": ""}


def client(transport: FakeTransport, sleeps: list[float] | None = None) -> SmartApiClient:
    ticks = iter(float(i) for i in range(1000))
    return SmartApiClient(
        CREDS,
        transport=transport,
        clock=lambda: next(ticks),
        sleep=(sleeps if sleeps is not None else []).append,
        now=lambda: datetime.fromtimestamp(59, UTC),
    )


def test_login_candles_logout_follow_the_documented_contract() -> None:
    transport = FakeTransport(
        {"loginByPassword": LOGIN_OK, "getCandleData": CANDLES_OK, "logout": LOGOUT_OK}
    )
    with client(transport) as api:
        rows = api.daily_candles("2885", date(2026, 12, 4), DAY)
    assert len(rows) == 2
    (login_url, login_headers, login_body), (candle_url, candle_headers, candle_body), logout = (
        transport.calls
    )
    assert login_url.endswith("/rest/auth/angelbroking/user/v1/loginByPassword")
    assert login_body == {"clientcode": "A1", "password": "pin-S3CR3T2", "totp": "287082"}
    assert login_headers["X-PrivateKey"] == "key-S3CR3T1"
    assert "Authorization" not in login_headers
    assert candle_url.endswith("/rest/secure/angelbroking/historical/v1/getCandleData")
    assert candle_headers["Authorization"] == "Bearer jwt-S3CR3T3"
    assert candle_body == {
        "exchange": "NSE",
        "symboltoken": "2885",
        "interval": "ONE_DAY",
        "fromdate": "2026-12-04 00:00",
        "todate": "2026-12-07 23:59",
    }
    assert logout[0].endswith("/rest/secure/angelbroking/user/v1/logout")
    assert logout[2] == {"clientcode": "A1"}


def test_api_errors_never_carry_secrets() -> None:
    failed = {"status": False, "message": "Invalid totp", "errorcode": "AB1050", "data": None}
    with pytest.raises(SmartApiError) as error:
        client(FakeTransport({"loginByPassword": failed})).login()
    text = str(error.value)
    assert "Invalid totp" in text
    assert "AB1050" in text
    assert "S3CR3T" not in text
    assert "287082" not in text


def test_transport_failures_never_carry_secrets() -> None:
    def broken(url: str, headers: dict[str, str], body: dict[str, Any]) -> Any:
        raise OSError(f"boom {headers} {body}")

    api = SmartApiClient(CREDS, transport=broken)
    with pytest.raises(SmartApiError) as error:
        api.login()
    assert "S3CR3T" not in str(error.value)
    assert error.value.__cause__ is None


def test_http_errors_show_the_server_message_with_secrets_masked() -> None:
    def denied(url: str, headers: dict[str, str], body: dict[str, Any]) -> Any:
        reply = b'{"message": "Access denied for key-S3CR3T1", "errorcode": "AB1004"}'
        raise smartapi.HttpStatusError(403, reply)

    with pytest.raises(SmartApiError) as error:
        SmartApiClient(CREDS, transport=denied).login()
    text = str(error.value)
    assert "HTTP 403" in text
    assert "Access denied" in text
    assert "AB1004" in text
    assert "S3CR3T" not in text


def test_non_json_error_bodies_are_shortened_and_masked() -> None:
    def denied(url: str, headers: dict[str, str], body: dict[str, Any]) -> Any:
        raise smartapi.HttpStatusError(403, b"<html>blocked pin-S3CR3T2 " + b"x" * 500)

    with pytest.raises(SmartApiError) as error:
        SmartApiClient(CREDS, transport=denied).login()
    assert "S3CR3T" not in str(error.value)
    assert len(str(error.value)) < 300


def test_rate_limited_candle_calls_are_retried_with_backoff() -> None:
    replies: list[Any] = [smartapi.HttpStatusError(403, b"{}")] * 2 + [CANDLES_OK]

    def flaky(url: str, headers: dict[str, str], body: dict[str, Any]) -> Any:
        if url.endswith("loginByPassword"):
            return LOGIN_OK
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    sleeps: list[float] = []
    api = SmartApiClient(CREDS, transport=flaky, sleep=sleeps.append)
    api.login()
    assert len(api.daily_candles("2885", DAY, DAY)) == 2
    assert sleeps == list(smartapi.RETRY_WAITS[:2])


def test_rate_limit_retries_give_up_with_the_last_error() -> None:
    def always_denied(url: str, headers: dict[str, str], body: dict[str, Any]) -> Any:
        if url.endswith("loginByPassword"):
            return LOGIN_OK
        raise smartapi.HttpStatusError(403, b'{"message": "exceeding access rate"}')

    api = SmartApiClient(CREDS, transport=always_denied, sleep=lambda _: None)
    api.login()
    with pytest.raises(SmartApiError, match="exceeding access rate"):
        api.daily_candles("2885", DAY, DAY)


def test_v2_host_is_the_default_and_v1_can_be_chosen(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SMARTAPI_HOST", raising=False)
    transport = FakeTransport({"loginByPassword": LOGIN_OK})
    client(transport).login()
    assert transport.calls[0][0].startswith("https://apiconnect-v2.angelone.in/")
    monkeypatch.setenv("SMARTAPI_HOST", "apiconnect.angelone.in")
    client(transport).login()
    assert transport.calls[1][0].startswith("https://apiconnect.angelone.in/")


def test_credentials_are_never_sent_to_another_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SMARTAPI_HOST", "evil.example.com")
    transport = FakeTransport({"loginByPassword": LOGIN_OK})
    with pytest.raises(SmartApiError, match="SMARTAPI_HOST"):
        client(transport).login()
    assert transport.calls == []


def test_requests_identify_the_client() -> None:
    transport = FakeTransport({"loginByPassword": LOGIN_OK})
    client(transport).login()
    assert transport.calls[0][1]["User-Agent"].startswith("qp/")


def test_candle_calls_are_throttled_to_the_documented_limit() -> None:
    transport = FakeTransport({"loginByPassword": LOGIN_OK, "getCandleData": CANDLES_OK})
    sleeps: list[float] = []
    api = client(transport, sleeps)
    api.login()
    for _ in range(3):
        api.daily_candles("2885", DAY, DAY)
    # fake clock advances 1 s per reading; 40/min means 1.5 s between calls
    assert sleeps and all(0 < pause <= smartapi.MIN_CANDLE_INTERVAL for pause in sleeps)


def test_ranges_over_the_limit_are_refused() -> None:
    api = client(FakeTransport({"loginByPassword": LOGIN_OK}))
    api.login()
    with pytest.raises(SmartApiError, match="2000"):
        api.daily_candles("2885", date(2015, 1, 1), DAY)


def test_candles_frame_keeps_only_completed_sessions_requested() -> None:
    frame = candles_frame(
        CANDLES_OK["data"],
        symbol="AAA",
        instrument="2885",
        sessions={DAY},
        fetched_at=FETCHED,
    )
    row = frame.row(0, named=True)
    assert frame.height == 1
    assert (row["date"], row["symbol"], row["series"], row["close"]) == (DAY, "AAA", "EQ", 11.5)
    assert row["as_of"] == datetime(2026, 12, 7, 11, 0, tzinfo=UTC)
    assert row["source"] == "smartapi"


@pytest.mark.parametrize(
    "bad",
    [
        ["2026-12-07T00:00:00+05:30", 10.5, 9.0, 10.0, 11.5, 2000],  # high below low
        ["2026-12-07T00:00:00+05:30", 0, 12.0, 10.0, 11.5, 2000],  # zero price
        ["2026-12-07T00:00:00+05:30", 10.5, 12.0, 10.0, 11.5],  # short row
    ],
)
def test_bad_candles_are_refused(bad: list[Any]) -> None:
    with pytest.raises(SmartApiError):
        candles_frame([bad], symbol="AAA", instrument="1", sessions={DAY}, fetched_at=FETCHED)


def test_scrip_master_maps_nse_cash_symbols() -> None:
    master = json.dumps(
        [
            {"token": "2885", "symbol": "RELIANCE-EQ", "name": "RELIANCE", "exch_seg": "NSE"},
            {"token": "15", "symbol": "NIFTYBEES-EQ", "name": "NIFTYBEES", "exch_seg": "NSE"},
            {"token": "9", "symbol": "RELIANCE-BE", "name": "RELIANCE", "exch_seg": "NSE"},
            {"token": "7", "symbol": "RELIANCE", "name": "RELIANCE", "exch_seg": "BSE"},
            {"token": "8", "symbol": "NIFTY24DECFUT", "name": "NIFTY", "exch_seg": "NFO"},
        ]
    ).encode()
    assert tokens_from_scrip_master(master) == {"RELIANCE": "2885", "NIFTYBEES": "15"}


def frame_for(close: float) -> pl.DataFrame:
    return candles_frame(
        [["2026-12-07T00:00:00+05:30", 20.0, 22.0, 19.0, close, 500]],
        symbol="AAA",
        instrument="1",
        sessions={DAY},
        fetched_at=FETCHED,
    )


def test_broker_store_is_idempotent(tmp_path: Path) -> None:
    assert store_broker_prices(frame_for(21.0), tmp_path) == 1
    assert store_broker_prices(frame_for(21.0), tmp_path) == 0
    assert read_broker_prices(tmp_path)["close"].to_list() == [21.0]


@pytest.mark.leakage
def test_a_restated_candle_is_refused_loudly_and_the_first_kept(tmp_path: Path) -> None:
    store_broker_prices(frame_for(21.0), tmp_path)
    with pytest.raises(SmartApiError, match="restated"):
        store_broker_prices(frame_for(21.3), tmp_path)
    assert read_broker_prices(tmp_path)["close"].to_list() == [21.0]


@pytest.mark.leakage
def test_candles_fetched_before_the_close_is_final_are_refused(tmp_path: Path) -> None:
    early = candles_frame(
        [["2026-12-07T00:00:00+05:30", 20.0, 22.0, 19.0, 21.0, 500]],
        symbol="AAA",
        instrument="1",
        sessions={DAY},
        fetched_at=datetime(2026, 12, 7, 12, 0, tzinfo=UTC),  # 17:30 IST: maybe not final
    )
    with pytest.raises(SmartApiError, match="before"):
        store_broker_prices(early, tmp_path)
    assert read_broker_prices(tmp_path).is_empty()


@pytest.mark.leakage
def test_timestamps_without_a_timezone_are_refused() -> None:
    with pytest.raises(SmartApiError, match="time zone"):
        candles_frame(
            [["2026-12-07T00:00:00", 20.0, 22.0, 19.0, 21.0, 500]],
            symbol="AAA",
            instrument="1",
            sessions={DAY},
            fetched_at=FETCHED,
        )


def test_duplicate_scrip_master_names_are_refused() -> None:
    master = json.dumps(
        [
            {"token": "1", "symbol": "AAA-EQ", "exch_seg": "NSE"},
            {"token": "2", "symbol": "AAA-EQ", "exch_seg": "NSE"},
        ]
    ).encode()
    with pytest.raises(SmartApiError, match="AAA"):
        tokens_from_scrip_master(master)


def test_cross_check_reports_differences_against_the_bhavcopy(tmp_path: Path) -> None:
    import_file(
        write(tmp_path / "BhavCopy_NSE_CM_0_0_0_20261207_F_0000.csv", NEW_HEADER, NEW_ROW), tmp_path
    )
    store_broker_prices(frame_for(21.0), tmp_path)
    report = cross_check(tmp_path)
    assert report.height == 1
    assert report["close_diff"].to_list() == [0.0]

    other = tmp_path / "other"
    import_file(
        write(tmp_path / "BhavCopy_NSE_CM_0_0_0_20261207_F_0000.csv", NEW_HEADER, NEW_ROW), other
    )
    store_broker_prices(frame_for(21.5), other)
    assert cross_check(other)["close_diff"].to_list() == [pytest.approx(0.5)]


def test_cli_without_credentials_fails_before_any_network_call(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("QP_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(cli, "load_dotenv", lambda: False)  # never read the owner's settings
    for name in smartapi.ENV_NAMES.values():
        monkeypatch.delenv(name, raising=False)
    result = CliRunner().invoke(
        cli.app,
        ["data", "broker", "--symbols", "NIFTYBEES", "--from", "2026-12-07", "--to", "2026-12-07"],
    )
    assert result.exit_code == 1
    assert "SMARTAPI_API_KEY" in result.output
    assert not (tmp_path / "raw").exists()


def test_store_refuses_candles_fetched_long_after_their_session(tmp_path: Path) -> None:
    old = candles_frame(
        [["2005-01-03T00:00:00+05:30", 20.0, 22.0, 19.0, 21.0, 500]],
        symbol="AAA",
        instrument="1",
        sessions={date(2005, 1, 3)},
        fetched_at=FETCHED,
    )
    with pytest.raises(SmartApiError, match="split-adjusted"):
        store_broker_prices(old, tmp_path)
    assert read_broker_prices(tmp_path).is_empty()


def test_cross_check_can_compare_unstored_candles(tmp_path: Path) -> None:
    import_file(
        write(tmp_path / "BhavCopy_NSE_CM_0_0_0_20261207_F_0000.csv", NEW_HEADER, NEW_ROW),
        tmp_path,
    )
    assert cross_check(tmp_path, frame_for(21.5))["close_diff"].to_list() == [pytest.approx(0.5)]
    assert read_broker_prices(tmp_path).is_empty()

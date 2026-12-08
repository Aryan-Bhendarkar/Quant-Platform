"""Telegram messages: optional, and the bot token must never appear in an error."""

import urllib.error
import urllib.request

import pytest

from pipelines import notify

TOKEN = "123456:not-a-real-token"  # noqa: S105


def test_does_nothing_when_not_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)

    def fail(*_: object, **__: object) -> None:
        raise AssertionError("no request expected")

    monkeypatch.setattr(urllib.request, "urlopen", fail)
    notify.telegram("hello")


def test_error_does_not_leak_the_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "1")

    def fail(request: urllib.request.Request, **_: object) -> None:
        raise urllib.error.URLError(f"cannot reach {request.full_url}")

    monkeypatch.setattr(urllib.request, "urlopen", fail)
    with pytest.raises(notify.NotifyError) as caught:
        notify.telegram("hello")
    assert TOKEN not in str(caught.value)
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__

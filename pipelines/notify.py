"""Optional Telegram messages. The bot token is part of the URL, so errors never carry it."""

import json
import os
import urllib.request

TIMEOUT_SECONDS = 10


class NotifyError(Exception):
    pass


def telegram(text: str) -> None:
    """Send `text` if TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are set; otherwise do nothing."""
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        return
    request = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=json.dumps({"chat_id": chat_id, "text": text}).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS):  # noqa: S310
            pass
    except OSError as error:
        raise NotifyError(f"Telegram send failed ({type(error).__name__})") from None

"""A month of rebalances on random prices reconciles to the paisa (P1-09)."""

from __future__ import annotations

import itertools
import random
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from exec_helpers import ALL, CASH, STOCKS, Book, D, bar, evening, market, session

from qp.execution.types import Intent
from qp.risk.gate import Quote


def test_a_month_of_rebalances_reconciles(tmp_path: Path) -> None:
    rng = random.Random(7)  # noqa: S311 - a test path, not a secret
    book = Book(tmp_path)
    days = [date(2026, 12, 24) + timedelta(days=i) for i in range(24)]
    close = {s: D(100) for s in ALL}
    fills, dp = [], Decimal(0)
    for last, trade in itertools.pairwise(days):
        book.clock.now = evening(last)
        held = book.oms.positions()
        intents = [Intent(s, "sell", held[s] // 2) for s in STOCKS if held.get(s, 0) > 1]
        intents = [i for i in intents if rng.random() < 0.3]
        intents += [Intent(s, "buy", 60) for s in STOCKS if s not in held]
        context = market(last, trade)
        quotes = {s: Quote(close[s], last) for s in context.quotes}
        book.oms.submit(intents, replace(context, quotes=quotes))
        bars = {}
        for symbol in STOCKS:
            opening = (close[symbol] * D(str(round(rng.uniform(0.95, 1.04), 3)))).quantize(
                D("0.01")
            )
            low = (opening * D(str(round(rng.uniform(0.85, 1.0), 3)))).quantize(D("0.01"))
            bars[symbol] = bar(symbol, str(opening), str(low))
            close[symbol] = opening
        report = book.oms.settle(session(trade, bars=bars), atr={s: 2.0 for s in ALL})
        assert report.mismatches == ()
        fills += report.fills
        dp += report.dp_charge
    assert {f.side for f in fills} == {"buy", "sell"}
    assert book.adapter.cash() == CASH + sum(f.cash_flow for f in fills) - dp
    assert book.oms.cash() == book.adapter.cash()
    assert book.oms.positions() == book.adapter.positions()

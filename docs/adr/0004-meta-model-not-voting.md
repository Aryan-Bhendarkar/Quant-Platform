# ADR 0004: Combine signals with a calibrated meta-model, not majority voting

- Status: accepted
- Date: 2026-12-08

## Context
Many strategy signals are correlated (trend, MA cross, momentum), so a majority vote counts one
opinion several times, and a vote count is not a probability.

## Decision
Strategy signals are features for one LightGBM meta-model trained with purged CV and calibrated
(isotonic). A trade needs a positive expected value after costs. Size by probability (half Kelly,
vol target, 10% cap).

## Consequences
Needs labels (triple barrier) and enough history; until the meta-model passes its gate, sleeves
trade on their own rules.

## Alternatives considered
- Majority vote: simple, but uncalibrated and double-counts correlated signals.
- Fixed weights: no way to learn which signals work in which regime.

# xStocks 24h Race Bot — `stocks-race-24h-20261202-0400`

A bot that trades four tokenized US stocks (NVDAX, QQQX, SPYX, TSLAX) on
1-minute bars against USDC, starting from $1,000 of paper money, for the
make.fun competition `stocks-race-24h-20261202-0400`.

## Strategy

**One-ride 60-bar momentum core.** The dev window's money is one multi-hour
rally per asset during the US session (NVDAX +4.9% low-to-high, TSLAX +3.0%),
then a slow drift down. Each asset therefore gets at most **one ride**: enter
when its 60-bar return turns positive enough (momentum) or after a sharp
60-bar dip that is already turning up, ride it until the 60-bar return rolls
over negative, then stay out. A second ride is allowed only on another sharp
dip that turns up — it never fires on the dev window (zero dev cost) and only
adds race-day optionality. Momentum re-entries were tested and rejected —
they turn +$22.67 into +$3.78 on the dev window.

Per-asset thresholds are sized to each asset's own 1-minute volatility
(NVDAX is ~7x as jumpy as SPYX). Position size is 50% of equity per asset
(the cap), volatile assets first (NVDAX, TSLAX, QQQX, SPYX), with a 300 bps
trailing stop as a safety net. The ETFs (QQQX, SPYX) only enter on dips, not
on momentum — their momentum entries on the dev window fired at the top and
lost money.

**Micro scalp filler.** The core makes only 4 trades a day, but the race
requires at least 20. A pace-based sleeve trades $12 mean-reversion scalps
on the weakest 10-bar mover (take-profit +20 bps / stop −20 bps / max 12
bars), only when the trade count falls behind a 26-per-day pace, plus an
endgame catch-up after bar 1300. On the dev window it adds 22 trades for
about $0.55 of cost. It never touches a core ride: core and scalp quantities
are tracked separately from the batch fills.

## Local dev grade

Local simulator (exact integer replica of the harness engine, validated
byte-for-byte against `grade-local` on the buy-and-hold baseline) and the
official `grade-local --driver process` agree:

| metric | value |
|---|---|
| net PnL (dev) | **+$25.79** |
| trades | 26 |
| max drawdown | 1.0% |
| fees | $2.29 |
| rejected orders | 0 |
| determinism | 2 runs byte-identical |

Dev-grade variants tested (continuous 24 h run, not block slices): plain
mean-reversion bands (+$4.50 max), Donchian 240/60 (+$5.95), slow EMA cross
(all negative), dip+momentum (+$5.35), R60 ride with re-entry (+$3.78).
The chosen core is a flat optimum: entry/exit scaled ±15% still gives
+$19–26, and windows 45–90 bars give +$20–26.

## Files

- `main.py` — the bot (Python 3.13, standard library only + vendored SDK)
- `vendor/makefun_bars.py` — byte-identical copy of the kit's Python shim
- `prompt.txt` — the user's verbatim prompt for this entry
- `LICENSE` — MIT

## Run locally

```sh
node cli/makefun.mjs grade-local --kit <kit-dir> --bot . --driver process
```

## Determinism

Pure function of the closes seen so far. No clock, no network, no files
outside the repository, no randomness, no environment reads.

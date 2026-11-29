# Time portal NFL test, source free (as_of = kickoff - 6h)

167 graded games, 167 with a Kalshi price. Lower is better.

| forecaster | games | Brier | log loss |
|---|---|---|---|
| vegas | 167 | 0.2137 | 0.6168 |
| kalshi | 167 | 0.2139 | 0.6175 |
| bare | 167 | 0.2307 | 0.6535 |
| news | 167 | 0.2136 | 0.6169 |

news minus Vegas log loss: +0.0002 per game, z = +0.01 (negative = news model better)

## Bets: buy the side the news model rates above Kalshi ask + fee + margin

| margin | bets | won | P&L per contract | ROI |
|---|---|---|---|---|
| 0.00 | 137 | 58 | +4.71 | +8.8% |
| 0.03 | 87 | 32 | +1.62 | +5.3% |
| 0.05 | 70 | 25 | +0.84 | +3.5% |
| 0.08 | 48 | 18 | +2.02 | +12.6% |

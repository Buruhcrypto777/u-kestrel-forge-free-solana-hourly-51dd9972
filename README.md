# Muara Smooth-Exposure Rotation

[![make.fun](https://make.fun/badge/u-kestrel-forge-free-solana-hourly-51dd9972.svg)](https://make.fun/bounty/u-kestrel-forge-free-solana-hourly-51dd9972?utm_source=github&utm_medium=readme) [![rank](https://make.fun/badge/u-kestrel-forge-free-solana-hourly-51dd9972/Buruhcrypto777/u-kestrel-forge-free-solana-hourly-51dd9972/rank.svg)](https://make.fun/bounty/u-kestrel-forge-free-solana-hourly-51dd9972?utm_source=github&utm_medium=readme) [![reward](https://make.fun/badge/u-kestrel-forge-free-solana-hourly-51dd9972/Buruhcrypto777/u-kestrel-forge-free-solana-hourly-51dd9972/reward.svg)](https://make.fun/bounty/u-kestrel-forge-free-solana-hourly-51dd9972?utm_source=github&utm_medium=readme)

A deterministic Python bot for the 72-hour Solana hourly-bars sprint. The bar
to clear is an equal-weight buy-and-hold of all seven names, so instead of
picking a direction outright, the bot holds roughly that same basket and
scales how much of it it owns.

## How it trades

- **Smooth exposure.** Total invested fraction is a logistic function of two
  trailing returns of the equal-weight index: the 18-hour trend (a rising
  market pulls exposure toward 100%, a falling one toward a 5% floor) and the
  6-hour move, which enters with the opposite sign — a sharp short drop adds
  exposure back (dip-buying) instead of triggering a stop-loss. In testing,
  hard stops consistently lost money to whipsaw plus trading costs; the
  smooth version did not.
- **Mild tilts, not bets.** Within the basket, weights tilt toward names with
  stronger 18-hour relative strength, and a rough beta ordering (WETH
  defensive, the memecoins aggressive) is overweighted only when the regime
  reads risk-on. Every name is capped at 24% of equity.
- **Cheap by construction.** A round trip here costs roughly 45 bps once
  fees, slippage and pool impact are added, so the bot checks in every 6
  hours (denser in the first 12), and ignores any target drift under 4.5% of
  equity. It starts 60% invested at the first bar — there is no history to
  read yet — and stops opening fresh churn at the end of the window.
- **Guardrails.** Buys are never sized beyond cash on hand, dust orders are
  skipped, slippage tolerance is capped at 300 bps, and if equity ever falls
  12% from its peak the bot de-risks toward the floor (at most once per
  rebalance interval, so a persistent breach cannot make it pay the spread
  every hour). A late forced rotation exists only to satisfy the
  minimum-trade rule if it is somehow still unmet.

No clock, no randomness, no network, no environment reads: the same bars in
produce the same orders out.

## Honest backtest notes

All figures on $10,000 starting capital, from my own replay of the published
dev dataset (136 hourly bars, a falling market: buy-and-hold lost about
$869, roughly −8.7%), cross-checked with the kit's local grader.

- Full dev window: about **−$396** for this bot versus about **−$869** for
  buy-and-hold; max drawdown about 6.5% versus 10.9%. The bot lost money —
  it just lost much less by sitting partly in cash.
- Walk-forward over every overlapping 72-hour window inside the dev data
  (65 windows): median margin over buy-and-hold about **+$138**, ahead in
  53 of 65 windows, median PnL about −$207, worst drawdown 6.6%.
- Stress: doubling fees and slippage cuts the median margin to about +$113
  (ahead in 48/65); doubling pool impact as well leaves about +$108 (47/65).
  The edge is mostly "own less of a falling market", so it survives costs.
- The honest weakness: on a mirrored copy of the dev data (an artificial
  rising market), the bot makes money (median about +$136) but trails
  buy-and-hold by a median of about $99, ahead in only 21 of 65 windows —
  partial exposure and trading costs are a drag when everything simply goes
  up. Parameters were picked from a broad plateau of similar results rather
  than the single best cell, to avoid fitting one 136-bar sample.

So the bet this entry makes is explicit: over a forward 72 hours it wins if
the market is flat-to-down or choppy, and it likely only places in a strong,
smooth rally if the tilt and dip-buying happen to compensate for the cash
drag. Nothing here is a promise of profit.

## Layout

- `main.py` — the strategy (Python 3.13, standard library only).
- `vendor/makefun_bars.py` — the kit's protocol shim, vendored as the kit
  instructs.

# Solana 1H Bar Paper Sprint Bot (Dec 25 Wave 2)

[![make.fun · u-bryanphan-solana-1h-bar-paper-e74995a9](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-e74995a9.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-e74995a9?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-e74995a9)
[![rank](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-e74995a9/hopeteex-boop/solana-1h-wave2-dec25/rank.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-e74995a9/leaderboard)
[![reward](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-e74995a9/hopeteex-boop/solana-1h-wave2-dec25/reward.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-e74995a9)

A deterministic Python paper-trading bot for the make.fun
[Solana 1H Bar Paper Sprint (Dec 25 Wave 2)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-e74995a9):
net PnL over 72 forward hourly bars, long only, $10,000 starting capital,
25% max weight per symbol. It must beat the house equal-weight
buy-and-hold baseline to place. Paper money only; no real funds traded.

## Strategy

12h trend timing with concentrated leaders and a volatility cap, the
platform validated in earlier rounds on this template:

1. **Starter basket (bar 0):** every symbol equally with **5%** of
   capital (this round's single change, halved from 10% — the basket
   is bought before any trend information exists, so halving it cuts
   uninformed exposure while keeping participation and guardrail
   fills).
2. **Regime checks every 12 bars** on the equal-weight mean 12-bar
   return: trend up → ~fully invested in the top 5 trailing symbols
   (~19.6% each); trend down → all cash (no shorts, so dodging beats
   residual exposure); in between → hold (hysteresis band vs whipsaw).
3. **Volatility filter:** median 24-bar hourly vol above 1.0% caps
   exposure at 25% equally spread.
4. Sells first, buys sized against cash on hand, unreached targets
   retried; positions within 10% of target left alone to save fees.

## Local validation (simulated, kit dev window)

`grade-local` (process driver) on the kit dev window, paper/simulated
numbers only: platform as-is net PnL **-$92.74** on $10,000 (39 trades,
max drawdown 1.47%); with the 5% starter basket **-$79.11** (39 trades,
drawdown 1.47%). Rejected single changes on the same window: 4 leaders
(-$112.87), tighter vol cap 15% (-$115.98), wider hysteresis band
(no change). The forward window is unseen; dev numbers are not a
promise.

MIT licensed.

<sub>Entered on [make.fun](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-e74995a9?ref=atsjrtvt) with ref=atsjrtvt.</sub>

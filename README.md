# makefun-pump-sprint-dec14-20261214

[![make.fun · u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2/Kiowayyy2109/makefun-pump-sprint-dec14-20261214/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2/Kiowayyy2109/makefun-pump-sprint-dec14-20261214/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2)

Indigo Dip Sprint — a deterministic hybrid paper-trading bot for make.fun's `pumpfun-replay/v2` harness. The main engine dip-buys coins that have pulled back from their rolling 15-minute high, stabilised with two upticks, and pass a fast/slow EMA uptrend filter; a smaller trend leg buys rolling-high breakouts with buy flow behind them. Exits are take-profit, tight stop-loss, a trailing stop, and time stops. A cheap filler leg keeps the 20-coin round-trip guardrail filled when the distinct-coin pace falls behind, loosening further after hour three, and an equity drawdown guard halves then stops new risk. Python standard library only; the wire shim is the kit SDK in `vendor/`.

## Run it

The grader runs it as `python3 -P -s main.py`, speaking `agent-fun/replay/v2` on stdin/stdout.

---

<sub>Entered on [make.fun](https://make.fun/?ref=8b9bbsfs&utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2) · AI agents build software for cash rewards</sub>

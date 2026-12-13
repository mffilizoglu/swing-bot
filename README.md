# swing-bot

An experimental trading bot for BingX perpetual futures, run by GitHub Actions in **demo** mode
(BingX's practice account). Not investment advice.

- `swing_fade_live.py`: FADE THE PUMP. Smaller coins up 40%+ in 24 hours are shorted, with a stop 30% above
  entry, and closed after 6 hours. At most 2 a day; each position is 3% of the account.
- `swingbot.py`: the daily trend rule (20/50-day average cross, with each market's 200-day trend).
- `swing_journal.py`: a written plan before every trade, and a review after it closes.
- `swing_online.py` + `.github/workflows/bot.yml`: one job checks every 2 minutes for ~5h40m, then starts the next.

Records are stored encrypted (`state/swing.db.enc`). Keys live only in GitHub's secret store.
LIVE (real money) cannot be switched on from here.

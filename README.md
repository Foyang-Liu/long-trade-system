# long-trade-system

A personal assistant that watches the US stock market for opportunities worth holding for 3 months or more. It tells you about them. It never trades.

- [High-level design](docs/high-level-design.md)
- [Quant trading service design](docs/quant-service-design.md)
- [AI agents design](docs/agents-design.md)
- [Running it on your Mac](docs/mac-setup.md), and later [on AWS](docs/aws-setup-plan.md)

## What works today

The quant trading service, steps 1 to 4:

1. It downloads market data, checks it, stores it, and shows it on a status page.
2. It tests a rule on past data and writes a report that compares it with an index fund.
3. It trains a rule: it finds good values for the rule's parameters, tests them on years it has not seen, and decides with fixed checks whether the rule passes.
4. Every trading day it scans the market with the strategies that passed, emails you the signals, watches the stocks you own, and tells you when something breaks.

The first AI agent, the Trader, reviews every signal before it is emailed to you, and it can review practice signals (see [Try the AI Trader](#try-the-ai-trader)). It is optional: without it, or when it fails, you get the plain signals.

The second AI agent, the Researcher, looks for new rules once a month, has the service train and test them, and sends you a report. It needs the full history. Until then you can watch it work in a practice round (see [Try the AI Researcher](#try-the-ai-researcher)).

## Run it

You need [uv](https://docs.astral.sh/uv/getting-started/installation/), which also installs the right Python version. In this folder:

```sh
uv run quant keys      # once: make the keys for the web pages and the AI agents
uv run quant update    # download new data (about 15 seconds for the free sample)
uv run quant serve     # then open http://localhost:8321/status
uv run quant status    # the same checks, in the terminal
uv run quant backtest strategies/us-trend-12m.yaml    # test a rule and write a report
```

The first time, each browser asks you to log in. Paste the value of `OWNER_KEY` from the file `.env`. Its name starts with a dot, so Finder hides it until you press Cmd+Shift+. (full stop).

It starts with Sharadar's free sample: 30 large companies and the last 5 years. No account is needed. The sample is only good for checking that everything runs. It cannot show whether a rule works, because it is short and contains only companies that did well enough to stay large.

## See what a day looks like

```sh
uv run quant practice strategies/us-trend-12m.yaml    # play the last 120 trading days
uv run quant --practice serve                         # http://localhost:8322/signals, stop it with Ctrl+C
```

This works on a copy, as if the rule were on its paper trial. Nothing is sent: the emails are written to `data/practice/emails`. You need it to see signals on the free sample, because no strategy can really pass there.

## Try the AI Trader

The Trader reads a signal, the company's filings and recent news. Then it advises you to follow the signal or not, with links. The first time:

1. Run `uv run quant keys`. It makes the file `.env.agents`, the only file with secrets that the AI program reads.
2. Create a key at [platform.claude.com](https://platform.claude.com/settings/keys), with at least $5 of credit, and set a monthly spend limit there. This is separate from a Claude subscription.
3. Put it in `.env.agents` as `ANTHROPIC_API_KEY`, and your email address as `SEC_CONTACT`. The SEC asks who opens its filings.

Then, after `quant practice` from above:

```sh
uv run quant --practice serve    # in one terminal window
uv run agents practice           # in a second one: reviews the newest 3 signals, and shows the emails you would get
uv run agents cases              # 20 made-up signals with a known right answer
```

One review takes a few minutes and should cost $0.04 to $0.18. It stops before it passes $0.50, and all agents together stop at $10 a month, practice and made-up cases included. The reviews and a log of every step are in `data/agent-runs`. The practice signals are weeks old, and the news and some filings are newer, so this shows that the Trader works, not that its advice is good.

The model and the cost limits are in `config.yaml`.

**In the daily run.** Once `.env.agents` is filled in, `deploy/mac.sh start` runs the Trader in the background, next to the service. By hand, run `uv run agents run` in a second terminal window.

```sh
uv run agents status       # whether it runs, what waits, and what was spent this month
uv run agents review 12    # review one signal now, also if it failed before
```

The email about new signals waits until the reviews are done, for up to 3 hours. After that you get it without them. To switch the Trader off, set `review_signals: false` in `config.yaml` and run `deploy/mac.sh start` again.

## Try the AI Researcher

It uses the same `.env.agents`. If you set up the Trader before the Researcher existed, run `uv run quant keys` once more: it adds the Researcher's key and changes nothing else.

```sh
uv run quant practice strategies/us-trend-12m.yaml    # if you have not done it since you got new code
uv run quant --practice serve                         # in one terminal window
uv run agents practice-round                          # in a second one: a whole round, 1 to 20 minutes
```

It reads published research, writes down an idea, has the service train it, reads the result and ends with a report. You find the report at http://localhost:8322/research and as an email in `data/practice/emails`. A round stops before it passes $2. On the free sample nearly every rule fails, and the results mean nothing: this shows only that everything works.

**With the full history**, a round starts by itself on the first weekend of each month, as part of `agents run`. The report comes by email and is at http://localhost:8321/research. The Researcher can train at most 6 rules in a round and start one final test, 4 in a year. A rule that passes only starts a paper trial. To switch the Researcher off, set `find_rules: false` in `config.yaml` and run `deploy/mac.sh start` again.

## Run it every day

```sh
uv run quant daily    # by hand: download, scan and send now
uv run quant run      # all day: does the same at 23:45 New York time, and serves the web pages
```

If the machine was off or asleep, `quant run` catches up afterwards. Only the newest day sends signals.

**Emails.** Copy `.env.example` to `.env`, fill in the SMTP lines, and try `uv run quant test-email`. Without them, everything works except emails. Signals are always at http://localhost:8321/signals.

**When the whole machine stops**, it cannot email you. For that, create two checks at a service such as [Healthchecks.io](https://healthchecks.io) and put their addresses in `.env`:

| Setting | Expect a sign | Warn after |
|---|---|---|
| `WATCHER_ALIVE_URL` | Every 5 minutes | 30 minutes. Leave it empty on a laptop that sleeps |
| `WATCHER_DAILY_URL` | Every day | 10 hours, or 2 days on a laptop |

**Start it by itself.**

- Mac: run `deploy/mac.sh start`. The Mac may sleep. See [running it on your Mac](docs/mac-setup.md).
- Linux: replace the words in capitals in `deploy/quant.service` (`which uv` gives the path for `UV`), copy it to `/etc/systemd/system/`, then run `sudo systemctl enable --now quant`.

**Backups** are made every night in `data/backups` and kept for 30 days. They are on the same disk, so copy one elsewhere now and then. To go back to one, stop `quant run` and `quant serve`, then run `uv run quant restore data/backups/NAME`. The database it replaces is kept next to it. Do not copy the file by hand: leftover files of the old database would damage it.

## Signals and your portfolio

The easiest way to record a trade or a skip is **Record what you did** under the signal, at http://localhost:8321/signals. On the command line:

```sh
uv run quant signals                          # open signals
uv run quant buy AAPL 10 187.50 --signal 12   # record that you bought. This places no order
uv run quant sell AAPL 10 230                 # add --date YYYY-MM-DD if it was not today
uv run quant skip 13 --reason "Too expensive"
uv run quant portfolio                        # what you hold
uv run quant trades                           # and `quant void 3` for a mistake
uv run quant block TSLA                       # no buy signals. Also: watch, forget
```

With `--signal`, the strategy's sell rules cover your holding from then on. Every stock you record gets the early warnings: the loss limit and a financial collapse.

## Train and submit a rule

```sh
uv run quant train strategies/us-trend-12m.yaml    # save the rule as a draft and train it
uv run quant submit us-trend-12m                   # final test on the reserved years
uv run quant strategies                            # list strategies and their status
uv run quant retire us-trend-12m --reason "..."    # stop one that is on trial or live
```

Results are at http://localhost:8321/strategies while `uv run quant serve` runs. Changing the rule and training again makes a new version.

- **On the free sample this is practice.** It uses very short periods, never counts, and never changes a status.
- **With the paid data, submitting cannot be undone.** A version gets one final test and a strategy at most three. A version that already fails on the unseen years is refused, so it does not use one up.
- Every variation you train makes the "just luck" check stricter. Backtests are not counted, so do not adjust a rule by hand until its backtest looks good. The backtest leaves out the reserved years when you use the paid data.

## Reports

Each run writes a folder in `data/reports/` with `report.html` (open it in a browser), the trades and the daily account values.

## Write a rule

Copy `strategies/us-trend-12m.yaml` and change it. The factors and limits are in [section 2.5 of the design](docs/quant-service-design.md#25-rule-engine-and-factors). A rule outside the limits is refused with a list of what to fix. Trading costs, the loss limit, the training periods, the pass marks and the limits for the AI agents are in `config.yaml`.

## Use the paid data

1. Subscribe to the full-history bundle at [sharadar.com](https://sharadar.com/subscribe).
2. Copy `.env.example` to `.env` and put your key in it. Never commit `.env`.
3. In `config.yaml`, change `mode: sample` to `mode: full` and run `uv run quant update`.

## Develop

Code follows the [coding standards](CODING_STANDARDS.md).

```sh
uv run ruff check .                # code checks
uv run pytest                      # all tests, without internet, about 2.5 minutes
uv run pytest tests/unit           # one part at a time, about 15 seconds
uv run pytest tests/integration    # parts working together, about 100 seconds
uv run pytest -m live              # checks the real Sharadar sample and SEC filings, needs internet
```

The tests use made-up companies and never touch your database.

| Folder | Contents |
|---|---|
| `quant_service/ingestion` | Download, quality checks, list of allowed stocks |
| `quant_service/data_view` | Reads data as it was known on a given date |
| `quant_service/rules` | Rule format, factors, buy and sell decisions |
| `quant_service/research` | Backtest, training and reports |
| `quant_service/registry` | Strategies, versions, status and pass checks |
| `strategies/` | The rules |
| `quant_service/monitor` | Health checks, alerts, backup and the status page |
| `quant_service/scanner` | Daily scan, model portfolios and signals |
| `quant_service/portfolio` | Your trades, holdings and decisions |
| `quant_service/notifier` | Emails |
| `quant_service/jobs` | The daily service and its schedule, and practice |
| `quant_service/api` | HTTP API, login and who may do what |
| `quant_service/advice` | What the AI agents hand in, what they cost, and the facts they get |
| `quant_service/db` | Database tables |
| `agents/` | The AI agents: a program of its own that uses the service's API |
| `deploy/` | Files that start the service by itself |
| `data/` | The database, reports and backups. Not in git |

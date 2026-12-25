# long-trade-system

A personal assistant that watches the US stock market for opportunities worth holding for 3 months or more. It tells you about them. It never trades.

- [High-level design](docs/high-level-design.md)
- [Quant trading service design](docs/quant-service-design.md)

## What works today

Steps 1 to 3 of the quant trading service:

1. It downloads market data, checks it, stores it, and shows it on a status page.
2. It tests a rule on past data and writes a report that compares it with an index fund.
3. It trains a rule: it finds good values for the rule's parameters, tests them on years it has not seen, and decides with fixed checks whether the rule passes.

There are no daily signals or emails yet.

## Run it

You need [uv](https://docs.astral.sh/uv/getting-started/installation/), which also installs the right Python version. In this folder:

```sh
uv run quant update    # download new data (about 15 seconds for the free sample)
uv run quant serve     # then open http://localhost:8321/status
uv run quant status    # the same checks, in the terminal
uv run quant backtest strategies/us-trend-12m.yaml    # test a rule and write a report
```

It starts with Sharadar's free sample: 30 large companies and the last 5 years. No account is needed. The sample is only good for checking that everything runs. It cannot show whether a rule works, because it is short and contains only companies that did well enough to stay large.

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

Copy `strategies/us-trend-12m.yaml` and change it. The factors and limits are in [section 2.5 of the design](docs/quant-service-design.md#25-rule-engine-and-factors). A rule outside the limits is refused with a list of what to fix. Trading costs, the loss limit, the training periods and the pass marks are in `config.yaml`.

## Use the paid data

1. Subscribe to the full-history bundle at [sharadar.com](https://sharadar.com/subscribe).
2. Copy `.env.example` to `.env` and put your key in it. Never commit `.env`.
3. In `config.yaml`, change `mode: sample` to `mode: full` and run `uv run quant update`.

## Develop

Code follows the [coding standards](CODING_STANDARDS.md).

```sh
uv run ruff check .                # code checks
uv run pytest                      # all tests, without internet
uv run pytest tests/unit           # one part at a time, about 15 seconds
uv run pytest tests/integration    # parts working together, about 25 seconds
uv run pytest -m live              # checks the real Sharadar sample, needs internet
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
| `quant_service/monitor` | Health checks and web pages |
| `quant_service/api` | HTTP API |
| `quant_service/db` | Database tables |
| `data/` | The database and reports. Not in git |

# Quant trading service: detailed design

Status: approved 2026-12-25. Steps 1 to 4 are built, and the changes for the AI agents, steps A1 to A4 of the [agent design](agents-design.md). Parent document: [high-level design](high-level-design.md).

This document covers the quant trading service only. The two AI agents have [their own design](agents-design.md), which wins where the two differ; here they appear only as callers of this service. **Scope: US stocks only.** Hong Kong is postponed. Tables keep a `market` column so it can be added later without a redesign, but nothing else is built for it now.

Where the examples differ from section 7 of the high-level design, this document is the newer version.

**Short on time?** Read sections 1, 2 and 12. Section 12 lists the choices that need your decision.

## 1. The design in one minute

- The service is **one Python program with one database file**, running on one machine that is on 24 hours: a cloud server or a Mac mini. It has no AI in it.
- A strategy is **a small data file, not code**. The Researcher can only combine approved factors and conditions, so a bad idea cannot break the service or skip the safety limits.
- **The backtest and the daily scan run the same code.** What you see tested is what runs live.
- All market data is read through one module that **hides anything not yet public on that date**. This prevents the most common cause of false backtest results.
- A strategy moves through fixed stages: draft, paper trial, live, retired. **Code decides if it passes, not an agent.**

## 2. Modules

![Modules of the quant trading service and how they call each other](quant-service-modules.svg)

| # | Module | Responsibility | Writes to |
|---|---|---|---|
| 1 | API | Receives requests, checks the caller's permission, returns results | `settings` |
| 2 | Jobs and scheduler | Starts the daily runs, runs long work in the background, retries failures | `jobs` |
| 3 | Data ingestion | Downloads market data, checks its quality, saves it | Market data tables |
| 4 | Point-in-time data view | Answers "what was known on date X?" | Nothing |
| 5 | Rule engine and factors | Validates rules, calculates factors, decides what a rule would buy or sell | Nothing |
| 6 | Trainer and backtester | Finds good parameter values and tests them on unseen years | Nothing |
| 7 | Strategy registry | Stores strategies and versions, applies pass checks, changes status, records every experiment | Strategy tables, `experiments`, `experiment_trials`, `check_results` |
| 8 | Daily scanner | Applies live and trial rules after each close, creates signals | `signals`, `scans`, `model_positions`, `model_buys`, `model_values` |
| 9 | Portfolio and journal | Records your trades and the Trader's decisions, works out holdings | `trades`, `decisions`, `instrument_preferences` |
| 10 | Notifier | Delivers events to the agents | `events`, `emails` |
| 11 | Monitor | Checks every module, shows the status page, emails you about problems | `check_status`, `check_history`, `alerts`, `service_runs` |

Each table has one owning module. Other modules go through the owner to change it. The only exception is `quant practice`, which prepares its own copy of the database.

The portfolio and journal is a separate box in the high-level design. It lives inside this service because the scanner needs your holdings every day and one database is simpler to back up.

### 2.1 API

An HTTP API that listens only on the local machine (`127.0.0.1`). Each caller has its own key and role. Programs send it with each request, and you log in once per browser. What each role may do is in section 5 of the [agent design](agents-design.md); this table is the first plan:

| Role | May do | May not do |
|---|---|---|
| `researcher` | Create drafts, start experiments, submit a version, read reports | See holdings, change settings, set a status |
| `trader` | Read signals, market data and holdings, record decisions | Change strategies, record trades |
| `owner` (you) | Everything above, plus record trades, change settings, retire a strategy | Skip the pass checks |

### 2.2 Jobs and scheduler

- The daily job runs at 23:45 New York time on trading days, after the provider's final delivery at 23:30. That is normally 04:45 in Dublin, so signals are ready before the US market opens again. Holidays come from the exchange calendar.
- Every job has a unique key such as `daily:US:2027-01-15`, so running it twice has no effect.
- If the machine was off, missed days are processed in order when it wakes. Only the newest day sends signals, so you never get an out-of-date alert.
- One worker runs jobs one at a time. Training and final tests of the Researcher are jobs in this queue. Yours from the command line run at once.
- `quant run` is the whole service: one thread for jobs and emails, one for the checks, and the web pages. `quant daily` runs the day's job by hand. A lock keeps two of them from running at once.
- An unexpected error in the service itself ends the program, and the operating system starts it again.

### 2.3 Data ingestion

- Uses **Sharadar** (see section 8 of the [high-level design](high-level-design.md)), through one small adapter. Changing provider later affects only this module.
- Loads the full history once from bulk files. After that, it downloads only rows that changed since the last run.
- Identifies each stock by the provider's permanent number, because ticker symbols change and get reused.
- Saves split-adjusted prices, a closing price that also includes dividends, and the closing price as originally traded. After a split, the provider corrects older rows and the daily download picks them up.
- Saves financial reports **as first reported**, with the SEC filing date as `known_at`. Later restatements are not used, because nobody could have known them at the time.

Quality checks before a scan may run:

| Check | If it fails |
|---|---|
| At least 98% of active stocks have a price for the day | Retry every 30 minutes, up to 6 times, then skip the scan and send `data.failed` |
| Zero or negative price, or high below low | Treat it as a day without a price, and log it |
| Price moves over 50% with no split or dividend recorded | Make no price-based decision about that stock on that day, and log it |
| No price for a stock you own | Continue, and send `data.issue` so you know it was not checked |

Every run checks the whole stored history, not only the newest day, because the provider corrects old prices. An issue is closed when the price is corrected. Only issues on the newest day cause a warning on the status page, because older ones are already left out of decisions.

A big move can also be real. So the price still counts when a pretend trade is made or the account is valued. Hiding it there would let a backtest skip a real crash. A financial collapse in a report still leads to a sale on such a day.

### 2.4 Point-in-time data view

Prices, reports and the universe that feed a rule, a backtest or a signal are read only through this module. Status pages may count rows and look up names directly.


Every read takes an `as_of` date and returns only what was public after the close on that date:

```python
view = DataView(market="US", as_of=date(2015, 6, 30))
view.prices(instrument_ids, lookback_days=400)   # nothing after as_of
view.fundamentals(instrument_ids)                # reports with known_at <= as_of
view.universe()                                  # stocks that qualified at that time
```

**Splits need special care.** After a split, Sharadar rewrites older prices, share counts and earnings per share. The data view reverses every change made after `as_of`. For example, Nvidia closed at $1,208.88 on 7 June 2024, and Sharadar now shows $120.888 for that day because of the later 10-for-1 split. Earnings per share can be off by a few cents after this, because Sharadar rounds the adjusted values. Factors should use net income divided by shares instead.

**Universe** means the stocks a strategy may choose from. It is rebuilt monthly from data known at that time, and includes companies that were later delisted. Proposed limits:

| Limit | Value |
|---|---|
| Type | Common stock of US companies. Foreign companies listed in the US are left out at first, because many do not report quarterly |
| Average daily turnover, 60 days | At least USD 5 million |
| Price as originally traded | At least USD 5 |
| Listed for | At least 12 months |

### 2.5 Rule engine and factors

A **factor** is one number per stock per day. The first version has these:

| Group | Factors |
|---|---|
| Trend | `return_6m`, `return_12m`, `price_vs_avg_200d` |
| Risk | `volatility_12m`, `drawdown_from_high_12m`, `debt_to_equity` |
| Value | `earnings_yield`, `book_to_price`, `fcf_yield` |
| Growth | `revenue_growth_1y`, `eps_growth_1y` |
| Quality | `return_on_equity`, `gross_profitability` |

Each factor also has a `_rank` form from 0 to 1, which compares the stock with the other allowed stocks on that day. A stock that is no longer allowed gets the place it would have among them. It cannot be bought, but if you hold it, its sell rule still works. No factor uses less than 6 months of price history. Adding a new factor is a code change that you review, not something an agent can do.

A **rule** looks like this:

```yaml
strategy: us-trend-12m
market: US
idea: Stocks with strong 12-month trends tend to keep rising
min_holding_months: 3        # lower values are rejected
max_positions: 20            # equal weight
confirm_days: 5              # conditions must hold for 5 trading days in a row
rank_by: return_12m_rank     # which to pick when more stocks qualify than there is room for
buy_when:
  all:
    - { factor: return_12m_rank, op: ">=", value: { param: buy_rank } }
    - { factor: price_vs_avg_200d, op: ">", value: 0 }
sell_when:
  any:
    - { factor: return_12m_rank, op: "<", value: { param: sell_rank } }
params:
  buy_rank:  { choices: [0.80, 0.85, 0.90], default: 0.90 }
  sell_rank: { choices: [0.40, 0.50, 0.60], default: 0.50 }
```

Limits checked when a rule is submitted: known factors only, holding period of at least 3 months, at most 5 conditions and 3 parameters, and at most 50 parameter combinations. Few choices means less chance of a lucky fit.

**Selling works like this, in both the backtest and the live scan:**

1. **Early warning**, at any time: the stock falls to 50% below its average buy price (the loss limit), shareholder equity turns negative, or 12-month revenue drops by more than half from a year earlier.
2. **Normal sell**, only once the position is 3 months old: the `sell_when` conditions hold for `confirm_days`.

The loss limit and the trading costs used in a backtest are saved with its report and shown on it.

Rules are files in `strategies/`. A company's report counts from the close of the day it was filed, so the earliest trade is the next morning. It counts for 9 months or until a newer one arrives. Without a recent report, the stock has no value for factors that need one.

### 2.6 Trainer and backtester

**How history is split.** The provider's history starts in December 1997, which gives about 29 years:

| Part | Use |
|---|---|
| Years 1 to 26 | Repeated rounds: train on 8 years, leave a 1-year gap, test on the next 2 years, then move forward 2 years |
| Years 27 to 29 | Reserved. Used only when a version is submitted for approval |

This gives 8 test rounds, so 16 unseen years, including the 2008 and 2020 market falls. The gap exists because a trade opened at the end of training can still be running up to a year later. The last year before the reserved years is also left out of training.

**How training chooses.** Every combination of parameter values plays the training years. The one with the steadiest lead over the index fund wins: the average monthly lead divided by how much it varies. The unseen years are then played as one continuous account that switches to each round's values. A last round, on the 8 years before the final gap, chooses the values that are submitted.

The periods are counted back from the newest data, and training does not even load the reserved years. The first training period may be up to a quarter shorter, because factors need a year of prices first. On the free sample the periods are much shorter (`training` in `config.yaml`), and every run is marked as practice: it never counts and never changes a status.

The reserved years lose their value if they are used again and again. So each version can use them once, each strategy can be submitted at most 3 times, and every submission counts in the "just luck" check.

**How a simulated trade works:** the decision uses data up to the close, and the trade happens at the next day's opening price plus costs. Dividends are reinvested. A delisted stock is sold at its last price, or at zero if the company failed.

**The pretend account** starts with $100,000. Each purchase uses an equal part of the account (one twentieth with 20 positions). Money that is not invested earns nothing, which makes a rule that is often out of the market look slightly worse than it would be. Positions are not resized after buying.

**Costs per side:**

| Cost | Value |
|---|---|
| Regulatory fees on sales | 0.003%, set in `config.yaml` |
| Price slippage (assumption) | 0.05% |
| Broker fee | $1 per trade |

**Each report contains:** yearly return against the index fund, results 3, 6 and 12 months after buying (from the opening price paid, after costs, and zero for a failed company), worst fall, number of trades, average holding time, results by year, results for nearby parameter values, how many variations have been tried, and any data warnings. Nearby parameter values and the number of variations are in training reports.

### 2.7 Strategy registry

| Status | Meaning | Moves to |
|---|---|---|
| `draft` | Can be trained and tested | `testing` when submitted |
| `testing` | Final test is running | `paper` if it passes, otherwise `failed` |
| `failed` | Kept for the record, cannot be reused | None |
| `paper` | On trial. Runs daily, and its signals go to the Trader marked "trial" | `live` if the trial passes, otherwise `retired` |
| `live` | Its signals go to the Trader | `retired` |
| `retired` | Opens nothing new. Its sell rules keep running until you no longer hold stocks bought from it | None |

A version never changes after submission. An improved rule becomes a new version and starts again at `draft`. When a new version goes live, the old one is retired.

**Checks to enter the paper trial (proposed):**

| Check | Pass mark |
|---|---|
| Return above the index fund on unseen years, after costs | At least 2 percentage points a year |
| Rolling 12-month periods that beat the index fund | At least 60% |
| Worst fall | No more than 1.2 times the index fund's |
| Closed trades on unseen years | At least 100 |
| Nearby parameter values | Still beat the index fund |
| Chance the result is just luck, adjusted for every variation tried (deflated Sharpe ratio) | At least 90% confidence |
| Return on the reserved years | Above the index fund |

How they are measured:

- **Nearby parameter values** are one step up or down in one parameter. Each is played unchanged over all unseen years.
- **Just luck** uses the monthly lead over the index fund, and counts every variation ever trained in any strategy. Training the same variation again does not count twice.
- **All checks except the reserved years run after training.** If one fails, submitting is refused, so no submission and no reserved years are wasted. If the code or settings changed since training, the version must be trained again.
- An interrupted final test can be repeated, because nobody saw its result.

A result for less than about a year is shown for the whole period, not as a yearly rate. The checks are listed with the period each one looked at.

The pass marks are in `config.yaml`.

**Checks to go live (proposed):** at least 6 months on paper, at least 10 positions held for 3 months, no unresolved data problems, and a result within the range the backtest predicted.

How they are measured:

- **Within the range** means: the lead over the index fund is not lower than in 95 of 100 periods of that length, going by the monthly results of the unseen years. Doing better than predicted is fine.
- **Data problems** are open issues on the newest day in stocks the model portfolio holds.
- The trial goes on until it is long enough and has enough positions. Only then does it end, as `live` or `retired`. An older version never replaces a newer one that is live: it is retired instead.
- A trial starts on the day the version goes on paper. Missed days from before that are not played.
- The code checks this after every scan, and you get an email.

A 6-month trial cannot prove that a strategy makes money. It catches broken data, hidden errors and rules that only worked in the past.

**Retiring:** a live version is retired if its fall from its peak is more than 1.5 times the worst in its backtest, or if it trails the index fund over 24 months. You can retire one at any time.

### 2.8 Daily scanner

Each paper and live version has a **model portfolio**: a simulated account that follows the rule exactly. It shows how the rule itself performs, separate from which trades you chose to make.

- When a paper or live version decides to open a position, the scanner creates a **buy signal**. The simulated trade happens at the next day's opening price.
- Signals from a paper version are marked **trial** everywhere: in the signal, in the event and in the email you receive. They are for watching, because the rule is not proven yet.
- If you do buy from a trial signal, its sell rules cover your holding as usual, even if the rule later fails its trial.
- When a version goes live, positions its model portfolio already holds are not signalled again.
- For each stock you really own that came from a signal, it applies that version's sell rules and your actual buy date, and creates a **sell signal** when they match.
- Every stock you own gets the early warning checks, including stocks you bought without a signal.
- Stocks you blocked never produce buy signals. A stock you watch gives one when it meets the rule's conditions, even if it is not on the allowed list or the model portfolio has no room for it. It comes once, and again only if the stock stopped meeting them in between.
- A buy that the model portfolio decided on a missed day is not signalled later. You see it on the strategy's page. A sell signal for your own stock is not lost: the newest day looks again. For a financial collapse it looks at reports from up to 65 trading days back, because a report can also be delivered after its filing date. Reports from before your purchase do not count.
- Each reason to sell your own stock is sent by itself. Skipping an early warning hides neither another warning nor the rule's own sell signal.
- The same signal is never created twice for the same version and stock on the same day, and an open signal is not repeated. If you still hold a stock after a sell signal expires, you get a reminder at most once a month.

### 2.9 Portfolio and journal

- You record trades. Holdings are calculated from trades and never edited directly.
- The 3-month clock starts at your first purchase of a stock. Buying more does not restart it, and it resets once you sell everything.
- Mistakes are corrected by voiding a trade and adding a new one, so history stays complete.
- Each decision is stored with its reasons, including skips. Until the Trader exists you decide yourself: recording a trade with a signal's number, or `quant skip`.

### 2.10 Notifier

`signal.created` and `strategy.status_changed` are emailed to you, with all signals of a day in one email. If you use the Trader, that email waits for its reviews, for up to 3 hours (section 3.6 of the [agent design](agents-design.md)). The other events come later. Until then the monitor's emails cover data problems. The rest of this section describes the first plan. One thing changed: agents fetch their events, and the service does not push them.

Events are saved in the database together with the change that caused them, then the notifier emails yours, and an agent fetches its own from the API and confirms them. An email that fails is tried 8 times with growing gaps, which takes about a day. The tries are counted and not the hours, so nothing is lost while a laptop sleeps. If email is not set up, your events end after 24 hours, so that old ones do not all arrive on the day you set it up.

| Event | Sent to | When |
|---|---|---|
| `signal.created` | Trader | A live or trial rule matches, or an early warning fires |
| `experiment.finished` | Researcher | A training or test job ends |
| `strategy.status_changed` | Researcher and Trader | A version changes status |
| `data.failed`, `data.issue` | Trader. The monitor emails you separately | A scan was skipped, or a stock you own was not checked |

### 2.11 Monitor

The monitor tells you whether the service is healthy. It uses no AI, so it still works when the agents do not. You see it in three ways: a status page, an email when something breaks, and a weekly summary.

**Status page.** One page in your browser at `/status`, refreshed every minute. This picture shows the idea, with sample data:

![Sample status page with checks, open alerts, strategies and recent daily scans](quant-service-status-page.svg)

**Checks.** They run every 5 minutes. A daily check looks at the latest trading day, so weekends and holidays cause no false alarms.

| Check | Warning | Problem |
|---|---|---|
| Service | Restarted by itself in the last day, or stopped by hand | Restarted 3 times in one hour, or no sign of life for 10 minutes |
| Market data | 98% to 99% of stocks updated, or data issues still open | Under 98% after all retries, or an owned stock has no price |
| Daily scan | Not finished by 07:00 New York time | Not finished by 09:00 New York time, or it failed 3 times |
| Signal delivery | A signal was not emailed after 3.5 hours. It may wait for the Trader's review | Not emailed after 6.5 hours |
| Email | One send failed | Failing for 1 hour |
| Research jobs | Running for over 6 hours | Failed 3 times |
| Disk space | Over 80% full | Over 90% full |
| Backup | Older than 2 days | Older than 4 days |
| Data subscription | Not used yet | The provider refuses the key |
| Agent program, Trader, Researcher, AI spending | See section 10 of the [agent design](agents-design.md) | |

While late data is still being tried again, market data shows a warning, not a problem. Once a day was given up, the problem stays until a later day works, so a long outage does not send "fixed" emails in between.

**Emails to you**

- A **problem** is emailed at once, then once a day until it is fixed or you mark it as seen. A second email tells you when it is fixed.
- A **warning** appears on the status page and in the weekly summary only.
- The **weekly summary** is due every Sunday at 08:00 New York time. If the machine sleeps then, it comes when it is awake again, and is still about the 7 days before that Sunday: scans completed, signals sent, warnings, and strategies by status.

Each email says what is wrong, what it means for your signals, and what to do next.

**If the whole machine stops**, it cannot email you. So the monitor also sends a "still alive" sign every 5 minutes, and another after each day's run, to a small watcher service outside the machine. If the signs stop for 30 minutes, or a day's run is missing, the watcher emails you. The proposed watcher is Healthchecks.io, whose [free plan](https://healthchecks.io/pricing/) covers 20 checks, and we need 2. The signs contain no stock or portfolio data. If our own email is failing, the monitor reports that to the watcher too.

**Opening the status page from another device.** The page is not on the public internet, because it is part of a private system. On a cloud server you reach it through a secure SSH connection, and on a Mac mini also from the machine itself.

## 3. How the modules work together

### 3.1 Daily flow

![Daily flow from market close to the Trader's decision](quant-service-daily-flow.svg)

The day's signals and model portfolio changes are saved in one step. If the scan fails halfway, nothing is saved and the job runs again.

### 3.2 Research flow

![Research flow from a proposed rule to live](quant-service-research-flow.svg)

The Researcher can train and revise drafts many times, but every variation is counted, and the bar for "not just luck" rises with the count.

### 3.3 When you trade

1. The Trader sends you an email based on signal 812.
2. You place the order with your broker.
3. You report the trade, and it is saved with `signal_id = 812`.
4. From then on, the scanner applies that strategy's sell rules to your holding.

You report it with the form on the signals page or on the command line. The trade is saved with your own key, so the Trader cannot record a trade you did not make.

## 4. Database tables

One SQLite file. **PK** marks the primary key, and `?` marks a column that may be empty. Times are in UTC, trading dates are New York dates, and percentages are stored as fractions (0.10 means 10%).

### 4.1 Market data

**`instruments`**: one row per stock or index fund, including delisted ones.

| Column | Type | Notes |
|---|---|---|
| `id` | integer, PK | Never changes, even if the symbol does |
| `market` | text | Always `US` for now |
| `provider_code` | text | The provider's permanent number. Unique within a market |
| `symbol` | text | The current ticker, such as `AAPL`. Can change |
| `name`, `sector?` | text | |
| `kind` | text | `stock` or `index_fund` |
| `currency` | text | Trading currency |
| `listed_on?`, `delisted_on?` | date | |
| `delist_reason?` | text | `failed`, `acquired` or `other` |

**`trading_days`**: exchange calendar.

| Column | Type | Notes |
|---|---|---|
| `market`, `date` | text, date, PK | |
| `closes_at` | datetime | Covers shortened days |

**`daily_prices`**

| Column | Type | Notes |
|---|---|---|
| `instrument_id`, `date` | integer, date, PK | |
| `open`, `high`, `low`, `close` | real | Adjusted for splits |
| `volume` | integer | Shares, adjusted for splits |
| `close_with_dividends` | real | Also adjusted for dividends and spin-offs. Used for returns |
| `close_as_traded` | real | No adjustment. Used for the minimum price limit |
| `updated_on` | date | When the provider last changed the row |

**`corporate_actions`**: used to keep your share counts right after a split, and to handle delistings.

| Column | Type | Notes |
|---|---|---|
| `instrument_id`, `ex_date`, `kind` | integer, date, text, PK | `split`, `dividend`, `spinoff` or `delisting` |
| `value?` | real | Split ratio, or cash per share |

**`fundamentals`**: one row per report, as first reported.

| Column | Type | Notes |
|---|---|---|
| `instrument_id`, `period_end`, `period_type`, `known_at` | integer, date, text, date, PK | Period type is `quarter` or `last_12m`. `known_at` is the SEC filing date |
| `revenue?`, `gross_profit?`, `net_income?`, `eps?` | real | |
| `operating_cash_flow?`, `capital_spending?` | real | |
| `total_assets?`, `total_equity?`, `total_debt?`, `shares_outstanding?` | real | |

**`universe_members`**

| Column | Type | Notes |
|---|---|---|
| `market`, `month`, `instrument_id` | text, date, integer, PK | Stocks that qualified that month |

**`data_runs`** and **`data_issues`**

| Table | Columns |
|---|---|
| `data_runs` | `id` PK, `market`, `mode` (`sample`, `full`), `date`, `status` (`running`, `ok`, `failed`), `rows_saved`, `coverage?`, `error?`, `error_type?`, `started_at`, `finished_at?` |
| `data_issues` | `id` PK, `run_id`, `instrument_id?`, `check_name`, `date`, `detail`, `resolved_at?` |

### 4.2 Strategies and research

**`strategies`**

| Column | Type | Notes |
|---|---|---|
| `id` | text, PK | `us-trend-12m` |
| `market` | text | One market per strategy |
| `idea` | text | Why it should work |
| `created_at` | datetime | |

**`strategy_versions`**

| Column | Type | Notes |
|---|---|---|
| `id` | integer, PK | |
| `strategy_id`, `version` | text, integer | Unique together |
| `rule` | JSON | The full rule |
| `rule_hash` | text | Unique, blocks submitting the same rule twice, even under another name |
| `chosen_params?` | JSON | Set by training |
| `status` | text | See section 2.7 |
| `created_at` | datetime | |

**`strategy_status_history`**

| Column | Type | Notes |
|---|---|---|
| `id` | integer, PK | |
| `version_id` | integer | |
| `from_status?`, `to_status` | text | |
| `reason`, `changed_by` | text | `checks` or `owner` |
| `changed_at` | datetime | |

**`experiments`**: one training run or final test.

| Column | Type | Notes |
|---|---|---|
| `id` | integer, PK | |
| `version_id` | integer | |
| `job_id?` | integer | The background job that ran it. Empty if it ran from the command line |
| `kind` | text | `train` or `final`. Only one successful `final` per version |
| `data_cutoff` | date | Last date of data used |
| `is_practice` | boolean | True on the free sample |
| `status`, `error?` | text | `running`, `done` or `failed` |
| `started_at`, `finished_at?` | datetime | |
| `code_version` | text | Fingerprint of the code that decides results |
| `config` | JSON | Period lengths, costs, allowed-stock limits |
| `summary?` | JSON | Main results |
| `report_path?` | text | Folder with the full report and trade list |

**`experiment_trials`**: every parameter set tried. This is the count used by the "just luck" check.

| Column | Type | Notes |
|---|---|---|
| `experiment_id`, `round`, `trial_no` | integer, PK | |
| `params` | JSON | |
| `train_result?`, `test_result?` | JSON | Only the best set in each round is tested. Round 0 holds each set's result over all unseen years |

**`check_results`**

| Column | Type | Notes |
|---|---|---|
| `id` | integer, PK | |
| `version_id`, `experiment_id?` | integer | |
| `stage` | text | `enter_paper`, `go_live` or `stay_live` |
| `check_name`, `value?`, `pass_mark`, `passed` | text, real, real, boolean | |
| `checked_at` | datetime | |

### 4.3 Signals and portfolio

**`signals`**

| Column | Type | Notes |
|---|---|---|
| `id` | integer, PK | |
| `version_id?` | integer | Empty for an early warning on a stock bought without a signal |
| `instrument_id` | integer | |
| `date` | date | Trading day it is based on |
| `action` | text | `buy` or `sell` |
| `reason` | text | `rule`, `loss_limit` or `financial_collapse` |
| `is_trial` | boolean | True if the version was on its paper trial when the signal was created |
| `facts` | JSON | Factor values and price |
| `status` | text | `new`, `decided` or `expired` |
| `expires_on` | date | 10 trading days later |

Unique on `version_id`, `instrument_id`, `date`, `action` and `reason`, with an empty version treated as a value.

**`scans`**: `market`, `date` PK, `sent` (0 for a day that was caught up later), `signals`, `finished_at`. Written together with everything the scan found, so a day is never scanned twice.

**`model_positions`**: the simulated account of each version. Prices and shares are as they were on the day of purchase.

| Column | Type | Notes |
|---|---|---|
| `id` | integer, PK | |
| `version_id`, `instrument_id` | integer | |
| `opened_on`, `open_price`, `shares` | date, real, real | |
| `cost`, `proceeds?` | real, real | After costs |
| `sell_reason?` | text | Decided, and waiting for the next opening price |
| `closed_on?`, `close_reason?` | date, text | |

**`model_buys`**: `version_id`, `place` PK, `instrument_id`. What each account buys at the next opening price.

**`model_values`**: the daily value of each simulated account, used for the go-live and retirement checks.

| Column | Type | Notes |
|---|---|---|
| `version_id`, `date` | integer, date, PK | |
| `value`, `cash`, `index_value` | real | Index fund value on the same scale |

**`decisions`**: what you decided. The Trader's advice is in `trader_reviews`, see section 6.3 of the [agent design](agents-design.md).

| Column | Type | Notes |
|---|---|---|
| `id` | integer, PK | |
| `signal_id` | integer | Unique, one decision per signal |
| `decision` | text | `buy`, `sell` or `skip` |
| `reasons`, `sources` | text, JSON | Links to news and filings used |
| `message_sent_at?` | datetime | |
| `created_at` | datetime | |

**`trades`**: what you really did.

| Column | Type | Notes |
|---|---|---|
| `id` | integer, PK | |
| `instrument_id` | integer | |
| `signal_id?` | integer | Empty if it was your own idea |
| `side` | text | `buy` or `sell` |
| `traded_on`, `shares`, `price`, `fees` | date, real, real, real | |
| `voided_at?` | datetime | Set when corrected |

**`instrument_preferences`**: `instrument_id` PK, `mode` (`watch` or `block`), `note?`. A watched stock is scanned even if it is too small for the universe.

### 4.4 System

| Table | Columns |
|---|---|
| `jobs` | `id` PK, `key` unique, `kind`, `payload` JSON, `status` (`queued`, `running`, `done`, `failed`), `attempts`, `crashes` (crashes and late data each have their own number of tries), `next_try_at`, `error?`, `created_at`, `started_at?`, `finished_at?` |
| `emails` | `id` PK, `subject`, `tried_at`, `error?`. Every email that was tried, without its text |
| `service_runs` | `id` PK, `started_at`, `heartbeat_at`, `stopped_at?`, `after_crash` |
| `events` | `id` PK, `type`, `recipient`, `payload` JSON, `status` (`pending`, `confirmed`, `expired`), `attempts`, `next_try_at?`, `created_at` |

**Monitoring**

| Table | Columns |
|---|---|
| `check_status` | `check_name` PK, `status` (`ok`, `warning`, `problem`), `detail`, `since`, `checked_at`. The latest result of each check |
| `check_history` | `id` PK, `check_name`, `status`, `detail`, `changed_at`. One row only when a status changes |
| `alerts` | `id` PK, `check_name`, `level` (`warning`, `problem`), `message`, `opened_at`, `seen_at?`, `fixed_at?`, `last_emailed_at?`, `fixed_emailed_at?` |

There is no table for settings. The loss limit, fees and pass marks are in `config.yaml`, so a change is visible in git.

### 4.5 Main relationships

- `instruments` has many `daily_prices`, `fundamentals`, `corporate_actions`, `signals` and `trades`.
- `strategies` has many `strategy_versions`.
- `strategy_versions` has many `experiments`, `check_results`, `signals` and `model_positions`.
- `signals` has at most one `decision`, and any number of `trades`.

## 5. API endpoints

Built today: everything that reads, except `/settings` and `/journal/summary`, and recording trades and decisions. The endpoints for the agents, and who may call what, are in section 6.1 of the [agent design](agents-design.md), which replaces the last column of these tables: today, everything not listed there is for you alone. There is no `/strategies/{id}/versions`: `POST /strategies` makes the next version if the name exists. The other changes (POST, PUT, DELETE) are on the command line, see the README. Web pages: `/login`, `/status`, `/signals`, `/portfolio`, `/strategies`, `/research` and `/stock`.

All API paths start with `/v1`, which the tables leave out. Web pages such as `/status` do not have it. R, T and O show who may call: Researcher, Trader, Owner.

### 5.1 Strategies and research

| Method and path | Purpose | Who |
|---|---|---|
| `GET /factors` | List factors and allowed ranges | R T O |
| `POST /strategies/validate` | Check a rule without saving it | R O |
| `POST /strategies` | Create a strategy with its first draft version | R O |
| `POST /strategies/{id}/versions` | Add a new draft version | R O |
| `GET /strategies` | List strategies, filter by status | R T O |
| `GET /strategies/{id}` | One strategy with all versions and status history | R T O |
| `POST /versions/{id}/experiments` | Start training. Returns a job | R O |
| `GET /versions/{id}/experiments` | List its experiments | R O |
| `GET /experiments/{id}` | Report of one experiment | R T O |
| `POST /versions/{id}/submit` | Run the final test and pass checks. Cannot be undone | R O |
| `GET /versions/{id}/checks` | Pass check results | R T O |
| `GET /versions/{id}/performance` | Model portfolio against the backtest and index fund | R T O |
| `POST /versions/{id}/retire` | Retire now, with a reason | O |

### 5.2 Signals and portfolio

| Method and path | Purpose | Who |
|---|---|---|
| `GET /signals` | List, filter by status and date | T O |
| `GET /signals/{id}` | One signal with facts and strategy | T O |
| `POST /signals/{id}/decision` | Skip, with a reason. Buying or selling is recorded as a trade | O |
| `GET /portfolio` | Holdings, value and gain in US dollars, age, earliest normal sell date | T O |
| `GET /trades` | Trade history | T O |
| `POST /trades` | Record a trade | O |
| `POST /trades/{id}/void` | Correct a mistake | O |
| `GET /journal` | Signals, decisions and how each turned out | T O |
| `GET /journal/summary` | Results by strategy, without holdings or amounts | R T O |
| `PUT /preferences/{instrument_id}` | Watch or block a stock | O |
| `DELETE /preferences/{instrument_id}` | Remove that preference | O |

### 5.3 Market data and system

| Method and path | Purpose | Who |
|---|---|---|
| `GET /instruments?query=` | Find a stock by symbol or name | R T O |
| `GET /instruments/{id}` | Details, latest factors | R T O |
| `GET /instruments/{id}/prices` | Daily prices. Agents get at most the last 12 months | R T O |
| `GET /instruments/{id}/fundamentals` | Financial reports. Agents get at most the last 8 quarters | R T O |
| `GET /data/status` | Last data run, last scan, open issues | R T O |
| `POST /data/run` | Run the daily job again for a date | O |
| `GET /jobs/{id}` | Job progress and errors | R T O |
| `GET /events?status=pending` | Fetch missed events (own events only) | R T O |
| `POST /events/{id}/confirm` | Confirm an event was received | R T O |
| `GET /settings`, `PUT /settings/{key}` | Read or change settings | O |
| `GET /health` | Is the service running, and is it the practice copy | Anyone local |
| `GET /stock?symbol=&as_of=` | A web page with one stock's prices and reports as known on a date. No `/v1` | O |

**Monitoring**

| Method and path | Purpose | Who |
|---|---|---|
| `GET /status` | The status page. No `/v1` | O |
| `GET /monitor/checks` | Latest result of every check | T O |
| `GET /monitor/history` | Daily runs and status changes, last 30 days by default | O |
| `GET /monitor/alerts` | Open and past alerts | T O |
| `POST /monitor/alerts/{id}/seen` | Stop the daily reminder for this alert | O |

**Why agents get limited data:** Sharadar's licence allows a hosted AI service to receive only limited excerpts, never a full table or a stock's full history. The AI service must also not train on them and must delete them within 30 days. The API enforces the size limits. The agent design must confirm the other two with the AI service we choose.

### 5.4 Examples

`POST /v1/versions/7/experiments` returns `202 Accepted`:

```json
{ "job_id": 341, "experiment_id": 58, "status": "queued" }
```

`GET /v1/signals/812` (made-up values):

```json
{
  "id": 812,
  "action": "buy",
  "reason": "rule",
  "date": "2027-08-16",
  "expires_on": "2027-08-30",
  "status": "new",
  "is_trial": false,
  "instrument": { "id": 2051, "market": "US", "symbol": "EXMPL", "name": "Example Inc", "currency": "USD" },
  "strategy": { "id": "us-trend-12m", "version": 2, "version_id": 7 },
  "facts": {
    "close": 42.5,
    "return_12m_rank": 0.93,
    "price_vs_avg_200d": 0.18
  },
  "earliest_normal_sell": "2027-11-17"
}
```

`earliest_normal_sell` assumes you buy on the next trading day.

Errors always have the same shape:

```json
{ "error": { "code": "RULE_INVALID", "message": "min_holding_months must be 3 or more", "field": "min_holding_months" } }
```

| Status | Meaning |
|---|---|
| 401, 403 | Unknown caller, or not allowed for this key |
| 404 | Not found |
| 409 | Not allowed in the current status, such as submitting a version twice |
| 422 | Rule or request is invalid |

## 6. Technology

| Part | Choice | Why |
|---|---|---|
| Language | Python | Best library support for this work |
| API | FastAPI | Validates requests and generates API documentation pages |
| Database | SQLite | One file, nothing to install or manage, easy to copy as a backup |
| Calculations | pandas and NumPy | Fast enough for daily data |
| Calendar | `exchange_calendars` | Knows US holidays and shortened days |
| Backtester | Written for this project | Must share code with the scanner, and needs the 3-month rule |

**Size estimate:** the provider lists about 21,000 stocks since 1997, including delisted ones. That is roughly 40 million price rows, or several GB. SQLite can hold this. If research becomes slow, the first step is to cache calculated factors in files. Moving to PostgreSQL would be needed only if several machines had to write at once.

## 7. Code layout

```
long-trade-system/
  docs/
  quant_service/
    api/            routes, keys and roles
    advice/         the agents' reviews, research rounds, runs and briefings
    jobs/           the daily service: schedule, worker, practice
    ingestion/      provider adapters, quality checks
    data_view/      point-in-time reads
    rules/          rule format, factors, buy and sell decisions
    research/       trainer, backtester, reports
    registry/       versions, status, pass checks
    scanner/        daily scan, model portfolios
    portfolio/      trades, holdings, journal
    notifier/       events
    monitor/        checks, alerts, status page
    db/             tables and migrations
  strategies/       the rules, one file each
  tests/
    unit/           one part at a time, with hand-calculated answers
    integration/    parts working together, from download to report
  data/             database, reports, backups (not in git)
  deploy/           starts the service by itself on a Mac or Linux
  config.yaml       fees, limits (no secrets)
  .env              provider key, email password and keys (not in git)
```

## 8. When something goes wrong

| Problem | What happens |
|---|---|
| Provider is down or late | Retries for 3 hours, then skips the day, and the monitor emails you |
| Machine off, asleep or restarting | Catches up in order when it is back. Only the newest day sends signals. After a sleep, the checks wait 5 minutes so that the sleep itself causes no alerts |
| Scan crashes | Nothing is half-saved. The job runs again, up to 3 times |
| An agent is down | Events wait and are retried. The agent can also fetch them |
| Subscription is cancelled | The licence requires deleting downloaded data, including backups, within 30 days. After an annual plan or 12 monthly payments you may keep a copy. Reports, signals and trade records may always be kept |
| Provider corrects old data | New values are saved. Finished experiments keep their cutoff date and results |
| Database damaged | Stop the service and run `quant restore` with a nightly backup, kept for 30 days. It is on the same disk, so copy one elsewhere now and then |

The operating system restarts the service automatically if it stops. Section 2.11 explains how you hear about problems, including when the whole machine is down.

## 9. Tests that matter most

Every build step comes with unit tests and integration tests. They use made-up companies and need no internet. A few extra checks against the provider's real free sample run only when asked for. The tests below matter most; All of them exist. Test 5 uses made-up random prices until the full history is available. In test 7, the machine itself is not switched off: the test checks that the signs of life are sent, and the outside watcher does the rest.

1. **No future data:** delete everything after date X, run the scan for X, and get the same signals as with full data.
2. **Same result:** running the scanner day by day gives the same trades as the backtest for that period.
3. **3-month rule:** no normal sell ever happens before 3 months, across random rules.
4. **Known answers:** a small hand-calculated example with a split, a dividend and a delisting.
5. **Noise test:** random rules on real data should almost never pass the checks. If they do, the checks are too weak.
6. **Run twice:** repeating any daily job creates no duplicate signals.
7. **Alarm test:** break each part on purpose and check that the right alert arrives, including switching the whole machine off.

## 10. Build steps

| Step | Contents | You can check |
|---|---|---|
| 1 | Tables, data ingestion, data view and basic monitor, first on the provider's free sample of 30 large companies | Prices and reports for stocks you know, and a first status page |
| 2 | Factors, rule engine, backtester | A report for one trend rule against an index fund |
| 3 | Trainer, registry, pass checks | A rule passing or failing with reasons |
| 4 | Scanner, model portfolio, notifier, portfolio, alert emails and outside watcher | Daily paper signals, and an email when you switch the service off |

The API grows with each step. It accepts calls from the same machine only, and since step A1 every caller needs a key. **Practice.** On the free sample no strategy can really reach its paper trial. `quant practice` plays the last weeks day by day on a copy of the database, as if it had, and writes the emails to files. Your own data does not change.

Phase 1 of the high-level plan covers steps 1 and 2, and phase 2 covers steps 3 and 4. Until the Trader agent exists, the notifier emails plain alerts directly to you.

## 11. Not in this version

- Hong Kong stocks.
- Placing orders, short selling, options and borrowed money.
- Machine learning models. Training here means choosing the best values for a rule's parameters. With so few separate 3-month periods, more complex models would mostly learn noise.
- News analysis, which is the Trader's job.
- Combining several strategies into one portfolio plan. Each strategy is judged by itself.

## 12. Choices for you to review

| # | Question | Proposed answer | What it affects |
|---|---|---|---|
| 1 | How strict are the pass checks? | Section 2.7 | Stricter means fewer strategies, and possibly none for a while |
| 2 | Which stocks are allowed? | Turnover and price limits in section 2.4 | Smaller stocks are harder to trade and have worse data |
| 3 | How many positions per strategy? | 20 | Fewer means bigger swings |

**Decided**

- 2026-12-25: signals from a rule on its paper trial are sent to you, clearly marked "trial".
- 2026-12-25: US market first. Hong Kong is postponed.
- 2026-12-25: the data provider is Sharadar. Nothing to buy until step 1 works on the free sample.
- 2026-12-25: portfolio total in US dollars, messages by email, and a loss limit of 50%.
- 2026-12-25: runs on a 24-hour machine, either a cloud server or a Mac mini. Replaced on 2026-12-26: first about 3 months [on your MacBook Air](mac-setup.md), then AWS.
- 2026-12-25: the service has a monitor (section 2.11). Its limits and the outside watcher are proposals.

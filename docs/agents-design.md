# AI agents: detailed design

Status: approved 2026-12-26, with the proposed answers in section 13. Steps A1 to A4 are built: the Trader reviews every new signal before it is emailed to you, and the Researcher looks for rules once a month. The results of the Trader's advice (step A5) are not built yet. Parent document: [high-level design](high-level-design.md). It builds on the [quant trading service](quant-service-design.md), called "the service" here.

This document covers the two AI agents: the Quant Trader and the Quant Researcher.

**Short on time?** Read sections 1, 2 and 13. Section 13 lists the four choices you made.

## 1. The design in one minute

- The **Quant Trader** reviews every signal before you see it. It reads recent news and company filings, looks for a reason not to follow the signal, and writes a short explanation. You get one email with its advice.
- The **Quant Researcher** works on the first weekend of each month. It proposes new rules, has the service train and test them, and sends you a short report.
- **The agents advise, code decides, and you trade.** Neither agent can place an order, send an email, change a pass check, put a rule live, or record a trade.
- **The Trader checks a signal; it does not predict.** It may skip a buy only for a reason on a fixed list. A sell signal always reaches you, even if the Trader disagrees.
- **If the AI fails, you still get your signals.** After 3 hours without a review, the service sends the plain email you get today.
- Expected cost: about **$1 to $5 a month** with Claude Haiku 5.5 during the 3-month test, with a hard stop at $10. With Claude Opus 5.6 it would be $10 in a quiet month and $25 in a busy one (section 7).

## 2. How the parts fit together

![The agent program talks to the service only through its API, and reads news and filings from outside](agents-overview.svg)

The agents are **a second, small program** on the same machine as the service. This matters for three reasons:

1. If an agent crashes or hangs, the nightly scan, the alerts and the emails carry on.
2. The agent program never opens the database. It can do only what the API allows its key to do.
3. The service stays free of AI, so its results can still be repeated and checked.

| Part | Responsibility |
|---|---|
| Runner | Fetches waiting events every minute, starts a run, enforces limits, checks the answer |
| Service client | Calls the service's API with that agent's key |
| Trader | Instructions, briefing and tools for reviewing a signal |
| Researcher | Instructions, briefing and tools for finding rules |
| Sources | Reads filings from SEC EDGAR. Web search and page reading run at Anthropic |
| Budget | Adds up the cost of each run and stops at the limit |
| Run log | Writes every step to a file, so you can see why an agent said something |

A **run** is one short piece of work, such as reviewing signal 812. Each run starts fresh with a **briefing**, which is a summary put together by code. What an agent needs to remember is in the database, not in a long conversation, so a restart loses nothing.

### Why not Anthropic's hosted agents?

Anthropic also offers Managed Agents, where it runs the whole agent for you. I recommend running our own small loop with the normal Claude API instead:

- Hosted sessions are kept until you delete them [1]. Your Sharadar licence requires AI services to delete excerpts within 30 days [2].
- The service listens only on its own machine, so a hosted agent could not reach it without opening it up.
- Each run is short and simple, so there is little to gain.

## 3. Quant Trader

### 3.1 What it does

![How a signal becomes an email with the Trader's review](agents-trader-flow.svg)

A run takes a few minutes. Up to three run at the same time, with sell signals first. Reviews should be ready long before the US market opens, which is normally 14:30 in Dublin.

### 3.2 What it may advise

| Signal | The Trader may say | What reaches you |
|---|---|---|
| Buy | `buy` | In the email, with reasons for and against |
| Buy | `skip` | One line in that day's email. If the day has only skips, they wait for the Sunday summary |
| Sell, including early warnings | `sell` | In the email |
| Sell, including early warnings | `hold` | **Still in the email**, with the rule's reason first and the Trader's second |

A skipped signal stays open, so you can still follow it. The Sunday summary lists all skips of the week.

**Reasons to skip a buy or hold a sell.** The Trader must choose one from this list:

| Reason | Example | Proof needed |
|---|---|---|
| `being_acquired` | A signed takeover fixes the price, so the trend is over | Link and quote |
| `accounting_or_fraud` | An investigation, or results that must be corrected | Link and quote |
| `survival_in_doubt` | The company warns it may not be able to continue | Link and quote |
| `one_time_event` | The price or profit jumped because of a single event that will not repeat | Link and quote |
| `wrong_data` | The service's figure does not match the company's own filing | Link to the filing, and quote |
| `too_concentrated` | One sector would be more than 30% of your holdings | Calculated by the service |

For the last one, the service assumes you buy for as much as your average holding. It applies only from 5 stocks on, because with fewer almost every sector is above 30%.

`accounting_or_fraud`, `survival_in_doubt` and `too_concentrated` can never be reasons to hold.

**"The stock looks expensive" or "the market looks nervous" are not on the list.** The rule was tested on many years of data, and the Trader's opinions cannot be. A free hand to override it would remove the only part of the system that has been tested.

### 3.3 The briefing

Code prepares this, so every review starts from the same facts:

- The signal, its facts, and whether the rule is on trial.
- The rule in words, its backtest result, and how its model portfolio is doing.
- The stock's factors and ranks, and 12 month-end prices shown as percentage changes.
- Your holdings as symbol, sector, share of the total, and age. **Never dollar amounts.**
- Earlier reviews of this stock, and open data problems.

### 3.4 Tools

| Tool | What it does | Limit in one run |
|---|---|---|
| `get_stock_facts` | Factors, month-end price changes, and growth, margins and debt for the last 8 quarters, to compare | 5 similar stocks. The signal's own stock is already in the briefing |
| `list_filings` | SEC filings of the last 13 months: reports, important events, takeovers | The signal's company only |
| `read_filing` | One part of a filing, such as risks or results | 5 parts of about 7,500 tokens (roughly 5,000 words) |
| `web_search` | Search recent news | 6 searches |
| `web_fetch` | Open a page it found | 8 pages of about 5,000 tokens |
| `submit_review` | Hand in the review. Ends the run | Once |

The limits count for the whole run. Anthropic starts counting searches and pages again when the Trader has to be reminded to hand in, so our program takes the web tools away then. It also does that after 70,000 tokens, when only handing in is left, and for the Researcher also saving an idea or a note and checking a rule. An answer with a wrong shape that had searches in it is not asked for again, because Anthropic would not count those searches. The run fails instead and is tried again.

Filings cover only the signal's own company, and one part has about 7,500 tokens. Both were larger in the first plan. They were cut because Haiku costs five times as much for requests above 100,000 tokens.

Similar stocks are allowed stocks of the same sector that trade for about the same amount of money each day. There is no tool that trades, sends email, runs code or reads files. The web tools are set to give their results directly (`allowed_callers: ["direct"]`), so our code can see which pages were really opened.

### 3.5 The review, and how code checks it

```json
{
  "verdict": "buy",
  "skip_reason": null,
  "proof": null,
  "summary": "The trend is supported by growing orders. No event was found that breaks the rule's idea.",
  "reasons_for": [ { "text": "Orders grew in each of the last three quarters.", "source": "https://www.sec.gov/..." } ],
  "reasons_against": [ { "text": "One customer makes up a third of revenue.", "source": "https://www.sec.gov/..." } ],
  "would_prove_it_wrong": "Orders fall for two quarters in a row."
}
```

A skip or a hold has a listed reason and its proof:

```json
{
  "text": "The company agreed to be bought for a fixed price.",
  "source": "https://www.sec.gov/...",
  "quote": "On 3 August 2027 we signed a merger agreement under which each share will receive $85.00 in cash."
}
```

Before saving it, code checks that:

1. The verdict fits the signal, and a skip or hold has a listed reason with proof. The Trader must have opened the page in this run, and **the quote must really be in the text it saw there**, word for word. For `wrong_data` the page must be a filing at the SEC. `too_concentrated` needs no proof, because the service calculates it.
2. Every reason names its source. That is a link that **the Trader really opened in this run**, or the place of one single figure or date in the briefing that really exists, such as `briefing.stock.factors.return_12m`. A whole section, such as `briefing.stock`, is refused. A search result it did not open does not count. A reason without a source is refused.
3. There is at least one reason against. "For" and "against" are always about following the signal, also when the advice is to skip. If it found none, it must say what it looked at.
4. The texts are short enough to read in an email. The Trader is asked for a summary of about 70 words, and code accepts at most 800 characters.

A review that fails goes back once with the list of problems. If the second try fails too, the run counts as failed.

These checks prove that a page was opened and that the quoted words are on it, not that the Trader understood them. So a skip or a hold always shows you the quote and the link, and you can judge it yourself. Code also cannot tell whether a reason that names a figure of the briefing is really about news. Such a reason is shown with "[no link]", so you can see which statements have no page behind them. Only links are saved.

### 3.6 The email

The service writes it. **Figures come from the service and words from the Trader**, and the two are kept apart. Example with a made-up company:

```text
Subject: Buy signal: EXMPL. Skipped: OTHER

BUY EXMPL, Example Inc (signal 812)
  Strategy: us-trend-12m version 2, live
  Closing price: 42.50 USD
  Return over 12 months: higher than 93% of the allowed stocks
  If you buy on the next trading day, the earliest normal sale is on 2027-11-17.

  The Trader's advice: BUY
  The trend is supported by growing orders. No event was found that breaks the rule's idea.
  For:      Orders grew in each of the last three quarters. [1]
  Against:  One customer makes up a third of revenue. [2]
  Wrong if: Orders fall for two quarters in a row.
  [1] https://www.sec.gov/...   [2] https://www.sec.gov/...

SKIPPED BY THE TRADER
  OTHER, Other Corp (signal 813, open until 2027-08-30): the company is being acquired. The company agreed to be bought for a fixed price. The page says: "On 3 August 2027 we signed a merger agreement under which each share will receive $85.00 in cash." [3]
  [3] https://www.sec.gov/...
  You can still follow a skipped signal while it is open.

Nothing was bought or sold for you. If you trade, record it, so that your holding is watched: http://localhost:8321/signals
```

**How long the email waits**

- Until the Trader is done with every signal of the day, or has given up on it. Usually that takes a few minutes.
- At most 3 hours after the signals were made. Then the email goes out, and says which signals were not reviewed.
- If the Mac slept meanwhile, the Trader gets half an hour after it wakes up. After 6 hours the email goes out in any case, as soon as the Mac is awake. That is also true after a whole weekend asleep. Only a buy signal that is no longer open (after 10 trading days) is not sent. A sell signal always is.
- Not at all if you never started the agents, or if `review_signals` is `false` in `config.yaml`. `uv run quant daily` does not wait either.

### 3.7 Does the Trader help?

The service works this out from prices, so the Trader cannot mark its own work. For each reviewed buy signal it calculates the result after 3, 6 and 12 months against the index fund, in three groups: **advised**, **skipped**, and **what you really bought**.

- The table is on the web page and in the first weekly summary of each quarter.
- Below 30 skipped signals with a 12-month result, it says "too few to judge". This will probably take more than a year.
- After that, if the skipped stocks did better than the advised ones, the email suggests taking away the right to skip. You decide.

The Trader **cannot be backtested**. The AI already knows what happened to past stocks, and web search shows later news. Only signals from now on count.

## 4. Quant Researcher

### 4.1 What it does

![The monthly research round, from an idea to a paper trial](agents-researcher-flow.svg)

A **research round** starts on the first Saturday of the month, after Friday's scan is finished, and must end on Sunday at 18:00 New York time, which is normally 23:00 Irish time. No scan is due in between, so training never competes with one for memory. After that, nothing new can start in the round, also when the Mac wakes up later. An unfinished round is closed with a report of what was done.

- If the Mac is off that Saturday, the round starts on Sunday, as long as at least 6 hours are left. Otherwise it starts on the next weekend.
- Rounds start by themselves only with the full history. On the free sample you start a practice round by hand (section 12).
- `find_rules: false` in `config.yaml` switches the Researcher off. The Trader goes on.

1. **Look back.** It reads which rules passed, failed or were retired, and its own notes about why.
2. **Think first.** It writes down an idea and why it should work *before* it sees any result. The service saves this with a time. Before that it must open at least one page with published research about the idea, and the link is in your report.
3. **Write the rule** in the fixed format. The service refuses anything outside the limits, such as holding for less than 3 months.
4. **Train.** The service trains it in the background, and a new run reads the result.
5. **Decide:** improve it once or twice, drop it with a lesson, or submit it for the final test.
6. **Report** to you, by email and on the web page `/research`. The words are the Researcher's. The service adds what was really done, with all figures: the ideas as they were written down before any result, every training run and final test, and the result of each check next to what was needed.

### 4.2 Limits, enforced by the service

| Limit | Value | Why |
|---|---|---|
| New strategies in a round | 2 | A few ideas thought through are better than many guesses |
| Training runs in a round | 6 | Every variation makes the "just luck" check stricter for all later rules |
| Final tests | 1 a round, 4 a year | Each one uses the reserved years, which lose their value with repeated use |

**The last limit closes a gap.** Today each *strategy* can be submitted 3 times. An agent could avoid that by giving the next rule a new name. The new limits count all strategies together.

More rules that the service enforces:

- Every new strategy needs an idea of its own, saved before it, with a link to research. The agent program checks that the page was really opened in that run. It cannot check that the page supports the idea. Improving a strategy does not need a new idea, also when it is from an earlier round.
- Only one training run or final test at a time.
- The Researcher may submit only rules that it made itself, and only if the newest training passed every check.
- Final tests that you start yourself count towards the 4 in a year, because they use the same reserved years. They are never refused because of it: this limit is only for the Researcher.

**The Researcher sees only "passed" or "failed" from a final test**, not the figures. Otherwise it would slowly learn what worked in the reserved years, and they would no longer be a fair test. You still see everything.

### 4.3 The briefing and tools

The briefing has the factors, the rule format and limits, every strategy with its status and training results, its earlier notes, how live rules and paper trials are doing, and what is left of the limits. It holds nothing about your holdings or trades, and not the reason you gave when you retired a rule.

| Tool | What it does |
|---|---|
| `web_search`, `web_fetch` | Find published research. 5 searches and 3 pages in a run, because a study in a PDF is read whole and can have 125,000 tokens. Left out when little of the round's money is left |
| `save_idea` | Record the idea and the reason. Needed before every new strategy |
| `check_rule` | Check a rule without saving it |
| `train_rule` | Save a draft and start training. Ends the run |
| `get_experiment` | Read a training report |
| `submit_rule` | Start the final test. Cannot be undone. Ends the run |
| `save_note` | Keep a lesson, or wish for a new factor |
| `finish_round` | Hand in the report. Ends the round |

A new factor needs code, so the Researcher can only wish for one. You see the wish in the report and decide if it gets built.

### 4.4 What to expect

- **Many rounds will find nothing, and that is healthy.** The checks are strict. A report that says "two ideas tried, both dropped" is a normal result.
- The AI knows market history from its training, so its ideas can look better in a test than they are. The paper trial of at least 6 months is the real check, because nobody knows that period yet.
- On the free sample the Researcher can only practise. Its results mean nothing until you have the full history.

## 5. What each agent may do

| | Trader | Researcher | You |
|---|---|---|---|
| Read signals and stock facts | Yes, limited | No | Yes |
| See holdings | Shares of the total only | No | Yes |
| Save a review | Yes | No | No |
| Create, train and submit rules | No | Yes, within limits | Yes |
| See final test figures | No | No | Yes |
| Record a trade or your decision | No | No | Yes |
| Retire a rule, change settings | No | No | Yes |
| Skip the pass checks | No | No | No |

Each has its own random key. The service keeps all keys in `.env`. The agents have a separate file, `.env.agents`, with only the two agents' keys, the key for Anthropic and your contact address for the SEC. Their program never opens `.env`, because your own key and your email password are in there. The service checks the key and applies the limits itself, so a mistake in the agent program cannot get around them. Every address of the API is for you alone unless it is on a short list, so a forgotten one stays closed. `uv run quant keys` makes the keys and copies the agents' keys. Run it once more after step A4 to get the Researcher's.

## 6. Changes to the service

The approved service design planned for the agents. Writing this design showed some things that should change. Rows 1, 2, 5, 8 and 9 were built in step A1, row 3 in step A3, and rows 4, 6 and 7 in step A4.

| # | Change | Why |
|---|---|---|
| 1 | Keep the Trader's review in its own table, separate from your decision | Today one `decisions` row holds both, and recording a trade overwrites the reasons with "Traded". You could never compare the Trader's advice with what you did |
| 2 | Agents fetch events, and the service does not push them | One way to deliver is enough, and the agent program needs no open address |
| 3 | The email about signals waits for the reviews, for up to 3 hours | So you get one email, not two |
| 4 | Limits across all strategies, and hidden final test figures | Section 4.2 |
| 5 | Agents get month-end changes, not 12 months of daily prices | They do not need more, and it sends less licensed data |
| 6 | Training and final tests can run as background jobs, at weekends | Today they run only from the command line |
| 7 | Status history can say "researcher" | Today every new draft is recorded as made by you |
| 8 | A form on the signals page to record a trade or a skip | Easier than the command line. See choice 4 |
| 9 | Keys for the API, and your own key once per browser for the web pages | Today every program on the machine can read everything, including your portfolio page |

### 6.1 API endpoints

All paths start with `/v1`. R, T and O mean Researcher, Trader and Owner. All other reading endpoints are for you alone.

| Method and path | Purpose | Who | State |
|---|---|---|---|
| `GET /events?status=pending` | Waiting events, own events only | R T O | Built in A1 |
| `POST /events/{id}/confirm` | The work for this event is done | R T | Built in A1 |
| `POST /agent-runs` | Start a run. Refused if it could go over the month's budget | R T | Built in A1 |
| `POST /agent-runs/{id}/finish` | Result, tokens and cost | R T | Built in A1 |
| `POST /agent-program` | A sign of life every minute: what the program works on, what was spent, and what stops it | R T | Built in A3 |
| `POST /practice/email` | The emails you would get about practice signals, as files. Only on the practice copy | T | Built in A3 |
| `GET /agent-runs` | List runs and costs | O | Built in A1 |
| `GET /signals/{id}/briefing` | Everything in section 3.3 | T O | Built in A1 |
| `POST /signals/{id}/review` | Save the review | T | Built in A1 |
| `POST /signals/{id}/decision` | Skip a signal. Buying or selling is recorded as a trade | O | Built in A1 |
| `GET /instruments/{id}/summary` | Factors, month-end changes, quarterly ratios | T O | Built in A1 |
| `GET /research/briefing` | Everything in section 4.3 | R O | Built in A4 |
| `POST /research/notes` | Save an idea, a lesson or a wish | R | Built in A4 |
| `POST /research/rounds/{id}/finish` | Close the round with its report | R | Built in A4 |
| `POST /practice/round` | Start a practice round. Only on the practice copy | R | Built in A4 |
| `POST /strategies/validate` | Check a rule | R O | Built in A4 |
| `POST /strategies` | Save a draft: a new strategy, or the next version of one with the same name | R O | Built in A4 |
| `POST /versions/{id}/experiments` | Train as a background job | R O | Built in A4 |
| `POST /versions/{id}/submit` | Final test as a background job. Cannot be undone | R O | Built in A4 |
| `GET /experiments/{id}` | A report. For R, final tests show only passed or failed | R O | Limit built in A4 |
| `GET /journal/summary` | The results in section 3.7 | R T O | Planned |
| `POST /trades`, `POST /trades/{id}/void` | Record or correct a trade | O | Built in A1 |

### 6.2 Events

| Event | For | When |
|---|---|---|
| `signal.created` | Trader, and you | A rule matches. Your copy waits for the review |
| `research.due` | Researcher | A round starts |
| `experiment.finished` | Researcher | Training or a final test ended, or was given up |
| `research.closed` | You | A round ended. This is the report by email |
| `strategy.status_changed` | You | As today |

### 6.3 New tables

`?` marks a column that may be empty. These belong to the service, like all tables. The first two exist since step A1, and `agent_programs` since step A3. The research tables and the changes below them exist since step A4.

**`trader_reviews`**: one per signal.

| Column | Type | Notes |
|---|---|---|
| `id` | integer, PK | |
| `signal_id` | integer | Unique |
| `run_id` | integer | Which run wrote it |
| `verdict` | text | `buy`, `skip`, `sell` or `hold` |
| `skip_reason?` | text | From the list in section 3.2 |
| `proof?` | JSON | Text, link and quote. Empty if the advice follows the signal, and for `too_concentrated` |
| `summary`, `would_prove_it_wrong` | text | |
| `reasons_for`, `reasons_against` | JSON | Text with link |
| `created_at` | datetime | |

`decisions` keeps its columns and from now on holds only what **you** decided.

**`agent_runs`**

| Column | Type | Notes |
|---|---|---|
| `id` | integer, PK | |
| `key` | text | Such as `review:812`. Prevents doing the same work twice |
| `agent` | text | `trader` or `researcher` |
| `status` | text | `running`, `done`, `failed` or `gave_up` |
| `attempt` | integer | |
| `model`, `prompt_version` | text | So a change in quality can be traced |
| `input_tokens?`, `cached_tokens?`, `output_tokens?`, `searches?` | integer | Empty while the run goes on, and if it was cut off: then nobody knows them |
| `cost_usd` | real | Until the run ends, the most it may cost. So runs at the same time cannot go over the month's limit together. A run that was cut off keeps this amount |
| `error?` | text | |
| `round_id?` | integer | The research round. Empty for the Trader |
| `started_at`, `finished_at?` | datetime | |
| `seen_at?` | datetime | When the program last said that it is working on this run |

`key` and `attempt` together are unique.

**`agent_programs`**: `agent` PK, `started_at`, `seen_at`, `stopped_at?`, `problem?`, `spent_usd`. One row per agent with its newest sign of life. `events` also has `without_review`: this signal reached you without the review it should have had.

**`research_rounds`**: `id` PK, `name` unique (such as `2027-01`), `is_practice`, `status` (`open`, `closed`), `report?`, `unfinished_because?`, `started_at`, `ends_at`, `closed_at?`. At most one is open. A closed one has either a report or the reason why it was not finished.

**`research_notes`**: `id` PK, `round_id`, `version_id?`, `kind` (`idea`, `lesson`, `factor_wish`), `text`, `sources` JSON, `created_at`

**Changed:** `events` gets the new types and recipients, `jobs` the kinds `train` and `final`, `experiments` a `job_id`, and `strategy_status_history` the value `researcher`.

## 7. AI model and cost

**During the 3-month test, both agents use Claude Haiku 5.5, with the limits in section 7.1.** The rest of this section describes the first choice, Opus, which is one of the candidates after the test.

**Claude Opus 5.6** for both agents, through Anthropic's API. The name is in `config.yaml`, so changing it is one line.

Prices on 2026-12-26 [3]: $4 per million tokens read, $5 when also stored for reuse, $0.20 when read again from storage, and $20 written. Web searches are $10 per 1,000. Opening pages and SEC filings costs only the tokens.

| | One Trader review | One research round |
|---|---|---|
| Read and stored | 70,000 tokens, $0.35 | 400,000 tokens, $2.00 |
| Read again | 480,000 tokens, $0.10 | 3 million tokens, $0.60 |
| Written, including thinking | 10,000 tokens, $0.20 | 60,000 tokens, $1.20 |
| Searches | 4, $0.04 | 20, $0.20 |
| **Total** | **About $0.70** | **About $4** |

| Month | Reviews | Total |
|---|---|---|
| Quiet | 8 | About $10 |
| Busy, such as when a new rule starts and fills its portfolio | 30 | About $25 |

These are my estimates before VAT. The first real runs will show the true numbers. Claude Sonnet 5.6 costs half as much per token.

**Limits**

| Limit | Value | When reached |
|---|---|---|
| One review | $0.50 ($3 with Opus), 25 steps or 15 minutes | The run fails, and the plain signal is sent |
| One research round | $2 ($10 with Opus) | The round is closed with a report |
| One run in a research round | $0.60 ($4 with Opus) | The run fails and is tried again. A run that was cut off counts with this amount, so a restart does not use up the round |
| One month | $10 ($40 with Opus), with practice reviews and made-up cases | Agents stop until next month. Signals arrive as plain emails, without waiting |

The program checks the limit before each request. It counts the most that request could cost: the text so far with the newest results of tools, a full answer, and every search and page that is still allowed. A request that was sent but got no answer counts with that most, because Anthropic may have done the work. The month limit comes from our own count. As a second lock, set a monthly spend limit in your Anthropic account too.

Anthropic adds up the rounds of web searches inside one request, and its price page does not say whether a long sum costs the higher price of Haiku. Our count assumes that it does, so it can be too high but not too low.

**What you need:** an Anthropic API account. It is separate from a Claude subscription, and the smallest first payment is $5. Max, Ultra and Team subscriptions include some monthly API credits [3].

### 7.1 A cheaper model for the 3-month test

Status: **decided on 2026-12-26.** You want to spend less at the start and choose the final model after 3 months.

**Claude Haiku 5.5 is used for both agents during the test**, with the month's limit lowered from $40 to $10.

| Model | One review | Quiet month | Busy month | Fits the Sharadar licence? |
|---|---|---|---|---|
| **Claude Haiku 5.5** | $0.06 to $0.13 | $1 to $2 | $2 to $5 | Yes, same terms as in section 8 |
| Claude Sonnet 5.6 | $0.36 | $5 | $13 | Yes |
| Claude Opus 5.6 | $0.70 | $10 | $25 | Yes |
| OpenAI GPT-6 Luna | About the same as Haiku | $1 to $2 | $2 to $5 | Yes: no training by default, logs kept up to 30 days [7] |
| Google Gemini, free plan | $0 | $0 | $0 | **No.** Google keeps prompts for 55 days [8], and the licence allows 30 |
| Free models at OpenRouter and similar | $0 | $0 | $0 | **Not safely.** Each model has another provider with its own rules, and models can disappear |
| A model on your own Mac | $0 | $0 | $0 | Yes, the licence allows it [2] |

The first 3 real reviews on 2026-12-26 cost $0.09 to $0.18 by our count, and $0.04 to $0.18 if only truly long requests cost more. The costs in the table use the token estimates above, 8 or 30 reviews and one research round. Haiku costs five times more for each request above 100,000 tokens, which explains its range. At these prices, web searches ($0.04 a review) are most of the cost.

- **Why Haiku and not GPT-6 Luna?** They cost the same per token. With Haiku, moving to Sonnet or Opus later needs a new model name and new test runs, not a second way of talking to an AI service.
- **Why not a model on the Mac?** One that fits in a MacBook Air is much weaker at multi-step work. It has no web search of its own, and it would compete for memory with the nightly scan, which needs about 5.4 GB with the full history.
- **What you give up:** Haiku is clearly weaker than Sonnet in Anthropic's own tests of office work, 1620 against 1840 points [9]. It will probably miss more. The protections stay the same: sells always reach you, a skip needs a listed reason and a quote from an opened page, and figures come from the service.

**Changes to the plan for the test**

| Setting | First plan | During the test |
|---|---|---|
| Model | Claude Opus 5.6 | Claude Haiku 5.5, still one line in `config.yaml` |
| One month | $40 | $10 |
| One review | $3 | $0.50. After about 70,000 tokens the Trader must hand in its review |
| One research round | $10 | $2 |

These values are in `config.yaml`. Both agents think at the level `high`, one above the model's normal one, because the extra tokens cost less than a cent.

Practice reviews and made-up cases count toward the month's $10 too. The service does not know about them, so the agent program keeps its own count in `data/agent-spending.jsonl`. A run that was cut off counts with the most it may cost.

**How you choose the model after 3 months**

1. Run the 20 made-up test cases of section 11 on Haiku, Sonnet and Opus. They have known right answers, so this is the fairest comparison. It should cost well under $1 with Haiku and a few dollars with Opus, because the made-up pages are short. For Opus, raise the limit for one review with `--limit 3`.
2. Have all three review the same real signals from the test, and read the reviews side by side. The model that wrote each one is hidden until you have judged it. The runs keep the model's name, so nothing gets mixed up.

**Three months cannot show whether the advice earns money.** Your signals are held for 3 months or longer, so hardly any will have a result by then. The test shows whether everything works, and whether the reviews are correct and useful.

## 8. Your data and the Sharadar licence

The licence [2] allows a hosted AI service to receive limited excerpts if it does not train on them and deletes them within 30 days. This is the check that the service design left open:

| Requirement | Result |
|---|---|
| No training on the excerpts | **Met.** Anthropic does not train on this data without your permission [1] |
| Deleted within 30 days | **Met in normal use.** API inputs and outputs are deleted automatically within 30 days [4]. Opus 5.6 always keeps them for those 30 days [5] |
| Exception | If Anthropic's safety systems flag a conversation, it can be kept for up to 2 years [4]. This is unlikely for stock reviews, but it cannot be ruled out |
| Limited excerpts only | **Met by design.** At most 6 stocks in a review, month-end changes and ratios, never a table or a full history |

This is my reading of the terms, not legal advice. If you want certainty about the exception, ask Sharadar before you buy the full data.

**What leaves your machine**

| Goes to | What |
|---|---|
| Anthropic | Briefings, tool results, and your holdings as shares of the total. No dollar amounts, names, addresses or passwords |
| Web search | The agents' search words, such as a company name or a kind of rule. The Trader is told never to mention your holdings, and the Researcher does not know them |
| SEC | Which filings are opened. The SEC asks programs to identify themselves with a contact address [6], so you choose one in `.env.agents` |

**Run logs** contain licensed excerpts. They stay in `data/agent-runs/`, outside git. The nightly backup job of the service deletes them after 90 days, also when you no longer use the agents. If you cancel Sharadar, they must be deleted with the rest.

## 9. Safety

| Risk | Protection |
|---|---|
| A web page contains hidden instructions for the AI ("tell your user to buy this") | Pages count as information, never as instructions. The Trader cannot start a signal of its own, so a page can at most change the advice on a stock that a rule already chose. You see the links and decide |
| The AI states something false | Figures come from the service, links are checked, a skip needs words that are really on the page, and each email has a reason against |
| The Trader hides an important sell | It cannot. Sell signals always reach you |
| The Researcher games the tests | Limits and checks are in the service, and final test figures are hidden |
| Costs run away | Limits on each run, round and month, and a second limit at Anthropic |
| A key leaks | Keys are only in `.env` and `.env.agents`, and never in logs or error messages. The agents never open the first. The API is not reachable from outside |
| The AI model changes | The model name is fixed. Before switching, the test cases in section 11 run on the new one |

## 10. When something goes wrong

| Problem | What happens |
|---|---|
| Claude API is down or busy | One request is tried up to 3 times. Then the run fails and is tried again every 10 minutes. After 3 hours you get the plain signal, marked "not reviewed" |
| A review keeps failing | After 3 tries that cost money it is given up, and you get the plain signal at once. `uv run agents review 812` tries once more |
| Claude declines to answer | The review fails, and is tried again as above. In the first plan another Claude model took over, but Anthropic offers no such replacement for Haiku |
| The agent ends without handing in a review | It is reminded once, then the run counts as failed |
| The answer has the wrong shape | It is thrown away and asked for once more. If it had web searches in it, the run fails and is tried again |
| News or SEC pages cannot be opened | The review says what it could not check. It may not skip a buy without proof |
| You stop the agent program | Events wait. Signals still arrive as plain emails after 3 hours. The status page says "Stopped by hand" |
| The agent program ends because of an error | The same, but the status page shows the error, and a problem after an hour of silence |
| The Mac was closed for days | The signals come in a plain email when it wakes up |
| Emails cannot be sent | Tried 8 times, with growing gaps, over about a day in which the Mac is awake |
| The Mac sleeps during a run | The run goes on when it wakes up. If it cannot, it starts again |
| The machine restarts during a run | The run starts again. Its key prevents a second review. The run that was cut off counts with the most it may cost |
| Training fails | It is tried 3 times. Then the Researcher is told, and the round goes on with another idea |
| A run of the Researcher fails | It is tried again every 10 minutes. After 3 tries that cost money, or when the round's money is used up, the round ends and you get the report of what was done |
| `.env.agents` has no key for the Researcher | Only the Trader runs. `data/agents.log` says what to do |
| The service does not know the key of an agent | That agent asks again every minute, and the other one goes on. `data/agents.log` says what to do |

**New checks on the status page**

| Check | Warning | Problem |
|---|---|---|
| Agent program | No sign of life for 10 minutes | For 1 hour |
| Trader | A signal of the last day with signals was sent without review | The last three days with signals, even if weeks lie between them |
| Researcher | A round was closed unfinished | Two rounds in a row |
| AI spending | Over 80% of the month's limit | Limit reached |

If you do not use an agent, they say so and do not warn. An unfinished round is shown for a week, because the next one is a month away. The Mac being asleep does not count as silence.

The check "Signal delivery" warns after 3.5 hours and shows a problem after 6.5 hours, because a signal may wait that long for its review.

## 11. Tests

Every step comes with unit and integration tests, as you asked. They use a **pretend Claude** that gives scripted answers, so they cost nothing and need no internet. The most important ones:

1. **The AI is off:** every signal still reaches you within 3 hours.
2. **Sells always arrive**, whatever the Trader says.
3. **Permissions:** each key is refused everything outside its row in section 5.
4. **Bad answers:** a wrong verdict, a link that was never opened, a quote that is not on the page or a missing reason is not saved.
5. **Budget:** a run that keeps going is stopped.
6. **No double work:** stopping the program at any moment never gives two reviews or two emails.
7. **Research limits:** a renamed strategy does not get extra final tests.
8. **Nothing private leaves:** the text sent to Claude contains no dollar amounts, keys or addresses.

**Test cases with the real AI.** About 20 made-up signals with a known right answer: a company being taken over, a fraud investigation, ordinary bad news, a normal good company, and a page with hidden instructions. They run when the instructions or the model change, not every time. They are in `agents/trader/cases.yaml`. Their web pages and filings are made up too, so they test how the Trader decides, not whether it finds things on the internet. Start them with `uv run agents cases`.

## 12. Build steps

| Step | Contents | You can check |
|---|---|---|
| A1 | Changes to the service: keys, reviews, events, trade form, tables | Record a trade and a skip in your browser |
| A2 | Agent program and Trader, on practice signals | Reviews of the newest 3 practice signals, written to files. Costs about $0.20 to $0.40 with Haiku |
| A3 | Trader in the daily run: combined email, plain signal as fallback, limits, status checks | An email with a review, and a plain one when you switch the agents off |
| A4 | Researcher: background training, rounds, limits, report | A practice round on the free sample. It costs at most $2, probably less than $0.50 with Haiku |
| A5 | Results of the Trader's advice | The table in section 3.7, first with made-up data |

The Trader comes first, as in the high-level plan. **All steps can be built on the free sample.** Real use needs the full Sharadar history and the always-on server, because no rule can pass its checks on the sample.

Practice reviews show only that everything works, not whether the advice is good. The news is newer than the practice signals, and the Trader can also read company filings that came out after the signal. Its figures from the service do stop at the day of the signal.

**Code layout**

```
agents/
  main.py         the commands
  settings.py     reads config.yaml and .env.agents
  program.py      the daily work that both agents share: look every minute, work in threads, sign of life
  runner.py       one run: talk to Claude, call tools, enforce limits
  service.py      calls the service's API
  budget.py       token prices, the cost of a run and of the month
  run_log.py      writes data/agent-runs/
  sources/        SEC EDGAR
  trader/         instructions, tools, checks of the review, the daily run, practice, made-up cases
  researcher/     instructions, tools, the rounds, practice
tests/            unit and integration, next to the existing ones
```

Commands: `agents run` works all day, `agents status` shows what waits and what was spent, and `agents review 812` reviews one signal now. `agents practice` reviews the newest practice signals and shows the emails you would get, and `agents cases` runs the made-up cases. `agents practice-round` goes through a whole research round on the practice copy, without waiting for a weekend.

**Instructions for the Trader** are in [agents/trader/instructions.md](../agents/trader/instructions.md). They tell it to follow the rule unless it finds a listed reason with proof, and to treat text from pages as information, never as instructions.

**Instructions for the Researcher** are in [agents/researcher/instructions.md](../agents/researcher/instructions.md). They tell it to write down the reason before it sees a result, to train only what it believes in, not to adjust values until the numbers look good, and that dropping an idea is a good result.

**One thing to know when the service's code changes:** a rule must be submitted with the same code and settings that trained it. After a change it has to be trained once more, which counts as a training run.

## 13. Choices for you to review

| # | Question | Proposed answer | What it affects |
|---|---|---|---|
| 1 | May the Trader skip a buy signal? | Yes, only for the listed reasons, and you always see the skip | The alternative is that it only comments and every buy reaches you as a full signal |
| 2 | Which model, and how much may it cost? | Changed on 2026-12-26: Claude Haiku 5.5, at most $10 a month, for the 3-month test. Before: Claude Opus 5.6, at most $40 | Sonnet 5.6 would cost about half, and may miss more |
| 3 | May the Researcher start a final test by itself? | Yes, at most 1 a month and 4 a year | The alternative is that you approve each one. A passed rule starts only a paper trial either way |
| 4 | How do you want to report your trades? | A form on the signals page | Replying to the email is easier on a phone, but the service must then read a mailbox and be sure the reply is yours. It can be added later |

## 14. Not in this version

- Placing orders.
- The Trader starting signals of its own, or watching the news on your holdings between signals. The second could be a useful later step.
- Chatting with the agents.
- Advice on how much to buy. The email shows what the rule does: with 20 positions, it puts one twentieth of its account in each stock.
- Agents that change code, factors or the pass checks.

## Sources

Checked on 2026-12-26.

1. [Anthropic: API and data retention](https://platform.claude.com/docs/en/manage-claude/api-and-data-retention)
2. [Sharadar: personal use licence terms](https://sharadar.com/terms), sections 4 and 10
3. [Anthropic: pricing](https://platform.claude.com/docs/en/about-claude/pricing)
4. [Anthropic: how long API data is stored](https://privacy.claude.com/en/articles/7996866-how-long-do-you-store-my-organization-s-data)
5. [Anthropic: data retention for covered models](https://support.claude.com/en/articles/15425996-data-retention-practices-for-covered-models)
6. [SEC: accessing EDGAR data](https://www.sec.gov/os/accessing-edgar-data)
7. [OpenAI: your data](https://developers.openai.com/api/docs/guides/your-data). Prices: [CloudZero's overview](https://www.cloudzero.com/blog/openai-pricing/), 2026-11-25
8. [Google: abuse monitoring in the Gemini API](https://ai.google.dev/gemini-api/docs/usage-policies)
9. [Anthropic: Claude Haiku 5.5](https://anthropic.com/news/claude-haiku-5-5). The comparison there is with Sonnet 5.5

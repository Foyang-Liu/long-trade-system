# Long-term trade system: high-level design

Status: draft for review, 2026-12-25

Detailed designs: [quant trading service](quant-service-design.md), [AI agents](agents-design.md)

## 1. Summary

A personal system that watches the US stock market once a day and tells you about buy or sell opportunities worth holding for 3 months or more. It has two parts:

1. A **quant trading service** that trains rules on past market data, runs them daily, and raises a signal when one matches.
2. Two **AI agents**. The Quant Researcher finds rules for the service to run. The Quant Trader reviews each signal, decides buy, sell or skip, and emails you.

You make the final decision and place every order yourself.

## 2. Goals and non-goals

**Goals**

- Cover US listed stocks first. Hong Kong may follow later.
- Find long-term opportunities, with every rule based on a horizon of 3 months or more.
- Explain each buy or sell message in plain words.
- Show you at any time whether the service is working.
- Learn from past market data and from how earlier decisions turned out.

**Non-goals**

- High-frequency, intraday or short-term trading.
- Placing orders automatically.
- Serving anyone other than the owner.

## 3. Architecture

![Architecture: market history feeds training and the daily scanner; the Researcher proposes rules; the Trader turns signals into messages to you](architecture.svg)

The coral path is the one you notice: a live rule matches, the Trader checks it, and you get a message.

## 4. Components

### 4.1 Quant trading service

This is plain code with no AI in it. Every number the system uses comes from here, so results can be repeated and checked.

| Component | What it does | Input | Output |
|---|---|---|---|
| Market history | Stores daily prices, company financials and delisted stocks | Market data source | Clean data, stamped with the date it became public |
| Train and backtest | Tunes a rule on older data, then scores it on data it has not seen | Rule, market history | Test report |
| Strategy library | Keeps every rule, its version, test report and status | Rules that passed | Live rules |
| Daily scanner | Checks live rules against the watchlist and your holdings | Live rules, latest close | Buy or sell signal |

Delisted stocks are kept because leaving out companies that failed makes past results look better than they were.

The service also has a **monitor**. It shows a status page, emails you when something breaks, and uses an outside watcher to warn you if the whole machine stops. See section 2.11 of the [service design](quant-service-design.md).

### 4.2 Quant Researcher agent

- Proposes a rule and writes it in a fixed format that the service can run.
- Reads the test report, then improves the rule or drops it.
- Reads the journal to learn which live rules worked.
- Cannot change the test checks or put a rule live itself.

### 4.3 Quant Trader agent

- Runs when a signal arrives.
- Checks the signal against news, company filings and your current holdings.
- Decides buy, sell or skip, and records the reason in the journal, including for skips.
- Sends you an email for a buy or sell.
- Cannot place orders.

### 4.4 Portfolio and journal

Records what you own, what you paid, every signal, each decision, and how it turned out. You report the trades you made, so the system knows your real holdings.

## 5. Main flows

### Research loop, about once a month

1. The Researcher proposes a rule.
2. The service trains and backtests it, then returns a report.
3. A rule that passes the fixed checks starts a **paper trial**, where its signals are sent to you clearly marked "trial". They are for watching, not yet for buying.
4. A rule that passes the paper trial becomes **live**. A live rule that stops working is **retired**.

### Watch loop, once a day after the market closes

The run starts late in the evening New York time, once the final data is in. Messages are ready before the next US market opening.

1. The service loads the latest data and the scanner checks the live rules.
2. If nothing matches, the run ends. No agent runs and no message is sent.
3. If a rule matches, the Trader reviews the signal and decides.
4. You get a message, decide, place the order yourself, and report the trade.

## 6. How the 3-month horizon is enforced

These limits live in code, so an agent cannot skip them.

- **Inputs:** rules use slow signals, such as 6 to 12 month price trend, valuation, earnings growth and quality. Rules based on intraday or few-day moves are rejected.
- **Scoring:** each rule is scored on 3, 6 and 12 month results after costs, and compared with holding a US index fund.
- **Selling:** normal sell signals wait until a position is 3 months old.
- **Exception:** the scanner alerts you earlier if a stock falls 50% below your average buy price, or its reported financials collapse.

## 7. Data formats

The exact formats are in the [quant trading service design](quant-service-design.md), which replaces these early examples where they differ.

Illustrative examples. The numbers are placeholders, not recommendations.

**Rule**

```yaml
id: trend-12m
version: 1
market: US
status: paper            # paper, live or retired
idea: Stocks with strong 12-month trends tend to keep rising
min_holding_months: 3    # the service rejects anything lower
buy_when:
  - return_12m_rank >= 0.90
  - price > average_200d
sell_when:
  - return_12m_rank < 0.50
```

**Signal**

```json
{
  "date": "2027-01-15",
  "market": "US",
  "symbol": "EXAMPLE",
  "action": "buy",
  "rule": "trend-12m",
  "rule_version": 1,
  "facts": { "return_12m_rank": 0.93, "price_above_average_200d": true }
}
```

**Email to you** contains the action, the stock, the rule that matched, the reasons for and against, what would prove the idea wrong, and the earliest normal sell date.

## 8. Market and data provider

Decided 2026-12-25: **US market first.** Hong Kong is postponed. **The data provider is Sharadar.**

### What the provider must supply

1. Daily prices adjusted for splits and dividends.
2. Company financials with the date each report became public, and the values as first reported.
3. Delisted stocks, for both prices and financials.
4. At least 20 years of history, because the system looks at periods of 3 months or more.

### Comparison

Prices are per month for personal use and were checked on 2026-12-25. "Not stated" means the pages checked did not say.

| Provider | Price for full history | History | Delisted stocks | Financials with filing dates |
|---|---|---|---|---|
| **Sharadar** bundle [1] | **$69**, or $499 a year | Since December 1997 | Yes, prices and financials | Yes, as first reported and dated by SEC filing [2] |
| Tiingo [3] | $79.99 for financials ($30 plan plus $49.99 for 20+ years) | 20+ years | Not stated | Yes |
| Financial Modeling Prep Premium [4] | $69 | 30+ years | Not stated | Not stated |
| EODHD All-in-One [5] | $99.99 | 30+ years | Prices for all. Financials, dividends and splits only for companies delisted after 2018 [6] | Filing dates yes. As first reported: not stated [10] |
| Massive (formerly Polygon) Advanced [7] | $199 | 20+ years | Yes for prices | Not stated |
| SEC EDGAR [8] | Free | Not checked | Not checked | Official source, but it has no stock prices |

### Chosen: Sharadar

It is the only one confirmed to meet all four needs, and no complete alternative costs less.

- **Start free.** Its sample covers 30 large companies for 5 years with no sign-up, which is enough to build and test the data module.
- **Then pay for one month** of the full-history bundle and check it against stocks you know, including some delisted ones.
- **Move to the yearly plan** if it passes. It costs less than 12 monthly payments ($499 against $828).

### Sharadar and EODHD side by side

| | Sharadar | EODHD |
|---|---|---|
| Full-history price | **$69 a month or $499 a year** | $99.99 a month or $999.90 a year |
| Companies delisted before 2018 | **Prices and financials** | Prices only [6] |
| Financials as first reported | **Yes** | Not stated |
| Markets | US only | **60+ exchanges**, useful if you add another market later |
| Hosted AI tools | Limited excerpts only | **Allowed for your own private use** [11] |
| Data after you cancel | Must be deleted within 30 days, unless you paid for a full year | **May be kept for private use** [12] |

Sharadar was chosen because the backtest depends on failed companies. With EODHD, a rule based on company financials could not be tested fairly before 2018, and dividends and splits would be missing for companies delisted before then. EODHD is better on licence terms and on covering other markets.

### Sharadar limits to know about [9]

- The licence is for personal, non-professional use of your own.
- The AI agents may see only limited excerpts of the data if they run on a hosted AI service. The quant service enforces this.
- If you cancel, downloaded data must be deleted within 30 days, unless you paid for a full year. You may always keep your own results.

## 9. Risks

| Risk | How the design handles it |
|---|---|
| Too little history: 29 years holds only about 116 separate 3-month periods, so testing many rules produces lucky winners | Keep rules simple, record how many were tried, and always score on unseen data |
| The AI model already knows which past stocks did well, so its ideas can look better in a backtest than they are | Require a paper trial on new data before a rule goes live |
| The AI states a wrong fact | Numbers come from the service, and news or filing claims link to their source |
| The service stops without anyone noticing | The monitor and outside watcher email you |
| The system depends on one data provider | All provider code sits in one small module, and EODHD is the fallback |
| Bad or missing market data | Check the data before each scan, and tell you when a scan could not run |
| A rule stops working | Track live results against the backtest and retire the rule |

No design can guarantee a profit. A rule that passes every check can still lose money.

## 10. Build plan

| Phase | What gets built | Done when |
|---|---|---|
| 1. Data and backtest | Market history and one well-known trend rule | The rule has a repeatable report against an index fund |
| 2. Scanner and messages | Daily run, plain email alerts and full monitoring, with no AI | Alerts arrive reliably after each close, and you are told when a run fails |
| 3. Trader agent | Signal review, reasons, portfolio and journal | Each message explains its decision and is recorded |
| 4. Researcher agent | Rule proposals and the monthly loop | A proposed rule goes from idea to paper trial without manual work |

## 11. Decisions

Decided on 2026-12-25:

| Decision | Choice |
|---|---|
| Market | US first. Hong Kong is postponed |
| Data provider | Sharadar |
| Trial signals | Sent to you, marked "trial" |
| Portfolio total | US dollars |
| Messages | Email |
| Where it runs | A machine that is on 24 hours: a cloud server or a Mac mini |
| Loss limit for early alerts | 50% below your average buy price |

Still open:

| Decision | Why it matters |
|---|---|
| Cloud server or Mac mini | The design works on both. Needed before phase 2, when the daily run starts |
| Pass marks for the backtest, and the paper trial length | Decide how strict the path to live is. Proposed values are in the [service design](quant-service-design.md), section 2.7 |

## Sources

1. [Sharadar: plans and prices](https://sharadar.com/subscribe) and [bundle contents](https://sharadar.com/bundle)
2. [Sharadar: fundamentals documentation](https://sharadar.com/docs/fundamentals)
3. [Tiingo: fundamentals](https://www.tiingo.com/products/fundamental-data-api)
4. [Financial Modeling Prep: pricing](https://site.financialmodelingprep.com/api/pricing-md)
5. [EODHD: pricing](https://eodhd.com/pricing)
6. [EODHD: delisted companies data](https://eodhd.com/financial-apis/delisted-stock-companies-data-2)
7. [Massive: stocks plans](https://massive.com/stocks-data)
8. [SEC: EDGAR data APIs](https://www.sec.gov/edgar/sec-api-documentation)
9. [Sharadar: personal use licence terms](https://sharadar.com/terms)
10. [EODHD: fundamentals documentation](https://eodhd.com/financial-apis/stock-etfs-fundamental-data-feeds)
11. [EODHD: use with AI tools](https://eodhd.com/help/ai-tools)
12. [EODHD: keeping data](https://eodhd.com/help/storage)

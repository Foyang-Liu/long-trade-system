# Coding standards

How code in this project is written. What the service does is in the [design](docs/quant-service-design.md). If the two disagree, the design wins: fix this file, or change the design first.

**Must** rules protect the results or your data, so a change that breaks one is not finished. Everything else is the default: follow it unless there is a good reason, and say the reason in a comment.

## Before a change is finished

```sh
uv run ruff check .    # must pass
uv run pytest          # must pass
```

Ruff's rules are in `pyproject.toml`. To silence one, use `# noqa: CODE` on that line with the reason.

## Correct results

1. **Must: no future data.** Prices, reports and the universe that feed a rule, a backtest or a signal are read only through `DataView`, with an explicit `as_of`.
2. **Must: one decision code path.** The backtest and the daily scan both decide through `rules/engine.py`. Never copy or special-case that logic.
3. **Must: decide after the close, trade at the next open.** Facts learned later, such as why a stock was delisted, may settle a holding but never influence a decision.
4. **Must: missing is not zero.** Unknown numbers stay `None` or `NaN`. When a calculation can meet one, decide what should happen and test it.
5. **Must: results can be reproduced.** A saved report contains every setting that affects it. Random numbers use a fixed seed.

## Structure

- Each folder in `quant_service/` has one responsibility, listed in section 7 of the design. Each table has one owning module, and only the owner writes to it.
- Only `ingestion/sharadar.py` contacts Sharadar, and its column names stay inside `ingestion/`.
- Limits you may want to tune go in `config.yaml`. Fixed ones are named constants at the top of the module, with their unit.
- Build what the current step in section 10 of the design needs. No options or layers for later steps.
- Declare every package you import in `pyproject.toml`, even if another package already installs it.

## Python

- Start each module with a docstring that says what it is for. Add one to a function when its name and types do not say enough.
- Comments explain why, not what. Use plain words.
- Give parameters and return values types in `quant_service/`. Tests may leave them out.
- Use a frozen dataclass for values passed between modules, and Pydantic for input from outside, such as rule files.
- A fixed set of values that several modules use, such as sell reasons, is defined once as a `StrEnum` or `Literal`.
- Name things for what they hold, with the unit if it is unclear: `slippage`, `min_price_usd`, `lookback_days`. Names used only inside a module or class start with `_`.
- Keep lines to about 120 characters. Ruff does not check this, because the embedded HTML needs longer ones.

## Dates and numbers

- Never use the machine's own time zone for data. Times are UTC. Trading dates are New York dates.
- Pass `now` or `as_of` in as a parameter. Only the command line, the API and the start of a job read the clock.
- Store dates as ISO text and percentages as fractions: 0.10 means 10%.

## Database

- **Must:** pass values with `?`, never by building them into the SQL text. Table and column names may be inserted only from constants in the code.
- **Must:** never edit a migration that has run on real data. Add the next `NNN_name.sql`.
- Save related changes in one transaction (`with conn:`), so a crash leaves nothing half-saved.
- Running the same job twice must not create duplicates.
- Use `CHECK`, `UNIQUE` and `REFERENCES` where the database can enforce a rule.

## Errors and secrets

- **Must:** never put a key, token or password in code, a log or an error message. Check library errors too, because they can contain the full URL.
- **Must:** never commit `.env`, `data/` or anything downloaded from Sharadar.
- Raise a named exception for a problem the caller can act on. Never identify an error by matching its text.
- Do not swallow errors. Catch the narrowest type. A broad `except` must record the problem and raise it again.
- Messages say what is wrong and what to do: "No market data yet. Run: quant update".

## API and web pages

- Data paths start with `/v1`. Errors have the shape in section 5.4 of the design.
- **Must:** escape every value that did not come from our own code before putting it in HTML.

## Tests

- Every change in behaviour comes with a test. A bug fix starts with a test that fails without it.
- `tests/unit` tests one part without the database file or network. `tests/integration` tests parts together.
- **Must:** default tests use made-up companies and no internet. Tests that need the real provider are marked `live`.
- Check calculations against numbers worked out by hand, not against the code's own output.
- Name a test after the behaviour: `test_loss_limit_sells_at_the_next_open`.
- Expect the specific exception, not `Exception`.

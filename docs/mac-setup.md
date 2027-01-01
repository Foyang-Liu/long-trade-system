# Running the service on your Mac: the first 3 months

Decided on 2026-12-26: to spend less at the start, the service runs on your MacBook Air for about 3 months, with Sharadar's yearly plan. After that it moves to AWS, see the [AWS plan](aws-setup-plan.md).

## 1. How it works on a laptop

You do not have to leave the Mac on at night.

- The day's data is ready at 04:45 Irish time. If the Mac is asleep then, the service starts about a minute after you open it.
- The US market opens at 14:30 Irish time. **On Tuesday to Saturday, open the Mac before that, and leave it open and online until the email about the signals is there, or the status page shows that the day's scan is finished and no signal is waiting.** With the AI Trader, the email usually comes 5 to 15 minutes after the scan. If you close the Mac too early, the reviews go on when you open it again. Then you get every signal in time. Friday's signals come on Saturday morning, and you can act on them on Monday.
- While a job runs, the Mac does not fall asleep by itself. If you close the lid during a job, the job goes on, or starts again, when you open it.
- After several days off, the service catches up on every missed day. Only the newest day sends signals, so a buy signal from a day in between is not sent.
- The weekly summary is due on Sunday at 13:00 Irish time. If the Mac is asleep then, it comes when you next open it. After several weeks, only the newest one comes.
- With the paid data, the AI Researcher works on the first weekend of the month. Leave the Mac open for a few hours on that Saturday or Sunday. If you do not, it works on the next weekend, or stops on Sunday evening and tells you what it did.
- The Mac needs you to be logged in. A locked screen is fine.

For a few weeks each year, when only one of the two countries has changed its clocks, both times are an hour earlier.

## 2. Which plan to buy

[Sharadar](https://sharadar.com/subscribe) has several plans, and only one fits:

| Plan | Yearly | Does it fit? |
|---|---|---|
| **Bundle, Full History** | **$499** | **Yes.** It has both the prices and the company reports that the service needs |
| Bundle, 10 Years | $399 | No. Training needs 14 years: 8 to train, 1 in between, 2 to test and 3 for the final test |
| Prices or Fundamentals alone | $299 / $399 | No. The service needs both |

- **There are no refunds**, according to [their terms](https://sharadar.com/terms). The monthly price is $69, so the yearly plan is cheaper from the eighth month.
- After a yearly plan you may keep the data you downloaded, but you get no updates.

## 3. What the Mac needs

| | Full history | Your Mac |
|---|---|---|
| Disk | About 60 GB: 5 GB database, 45 GB for 30 nightly backups, and 10 GB while it loads the first time | 233 GB free on 26 December |
| Memory | 5.4 GB during the scan, a few minutes a day | 24 GB |

These sizes come from a test with made-up data.

To use less disk, lower `keep_backups_days` in `config.yaml`. 10 days take about 15 GB.

## 4. Set it up

In Terminal, in the project folder:

```sh
uv sync
uv run quant keys        # makes the keys. Run it again after an update: it only adds what is missing
deploy/mac.sh check      # memory, disk, and whether the service runs
deploy/mac.sh start      # runs it in the background from now on, and the AI agents too if they have a key
```

macOS may tell you that background items were added. Those are this service and the AI agents. To set up the agents, see [Try the AI Trader](../README.md#try-the-ai-trader) and [Researcher](../README.md#try-the-ai-researcher).

Open http://localhost:8321/status and log in with the value of `OWNER_KEY` in `.env`. If you use `quant run` or `quant serve` in a Terminal window, stop that first.

| You want to | Do this |
|---|---|
| Stop it | `deploy/mac.sh stop` |
| Use new code or settings | `deploy/mac.sh start` again |
| See what it did | Open `data/service.log`, and `data/agents.log` for the AI agents |
| Switch only the AI agents off | Set `review_signals: false` (the Trader) and `find_rules: false` (the Researcher) in `config.yaml`, then `deploy/mac.sh start` |

While you develop, the service uses the free sample. It does the nightly run and emails you the weekly summary, but it sends no signals. To test the emails now, run `uv run quant test-email`.

## 5. Switch to the paid data

1. Put your key in `.env`, after `SHARADAR_API_KEY=`. Never send it in a chat.
2. In `config.yaml`, change `mode: sample` to `mode: full`.
3. Plug the Mac in and keep the lid open. The first download takes 17 minutes or more:

   ```sh
   deploy/mac.sh stop
   caffeinate -i uv run quant update
   deploy/mac.sh start
   ```

4. Train the first rule. This takes 5 minutes or more:

   ```sh
   caffeinate -i uv run quant train strategies/us-trend-12m.yaml
   ```

   Read the report. If it passed, `caffeinate -i uv run quant submit us-trend-12m` runs the final test. **That cannot be undone**, and a strategy gets at most three.

**Only a rule that passes sends signals.** If none does, that is a real result: the service stays quiet until a better rule is found.

## 6. Warnings when the Mac itself stops

The status page and the emails cover everything except a Mac that is off. For that, create one check at [Healthchecks.io](https://healthchecks.io) and put its address in `.env` as `WATCHER_DAILY_URL`. Set it to expect a sign every day, and to warn after 2 more days.

Leave `WATCHER_ALIVE_URL` empty on a laptop. It would warn you every time the Mac sleeps.

## 7. After 3 months: move to AWS

- **A paper trial takes at least 6 months**, so it will not be finished after 3. It does not start again: the database moves along, with your trades and the trial's history.
- Follow the [AWS plan](aws-setup-plan.md). First run `deploy/mac.sh stop`, or you get every email twice.
- Copy the newest file from `data/backups` to the server and restore it there, as described in step 7 of that plan.

Until then, your trades exist only on this Mac. Copy the newest file from `data/backups` to another disk now and then. Do not use a shared cloud folder: Sharadar's licence is personal.

## 8. What was tested

- **Tested on your Mac on 26 December, with the free sample:** all automatic tests, start, stop and start again, the daily scan and the backup.
- **Not tested on a Mac yet:** the AI agents in the background (added on 28 December). They were tested on Linux with a pretend AI, and `deploy/mac.sh` with pretend macOS commands.
- **Tested only with a pretend clock:** what the service does after the Mac sleeps.
- **Not tested yet:** the paid download. It was built from Sharadar's documentation, and the free key cannot reach it.

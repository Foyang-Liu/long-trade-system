# Running the service on AWS: setup plan

Status: on hold. On 2026-12-26 you decided to run the service [on your Mac](mac-setup.md) for about 3 months first, with the full history, and then start directly with the 8 GB server. Nothing has been created or bought. Check the prices again before you start. Parent document: [quant trading service design](quant-service-design.md).

> The AI agents run as a second program (`agents run`) since step A3. On the server they need a unit file of their own, next to the one of the service.

## 1. The plan in one minute

- Use **Amazon Lightsail** in the Dublin region (`eu-west-1`). It is AWS's simple server product: one monthly price includes the disk and the public address.
- **After the 3 months on your Mac:** the 8 GB server, about **€55 a month** with backups and VAT.
- **Until then:** no server and no cost.
- The status page stays private. You open it through an SSH connection from your Mac.

## 2. Server size

I ran the real code on made-up data of the size the design expects: 21,000 stocks and 40.7 million daily prices.

| Job | Free sample | Full-size test |
|---|---|---|
| Database | 16 MB with reports and practice | 5.0 GB |
| First download and checks | 13 seconds, 118 MB of memory | 17 minutes, 154 MB of memory, 10 GB of disk while it runs |
| Daily scan, one strategy | Under 140 MB of memory for the whole service | 2 minutes, **5.4 GB of memory** |
| Training, 9 variations | 3 seconds, 99 MB of memory | 5 minutes, **4.6 GB of memory** |
| One nightly backup | Tiny | 1.5 GB, so 45 GB for 30 days |

What this means:

- **Sample:** 1 GB of memory and 40 GB of disk is plenty.
- **Full history:** 4 GB is too small. 8 GB is enough for the scan or for training, but not for both at once, so do not train during the nightly run (04:45 to about 05:30 Irish time).
- The test had 12,400 stocks that were allowed at some time, which is probably more than the real market. Memory grows with that number and with each extra strategy, so measure again on the real data.
- Times on AWS will be longer. The test machine had 4 processors at full speed. Lightsail's small servers run at full speed only in bursts, and [at 20% to 40% after that](https://docs.aws.amazon.com/lightsail/latest/userguide/baseline-cpu-performance.html).

## 3. Cost

Per month, for Dublin. Euro amounts include 23% Irish VAT, at the ECB rate of 24 December ($1.0695 per euro). AWS bills in dollars, so they will move a little.

| Option | Memory / disk | Price before VAT | Backup copies | **Total with VAT** |
|---|---|---|---|---|
| Lightsail, free sample only | 1 GB / 40 GB | $7 | about $0.30 | €8 |
| **Lightsail, full history** | 8 GB / 160 GB | $44 | about $4 | **€55** |
| Lightsail, more room | 16 GB / 160 GB | $74 | about $4 | €90 |
| EC2, full history | 8 GB / 100 GB | $66.18 | about $4 | €81, or €58 with a 1-year commitment |
| EC2, more room | 16 GB / 100 GB | $94.79 | about $4 | €114, or €79 with a 1-year commitment |

EC2 is AWS's standard server product. There, the disk ($0.088 per GB) and the public address ($3.65) are charged separately, and are included above. It costs more here and takes more setup, so I do not recommend it.

### Compared with the earlier Hetzner estimate

You were given about €24 a month for 16 GB at Hetzner. That price still holds, but **you can hardly buy that server at the moment**.

| Hetzner server | Memory / disk | Total with backups and VAT | Can you order it? |
|---|---|---|---|
| CX43 (the earlier estimate) | 16 GB / 160 GB | €24 | Sold out on 25 December. In October it was available 0.4% to 1.8% of the time |
| CAX31 | 16 GB / 160 GB | €32 | Sold out on 25 December. In October it was available about 35% to 52% of the time |
| CPX32, in Finland | 8 GB / 160 GB | €45 | Listed as available |
| CPX42, in Finland | 16 GB / 320 GB | €88 | Listed as available |

So with servers you can order today, AWS costs about the same for 16 GB and €10 more for 8 GB. If a CAX31 is in stock when you buy the full data, it would save about €23 a month against the 8 GB AWS server, and give you twice the memory. The service runs on any Linux server, so choosing AWS now does not lock you in.

Prices and stock at Hetzner come from tracking sites, because Hetzner's own page did not show me the details.

### Free credit for a new AWS account

- A [new customer gets $100 at sign-up, and up to $100 more](https://aws.amazon.com/free/faqs/) for trying certain services. You do not qualify if you ever had an AWS account. AWS says the credit [works for Lightsail](https://aws.amazon.com/free/compute/lightsail-vs-ec2/).
- On the **free plan** you cannot be charged. It ends after 6 months, or when the credit is used up. AWS then **suspends the account and the server stops**. You have 90 days to upgrade before everything is erased.
- The 8 GB server uses up $100 in roughly two months. So upgrade to the paid plan within the first month, or the server stops when the credit is gone. Remaining credit is used first.

## 4. Security

| Topic | Plan |
|---|---|
| Status page | It listens only on the server itself, as it does now. Port 8321 is never opened to the internet |
| Open ports | Only SSH (22), limited to your home address. Port 80 is open by default on Lightsail, so we close it. IPv6 has its own firewall, so we switch IPv6 off |
| If your home address changes | You allow the new one in the Lightsail console. The console's own terminal keeps working |
| Signing in | With a key file, not a password. The key stays on your Mac |
| AWS account | Two-step sign-in from the first day, and an email alert if the monthly cost goes above $65 |
| Secrets | You type them into `.env` on the server. Only the service's user can read that file. They are never in Git, in a chat or in a command |
| Gmail | Create a separate app password for the server. You can then cancel it without touching your Mac |
| Updates | Ubuntu installs security updates by itself and restarts at 10:00 UTC when needed. The service catches up after a restart |

The server's snapshots also contain `.env` and your trades. They are only visible in your AWS account.

## 5. Backups

| Copy | How often | Kept | Protects against |
|---|---|---|---|
| Database copy on the server (built already) | Every night | 30 days | A damaged database |
| Lightsail snapshot of the whole server | Every day, 08:00 UTC, after the nightly run | 7 days | A broken server |
| Newest database copy on your Mac | Weekly | You decide | Losing the AWS account |

Market data can be downloaded again, but your trades and decisions cannot. That is why the third copy matters. **Automatic snapshots are deleted together with the server**, so take a manual one before deleting anything.

If you ever cancel Sharadar, its licence can require deleting the data within 30 days. That includes snapshots and the copies on your Mac.

## 6. Setup steps

About an hour in total. Steps 1 to 3 are yours, because they involve your account and payment details. The rest can be typed by you, or by Claude through your Mac once you agree.

### Step 1: Create the AWS account (you)

1. Sign up at [aws.amazon.com/free](https://aws.amazon.com/free/) and choose the free plan.
2. Turn on two-step sign-in (MFA) for the root user, under *Security credentials*.
3. Under *Billing and Cost Management → Budgets*, create a monthly cost budget of $65 with an email alert. [Budget alerts are free](https://aws.amazon.com/aws-cost-management/aws-budgets/pricing).

### Step 2: Create the server (you)

In the [Lightsail console](https://lightsail.aws.amazon.com):

1. *Create instance* → region **Ireland (eu-west-1)** → **Linux/Unix** → **OS only** → **Ubuntu 24.04 LTS**.
2. Create a new SSH key called `quant`, and download it.
3. Turn on **automatic snapshots** and set the time to 08:00 UTC.
4. Choose the **$44 plan** (8 GB), name it `quant`, and create it.

### Step 3: Close the network (you)

On the server's *Networking* tab:

1. Create a **static IP** and attach it. It is free while attached.
2. Delete the **HTTP (80)** rule.
3. Edit the **SSH (22)** rule: *Restrict to IP address*, enter your home address, and tick *Allow Lightsail browser SSH*.
4. Turn **IPv6 off**.

### Step 4: Connect from your Mac

```sh
mv ~/Downloads/quant.pem ~/.ssh/quant.pem
chmod 600 ~/.ssh/quant.pem
```

Add this to `~/.ssh/config`, with the static IP from step 3:

```
Host quant
  HostName STATIC_IP
  User ubuntu
  IdentityFile ~/.ssh/quant.pem
```

`ssh quant` now opens a terminal on the server.

### Step 5: Prepare the server

On the server:

```sh
sudo apt update && sudo apt -y upgrade
sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
printf 'Unattended-Upgrade::Automatic-Reboot "true";\nUnattended-Upgrade::Automatic-Reboot-Time "10:00";\n' | sudo tee /etc/apt/apt.conf.d/52-reboot
curl -LsSf https://astral.sh/uv/install.sh | sh
sudo reboot
```

### Step 6: Copy the code

On your Mac, in the project folder. This leaves out your secrets and your data:

```sh
rsync -av --delete --exclude /.env --exclude /data --exclude /.git --exclude /.venv ./ quant:long-trade-system/
```

On the server:

```sh
cd ~/long-trade-system
uv sync --frozen --no-dev
```

To update the code later, run the same two steps, then `sudo systemctl restart quant`.

### Step 7: Enter the secrets

On the server:

```sh
cd ~/long-trade-system
(umask 077 && cp .env.example .env)
nano .env
.venv/bin/quant test-email
```

Also create the two checks at [Healthchecks.io](https://healthchecks.io) described in the README, and put their addresses in `.env`. The free plan covers 20 checks. Without them, nobody tells you when the whole server stops.

If you already recorded trades on your Mac, bring that database along first: copy the newest file from `data/backups` to the server and run `.venv/bin/quant restore FILE`.

### Step 8: Start the service

On the server, create `/etc/systemd/system/quant.service` with `sudo nano`:

```ini
[Unit]
Description=Quant trading service
Wants=network-online.target
After=network-online.target
StartLimitIntervalSec=0

[Service]
User=ubuntu
WorkingDirectory=/home/ubuntu/long-trade-system
ExecStart=/home/ubuntu/long-trade-system/.venv/bin/quant run
Restart=always
RestartSec=60
UMask=0077
NoNewPrivileges=true

[Install]
WantedBy=multi-user.target
```

It differs from `deploy/quant.service` in three ways: it starts without contacting the internet for packages, only the service's user can read its files, and it cannot gain more rights.

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now quant
systemctl status quant
```

Stop `quant run` on your Mac if it is running there. Otherwise you get every email twice.

### Step 9: Open the status page

On your Mac:

```sh
ssh -N -L 8321:localhost:8321 quant
```

Leave it running and open http://localhost:8321/status. `quant serve` on your Mac uses the same number, so stop that first.

From now on the server holds your real portfolio, so record trades there:

```sh
ssh quant 'cd long-trade-system && .venv/bin/quant buy AAPL 10 187.50 --signal 12'
```

### Step 10: Check that it really works

| Test | Expected |
|---|---|
| `curl -m 5 http://STATIC_IP:8321/status` and the same with port 80, from your Mac | No answer |
| `sudo reboot` | The status page is back by itself within a few minutes |
| `sudo systemctl stop quant` for 40 minutes | Healthchecks.io emails you |
| `.venv/bin/quant restore data/backups/NAME`, with the service stopped | The status page shows the same data after you start it again |
| The next morning | *Daily scan* and *Backup* are green, and a snapshot is listed in Lightsail |

Then add the weekly copy to your Mac:

```sh
rsync -av quant:long-trade-system/data/backups/ ~/Documents/quant-backups/
```

## 7. Switching on the full history

1. Before you create the server, check whether Hetzner's CAX31 is in stock (section 3).
2. Follow section 6. In step 7, also put your Sharadar key in `.env`.
3. Before step 8, set `mode: full` in `config.yaml` on your Mac and copy the code again (step 6).
4. The first download takes 17 minutes or more. It needs about 10 GB of free disk space for the database, plus the downloaded file.

## 8. What I checked, and what I did not

- **Checked:** AWS prices come from AWS's own price files for `eu-west-1`, published in December 2026. Memory, time and disk were measured. In a Linux test container, I installed the service as in step 6 and ran it with the start command of step 8: it did its nightly job and showed the status page. The service file passed Linux's own check.
- **Not checked:** nothing has run on AWS itself, the other commands have not been run, and the full-size test used made-up prices, not Sharadar's files. Snapshot costs are estimates.

## Sources

1. AWS price files: [Lightsail](https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AmazonLightsail/current/eu-west-1/index.json), [public addresses](https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AmazonVPC/current/eu-west-1/index.json), and EC2 for the same region
2. [Lightsail plans](https://docs.aws.amazon.com/lightsail/latest/userguide/amazon-lightsail-bundles.html), [firewall](https://docs.aws.amazon.com/en_us/lightsail/latest/userguide/understanding-firewall-and-port-mappings-in-amazon-lightsail.html) and [automatic snapshots](https://docs.aws.amazon.com/lightsail/latest/userguide/amazon-lightsail-configuring-automatic-snapshots.html)
3. [AWS Free Tier questions](https://aws.amazon.com/free/faqs/)
4. VAT in Ireland: [AWS](https://aws.amazon.com/tax-help/emea-vat-tables/) and [Hetzner](https://docs.hetzner.com/general/billing-and-account-management/billing-at-hetzner/value-added-tax)
5. Hetzner [prices](https://cloudtally.eu/hetzner-cloud-prices), [stock on 25 December](https://radar.iodev.org/cloud-status?category=cost_optimized) and [stock in October](https://hetscale.com/blog/hetzner-server-types-out-of-stock)
6. [ECB exchange rate](https://www.ecb.europa.eu/stats/policy_and_exchange_rates/euro_reference_exchange_rates/html/index.en.html)

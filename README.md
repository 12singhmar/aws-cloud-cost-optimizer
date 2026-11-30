# AWS Cloud Cost Optimizer

Finds things in an AWS account that cost money but are not being used, shows how much each one
costs per month, and lets you clean them up.

The AWS console shows one region at a time, so something started in the wrong region is easy to
miss. This app checks all regions in one scan.

## Features

- Scan every region of the account (read-only, using boto3)
- Find waste: unattached disks, unused Elastic IPs, stopped servers, old snapshots,
  idle NAT gateways, empty load balancers, idle servers, oversized servers, old gp2 disks
- Monthly cost of everything, from the official AWS price list, in rupees and dollars
- A recommendation for each problem, e.g. *"IP address 13.234.10.5 in ap-south-1 is not attached
  to anything. Release it."* with the saving per month next to it
- Fix buttons (stop, release, delete, change to gp3). Disks are backed up before deleting.
  Nothing happens without confirmation.
- Changes since the last scan: what is new, what is gone, and how the monthly cost moved
- Bill Guard: scans again every few minutes and warns (on the page and on Telegram) as soon as
  something new starts costing money. AWS budget alerts only come after the bill updates, which
  can take hours; we see the resource itself and already know its price.
- Cost checker: what a setup will cost per month and how long free credits last (no AWS account needed)

## Run

```
cd backend
pip install -r requirements.txt
python -m uvicorn app.main:app
```

```
cd frontend
npm install
npm run dev
```

Open http://localhost:5173

## Connect AWS

1. Install AWS CLI v2 and sign in: `aws login --profile ccx`
2. In the app click **Connect AWS** and choose the profile.

## Telegram alerts (optional)

1. In Telegram, message @BotFather, send `/newbot` and copy the token it gives you.
2. Send any message to your new bot, then open
   `https://api.telegram.org/bot<token>/getUpdates` and copy `chat.id`.
3. Set them before starting the backend (never put them in the code):

```
$env:TELEGRAM_BOT_TOKEN = "..."
$env:TELEGRAM_CHAT_ID = "..."
$env:GUARD_MINUTES = "10"     # how often Bill Guard scans
```

Without these, alerts are only shown on the page.

## Test mode

`python scripts/fake_aws.py` starts a fake AWS (moto) with some waste in it. Start the backend with
`AWS_ENDPOINT_URL=http://127.0.0.1:5000`, `AWS_ACCESS_KEY_ID=test`, `AWS_SECRET_ACCESS_KEY=test`.

## Tests

```
cd backend
python -m pytest
```

## Settings

`backend/settings.json` holds the numbers you may want to change without touching the code:

| Setting | Default | Meaning |
|---|---|---|
| `usd_to_inr`, `usd_to_inr_date` | 95.0, November 2026 | Rupee rate used on the page |
| `idle_cpu_percent` | 3 | A server is idle if 95% of hours are under this CPU |
| `oversized_cpu_percent` | 35 | A server is too big if 95% of its busiest hours are under this CPU |
| `days_of_cpu_data` | 7 | CPU data needed before the idle and oversized checks run |
| `guard_minutes` | 10 | How often Bill Guard scans (`GUARD_MINUTES` overrides it) |

Restart the backend after changing it.

## Notes

- Prices: `python scripts/fetch_prices.py --all` downloads them for 17 regions.
- Idle and oversized checks need 7 days of CPU data.
- NAT gateway data charges and load balancer usage charges are not included.
- gp2 disks over 1 TB are left alone: at that size gp2 is faster than plain gp3.

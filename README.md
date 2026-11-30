# AWS Cloud Cost Optimizer

Finds things in an AWS account that cost money but are not being used, shows how much each one
costs per month, and lets you clean them up.

The AWS console shows one region at a time, so something started in the wrong region is easy to
miss. This app checks all regions in one scan.

## Features

- Scan every region of the account (read-only, using boto3)
- Find waste: unattached disks, unused Elastic IPs, stopped servers, old snapshots,
  idle NAT gateways, empty load balancers, idle servers, oversized servers
- Monthly cost of everything, from the official AWS price list, in rupees and dollars
- A recommendation for each problem, e.g. *"IP address 13.234.10.5 in ap-south-1 is not attached
  to anything. Release it. Estimated saving: ₹347 a month ($3.65)."*
- Fix buttons (stop, release, delete). Disks are backed up first. Nothing happens without confirmation.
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

## Test mode

`python scripts/fake_aws.py` starts a fake AWS (moto) with some waste in it. Start the backend with
`AWS_ENDPOINT_URL=http://127.0.0.1:5000`, `AWS_ACCESS_KEY_ID=test`, `AWS_SECRET_ACCESS_KEY=test`.

## Tests

```
cd backend
python -m pytest
```

## Notes

- Prices: `python scripts/fetch_prices.py --all` downloads them for 17 regions.
- The rupee rate is `USD_TO_INR` in `backend/app/prices.py`.
- Idle and oversized checks need 7 days of CPU data.
- NAT gateway data charges and load balancer usage charges are not included.

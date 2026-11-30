# API used by the frontend. Start it with: python -m uvicorn app.main:app

import os
import re
import threading
from pathlib import Path

import boto3
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from app import aws
from app.estimate import Setup, check
from app.fixes import run_fix
from app.guard import Guard, compare
from app.models import Scan
from app.prices import USD_TO_INR, USD_TO_INR_DATE, available_regions, load_prices
from app.rules import find_waste, report

SCAN_DIR = Path(__file__).resolve().parents[1] / "data" / "scans"
SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,60}$")

os.environ.setdefault("AWS_EC2_METADATA_DISABLED", "true")   # we run on a laptop, not on EC2
connection = {"profile": os.environ.get("AWS_PROFILE")}
busy = threading.Lock()                                       # one scan or fix at a time
guard = Guard()

app = FastAPI(title="AWS Cloud Cost Optimizer")
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
                   allow_methods=["GET", "POST"], allow_headers=["*"])


def session():
    return aws.make_session(connection["profile"])


def load_scan(scan_id):
    path = SCAN_DIR / f"{scan_id}.json"
    if not SAFE_ID.match(scan_id) or not path.exists():
        raise HTTPException(404, "Scan not found")
    return Scan.model_validate_json(path.read_text())


def save_scan(scan):
    SCAN_DIR.mkdir(parents=True, exist_ok=True)
    (SCAN_DIR / f"{scan.id}.json").write_text(scan.model_dump_json(indent=1))


def saved_scans():
    scans = []
    for path in SCAN_DIR.glob("*.json"):
        scans.append(Scan.model_validate_json(path.read_text()))
    scans.sort(key=lambda s: s.scanned_at, reverse=True)
    result = []
    for s in scans:
        result.append({"id": s.id, "account": s.account, "scanned_at": s.scanned_at,
                       "fake_aws": s.fake_aws, "resources": len(s.resources)})
    return result


# ---------------------------------------------------------------- no account needed

@app.get("/api/info")
def info():
    return {"regions": available_regions(), "scans": saved_scans(), "test_mode": aws.is_fake_aws(),
            "usd_to_inr": USD_TO_INR, "usd_to_inr_date": USD_TO_INR_DATE}


@app.get("/api/instance-types/{region}")
def instance_types(region):
    p = load_prices(region)
    if p is None:
        raise HTTPException(404, "No prices for this region")
    types = []
    for name, v in p.instances.items():
        types.append({"type": name, "vcpu": v["vcpu"], "memory_gib": v["memory_gib"], "hourly": v["usd_per_hour"]})
    types.sort(key=lambda x: x["hourly"])
    return types


@app.post("/api/estimate")
def estimate(setup: Setup):
    try:
        return check(setup)
    except ValueError as e:
        raise HTTPException(400, str(e))


# ---------------------------------------------------------------- AWS account

class ConnectRequest(BaseModel):
    profile: str | None = None


@app.get("/api/profiles")
def profiles():
    return {"profiles": boto3.Session().available_profiles, "current": connection["profile"]}


@app.post("/api/connect")
def connect(req: ConnectRequest):
    connection["profile"] = req.profile or None
    return status()


@app.get("/api/status")
def status():
    try:
        who = aws.whoami(session())
    except (BotoCoreError, ClientError) as e:
        return {"connected": False, "error": str(e), "test_mode": aws.is_fake_aws()}
    return {"connected": True, "profile": connection["profile"], "test_mode": aws.is_fake_aws(), **who}


@app.post("/api/scan")
def scan_now():
    if not busy.acquire(timeout=120):     # waits if Bill Guard is scanning
        raise HTTPException(409, "Still busy after 2 minutes, try again")
    try:
        result = aws.scan_account(session())
        save_scan(result)
        return {"id": result.id}
    except (BotoCoreError, ClientError) as e:
        raise HTTPException(502, f"AWS error: {e}")
    finally:
        busy.release()


@app.get("/api/scans")
def scans():
    return saved_scans()


@app.get("/api/report/{scan_id}")
def get_report(scan_id: str):
    return report(load_scan(scan_id))


class FixRequest(BaseModel):
    scan_id: str
    resource_id: str
    action: str


@app.post("/api/fix")
def fix(req: FixRequest):
    # only fix what the scan actually flagged, with the action it suggested
    findings, _ = find_waste(load_scan(req.scan_id))
    match = None
    for f in findings:
        if f.resource_id == req.resource_id and f.fix_action == req.action:
            match = f
    if match is None:
        raise HTTPException(400, "This resource was not flagged with that action in this scan")
    if not busy.acquire(timeout=120):     # waits if Bill Guard is scanning
        raise HTTPException(409, "Still busy after 2 minutes, try again")
    try:
        return {"message": run_fix(session(), match.region, req.action, req.resource_id)}
    except (BotoCoreError, ClientError) as e:
        raise HTTPException(502, f"AWS error: {e}")
    finally:
        busy.release()


# ---------------------------------------------------------------- bill guard

@app.get("/api/guard")
def guard_status():
    return guard.status()


@app.post("/api/guard/start")
def guard_start():
    guard.start(session, save_scan, USD_TO_INR, busy)
    return guard.status()


@app.post("/api/guard/stop")
def guard_stop():
    guard.stop()
    return guard.status()


@app.get("/api/changes/{scan_id}")
def changes(scan_id: str):
    # compare a scan with the scan made just before it
    current = load_scan(scan_id)
    older = []
    for s in saved_scans():
        if s["scanned_at"] < current.scanned_at:
            older.append(s)
    if not older:
        return {"previous": None, "added": [], "removed": [], "monthly_change": 0}
    previous = load_scan(older[0]["id"])
    result = compare(report(previous), report(current))
    result["previous"] = previous.scanned_at
    return result

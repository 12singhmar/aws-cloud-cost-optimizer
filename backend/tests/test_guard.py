# Bill Guard: comparing two scans, the alert message, and one real check on a fake AWS.

import sys
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import aws, guard  # noqa: E402


def item(rid, cost, kind="volume", name=""):
    return {"id": rid, "kind": kind, "name": name, "region": "ap-south-1", "monthly_cost": cost}


def rep(*items):
    return {"inventory": list(items), "monthly_total": sum(i["monthly_cost"] for i in items)}


def test_compare_finds_new_and_removed_things():
    old = rep(item("v-1", 4.0), item("ip-1", 3.65, "elastic_ip"))
    new = rep(item("v-1", 4.0), item("nat-1", 41.61, "nat_gateway"))
    changes = guard.compare(old, new)
    assert [i["id"] for i in changes["added"]] == ["nat-1"]
    assert [i["id"] for i in changes["removed"]] == ["ip-1"]
    assert changes["monthly_change"] == pytest.approx(41.61 - 3.65)


def test_alert_text_shows_rupees_and_skips_free_things():
    changes = {"added": [item("nat-1", 40.0, "nat_gateway", "test-nat"), item("free-1", 0.0)]}
    text = guard.alert_text(changes, 95)
    assert text == "New NAT gateway test-nat in ap-south-1: Rs 3800 a month ($40.00)"


def test_no_telegram_without_settings(monkeypatch):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    assert guard.send_telegram("hello") is False


def test_guard_alerts_when_something_new_appears(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.setattr(aws, "enabled_regions", lambda session: ["ap-south-1"])   # one region keeps it fast
    saved = []

    with mock_aws():
        session = boto3.Session(region_name="ap-south-1")
        g = guard.Guard()
        g.check_once(session, saved.append, 95)          # first check only remembers the account
        assert g.alerts == []

        session.client("ec2").create_volume(AvailabilityZone="ap-south-1a", Size=100, VolumeType="gp3")
        g.check_once(session, saved.append, 95)

    assert len(g.alerts) == 1 and len(saved) == 1
    assert g.alerts[0]["text"].startswith("New Disk")
    assert "ap-south-1" in g.alerts[0]["text"] and g.alerts[0]["sent"] is False

# Waste rules: things in the account that cost money but are not being used.
#  1. unattached disk     2. unused elastic IP     3. stopped server      4. old snapshot
#  5. idle NAT gateway    6. empty load balancer   7. idle server         8. oversized server
#  9. old disk type (gp2 instead of gp3)

import math

from app.costs import disk_cost, monthly_cost
from app.models import Finding
from app.prices import HOURS_PER_MONTH, load_prices
from app.settings import SETTINGS

# limits come from backend/settings.json
MIN_HOURS = SETTINGS["days_of_cpu_data"] * 24      # the CPU rules need this much data
IDLE_CPU = SETTINGS["idle_cpu_percent"]            # idle: 95% of hours under this CPU
OVERSIZED_CPU = SETTINGS["oversized_cpu_percent"]  # oversized: 95% of hourly peaks under this
GP2_MAX_GB = 1000      # above 1 TB gp2 is faster than plain gp3, so we leave those alone
KIND_NAMES = {"instance": "Server", "volume": "Disk", "elastic_ip": "IP address", "snapshot": "Backup",
              "nat_gateway": "NAT gateway", "load_balancer": "Load balancer"}
SIZES = ["nano", "micro", "small", "medium", "large", "xlarge", "2xlarge", "4xlarge", "8xlarge"]


# 95th percentile: 95% of the values are below this number
def p95(values):
    ordered = sorted(values)
    return ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)]


def days_ago(scan, when):
    if when is None:
        return None
    return (scan.scanned_at - when).days


def one_size_smaller(itype, p):
    family, _, size = itype.partition(".")
    if size not in SIZES or SIZES.index(size) == 0:
        return None
    smaller = f"{family}.{SIZES[SIZES.index(size) - 1]}"
    return smaller if p.instance_hourly(smaller) else None


def find_waste(scan):
    findings, notes = [], []
    by_id = {r.id: r for r in scan.resources}
    # disks of stopped servers are already counted in the "stopped server" saving
    stopped_disks = set()
    for r in scan.resources:
        if r.kind == "instance" and r.state == "stopped":
            stopped_disks.update(r.info["volume_ids"])
    eips = elastic_ip_addresses(scan)

    def add(rule, r, title, why, evidence, fix_action=None, fix_label="", fix_warning="", cost=None, calc=None,
            advice=""):
        if cost is None:
            cost, calc = monthly_cost(r, load_prices(r.region), eips)
        cost = round(cost, 2)
        # one plain sentence: what we saw and what to do (the saving has its own column)
        recommendation = f"{KIND_NAMES[r.kind]} {r.name or r.id} in {r.region} {advice}"
        findings.append(Finding(rule=rule, kind=r.kind, region=r.region, resource_id=r.id, title=title,
                                why=why, recommendation=recommendation, monthly_cost=cost,
                                evidence=evidence, calculation=calc,
                                fix_action=fix_action, fix_label=fix_label, fix_warning=fix_warning))

    for r in scan.resources:
        i = r.info
        if r.kind == "volume" and r.state == "available":
            add("Unattached disk", r, f"Spare disk {r.name or r.id} ({i['size_gb']} GB)",
                "This disk is not connected to any server but is billed every month.",
                {"Size": f"{i['size_gb']} GB {i['type']}", "Created": f"{days_ago(scan, r.created)} days ago"},
                "delete_volume", "Back up and delete",
                "A snapshot is taken first, then the disk is deleted.",
                advice=f"is not attached to any server ({i['size_gb']} GB). Back it up and delete it.")

        elif (r.kind == "volume" and i["type"] == "gp2" and i["size_gb"] <= GP2_MAX_GB
              and r.id not in stopped_disks):
            # gp3 gives at least the same speed for less; bigger gp2 disks also get more throughput
            p = load_prices(r.region)
            throughput = 125 if i["size_gb"] <= 170 else 250
            old, _ = disk_cost(i["size_gb"], "gp2", None, None, p)
            new, _ = disk_cost(i["size_gb"], "gp3", 3000, throughput, p)
            if old - new > 0:
                add("Old disk type", r, f"Disk {r.name or r.id} uses gp2",
                    "gp3 is the newer disk type: cheaper per GB and at least as fast.",
                    {"Size": f"{i['size_gb']} GB gp2", "Change to": f"gp3, 3000 IOPS, {throughput} MB/s"},
                    "to_gp3", "Change to gp3", "The disk keeps working while AWS changes it. No restart needed.",
                    old - new, [f"gp2 ${old:.2f} - gp3 ${new:.2f} = ${old - new:.2f} a month"],
                    advice="uses the older gp2 type. Change it to gp3, same speed for less.")

        elif r.kind == "elastic_ip" and not i["attached_to"]:
            add("Unused Elastic IP", r, f"Unused IP address {i['public_ip']}",
                "AWS charges for every public IPv4 address, even when it is not used.",
                {"IP address": i["public_ip"], "Attached to": "nothing"},
                "release_ip", "Release IP", "The address goes back to AWS and cannot be recovered.",
                advice="is not attached to anything. Release it.")

        elif r.kind == "instance" and r.state == "stopped":
            disks = [by_id[v] for v in i["volume_ids"] if v in by_id]
            p = load_prices(r.region)
            cost, calc = 0.0, []
            for d in disks:
                c, lines = disk_cost(d.info["size_gb"], d.info["type"], d.info.get("iops"),
                                     d.info.get("throughput"), p)
                cost += c
                calc += [f"{d.id}: {line}" for line in lines]
            if cost > 0:
                add("Stopped server", r, f"Stopped server {r.name or r.id} still paying for its disks",
                    "A stopped server costs nothing itself, but its disks are still billed.",
                    {"Type": i["type"], "Stopped since": i.get("stopped_since") or "unknown",
                     "Disks": ", ".join(i["volume_ids"])},
                    "terminate", "Delete server",
                    "The server and its disks are deleted. This cannot be undone.", cost, calc,
                    advice="is stopped, but its disks are still billed. Delete it if it is no longer needed.")

        elif r.kind == "snapshot" and not i["volume_exists"] and not i["used_by_ami"]:
            ours = i.get("made_by_us")
            add("Old snapshot", r,
                f"Backup we made before deleting {i['volume_id']}" if ours else f"Backup {r.id} of a deleted disk",
                "This app took this backup before deleting the disk. Keep it until you are sure, then delete it."
                if ours else "The disk this backup came from no longer exists. Delete it if you don't need it.",
                {"Original disk": f"{i['volume_id']} (deleted)", "Size": f"{i['size_gb']} GB",
                 "Created": f"{days_ago(scan, r.created)} days ago"},
                "delete_snapshot", "Delete backup", "The backup is deleted. This cannot be undone.",
                advice=("is the backup we took before deleting a disk. Keep it until you are sure, then delete it."
                        if ours else "is a backup of a disk that no longer exists. Delete it if you don't need it."))

        elif r.kind == "nat_gateway" and i["bytes_sent_7d"] == 0:
            add("Idle NAT gateway", r, f"NAT gateway {r.name or r.id} sent no data in 7 days",
                "NAT gateways cost money every hour, even when nothing uses them.",
                {"Data sent (7 days)": "0 bytes", "Created": f"{days_ago(scan, r.created)} days ago"},
                "delete_nat", "Delete NAT gateway",
                "Servers in private subnets lose internet access. Its IP stays and can be released after.",
                advice="sent no data in the last 7 days. Delete it.")

        elif r.kind == "load_balancer" and i["targets"] == 0:
            add("Empty load balancer", r, f"Load balancer {r.name} has no servers behind it",
                "A load balancer costs money every hour even with nothing to send traffic to.",
                {"Type": i["lb_type"], "Servers behind it": "0"},
                "delete_lb", "Delete load balancer", "The load balancer is deleted.",
                advice="has no servers behind it. Delete it.")

        elif r.kind == "instance" and r.state == "running":
            m = scan.metrics.get(r.id)
            avg = [x for x in (m.cpu_avg if m else []) if x is not None]
            peaks = [x for x in (m.cpu_max if m else []) if x is not None]
            if len(avg) < MIN_HOURS:
                notes.append(f"{r.name or r.id} ({r.region}): {len(avg)} hours of CPU data so far. "
                             f"Idle and oversized checks need {MIN_HOURS} hours (7 days).")
                continue
            if p95(avg) < IDLE_CPU:
                add("Idle server", r, f"Idle server {r.name or r.id} ({i['type']})",
                    f"CPU stayed under {IDLE_CPU:g}% in 95% of the last {len(avg)} hours.",
                    {"CPU (95% of hours under)": f"{p95(avg):.1f}%", "Hours checked": str(len(avg))},
                    "stop", "Stop server", "The server stops. Its disks are kept and it can be started again.",
                    advice=f"used under {IDLE_CPU:g}% CPU for the last {len(avg) // 24} days. Consider stopping it.")
            elif peaks and p95(peaks) < OVERSIZED_CPU:
                p = load_prices(r.region)
                smaller = one_size_smaller(i["type"], p)
                if smaller:
                    now, after = p.instance_hourly(i["type"]), p.instance_hourly(smaller)
                    saving = (now - after) * HOURS_PER_MONTH
                    add("Oversized server", r, f"{r.name or r.id}: {i['type']} could be {smaller}",
                        f"Even at its busiest, CPU stayed under {OVERSIZED_CPU:g}%. Half the size would still cope.",
                        {"Busiest hours CPU": f"{p95(peaks):.1f}%", "Hours checked": str(len(peaks))},
                        cost=saving, calc=[f"{i['type']} ${now}/h - {smaller} ${after}/h = "
                                           f"${now - after:.4f}/h x {HOURS_PER_MONTH} h = ${saving:.2f}"],
                        fix_label="Change type in the AWS console (needs a restart)",
                        advice=f"never went above {p95(peaks):.0f}% CPU at its busiest in the last {len(peaks) // 24} "
                               f"days. Consider downsizing it from {i['type']} to {smaller}.")

    findings.sort(key=lambda f: f.monthly_cost, reverse=True)
    return findings, notes


# everything the account page shows for one scan
def report(scan):
    eips = elastic_ip_addresses(scan)
    inventory = []
    total = 0.0
    by_region = {}
    for r in scan.resources:
        cost, calc = monthly_cost(r, load_prices(r.region), eips)
        cost = round(cost, 2)
        total += cost
        by_region[r.region] = round(by_region.get(r.region, 0) + cost, 2)
        inventory.append({"kind": r.kind, "region": r.region, "id": r.id, "name": r.name,
                          "state": r.state, "monthly_cost": cost, "calculation": calc,
                          "detail": describe(r)})
    inventory.sort(key=lambda x: x["monthly_cost"], reverse=True)

    findings, notes = find_waste(scan)
    waste = 0.0
    for f in findings:
        waste += f.monthly_cost

    # most expensive region first
    regions_sorted = sorted(by_region.items(), key=lambda pair: pair[1], reverse=True)

    return {
        "scan": {"id": scan.id, "account": scan.account, "fake_aws": scan.fake_aws,
                 "scanned_at": scan.scanned_at, "regions": len(scan.regions), "errors": scan.errors},
        "monthly_total": round(total, 2),
        "monthly_waste": round(waste, 2),
        "by_region": dict(regions_sorted),
        "inventory": inventory,
        "findings": [f.model_dump() for f in findings],
        "notes": notes,
        "buckets_without_lifecycle": scan.buckets_without_lifecycle,
    }


def elastic_ip_addresses(scan):
    addresses = set()
    for r in scan.resources:
        if r.kind == "elastic_ip":
            addresses.add(r.info["public_ip"])
    return addresses


# one short line about a resource, for the "everything that costs money" table
def describe(r):
    i = r.info
    if r.kind == "instance":
        return f"{i['type']}, {r.state}"
    if r.kind == "volume":
        status = "attached" if i["attached_to"] else "not attached"
        return f"{i['size_gb']} GB {i['type']}, {status}"
    if r.kind == "elastic_ip":
        status = "in use" if i["attached_to"] else "not used"
        return f"{i['public_ip']}, {status}"
    if r.kind == "snapshot":
        return f"{i['size_gb']} GB backup"
    if r.kind == "nat_gateway":
        return f"{i['bytes_sent_7d'] / 1e9:.2f} GB sent in 7 days"
    if r.kind == "load_balancer":
        return f"{i['lb_type']}, {i['targets']} servers behind it"
    return ""

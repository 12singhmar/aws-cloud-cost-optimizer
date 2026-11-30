# Reads the AWS account with boto3, region by region.
# Only describe / get / list calls are used here, so nothing in AWS is changed.

import os
import re
from datetime import datetime, timedelta, timezone

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from app.models import Metrics, Resource, Scan

CPU_DAYS = 14
# a stopped server's StateTransitionReason looks like "User initiated (2026-11-20 10:15:00 GMT)"
STOP_TIME = re.compile(r"\((\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) GMT\)")


def make_session(profile=None, region=None):
    return boto3.Session(profile_name=profile, region_name=region or "us-east-1")


def is_fake_aws():
    # test mode: boto3 talks to a fake AWS (moto) on this computer
    return bool(os.environ.get("AWS_ENDPOINT_URL"))


def mask(account_id):
    return "********" + account_id[-4:]


def whoami(session):
    ident = session.client("sts").get_caller_identity()
    return {"account": mask(ident["Account"]), "user": ident["Arn"].split(":")[-1]}


def enabled_regions(session):
    ec2 = session.client("ec2")
    result = ec2.describe_regions(
        Filters=[{"Name": "opt-in-status", "Values": ["opt-in-not-required", "opted-in"]}])
    names = []
    for r in result["Regions"]:
        names.append(r["RegionName"])
    return sorted(names)


def get_tag(tags, key):
    for t in tags or []:
        if t["Key"] == key:
            return t["Value"]
    return ""


def hourly(cw, namespace, metric, dims, stat, start, hours):
    # one CloudWatch call, gives one value per hour (None if there was no data that hour)
    resp = cw.get_metric_statistics(Namespace=namespace, MetricName=metric, Dimensions=dims,
                                    Statistics=[stat], Period=3600,
                                    StartTime=start, EndTime=start + timedelta(hours=hours))
    values = [None] * hours
    for point in resp["Datapoints"]:
        k = int((point["Timestamp"] - start).total_seconds() // 3600)
        if 0 <= k < hours:
            values[k] = point[stat]
    return values


def scan_region(session, region, now):
    ec2 = session.client("ec2", region_name=region)
    cw = session.client("cloudwatch", region_name=region)
    elb = session.client("elbv2", region_name=region)
    found = []
    metrics = {}
    hours = CPU_DAYS * 24
    start = now - timedelta(hours=hours)

    # servers
    for page in ec2.get_paginator("describe_instances").paginate():
        for reservation in page["Reservations"]:
            for i in reservation["Instances"]:
                state = i["State"]["Name"]
                if state in ("terminated", "shutting-down"):
                    continue
                stopped_since = None
                match = STOP_TIME.search(i.get("StateTransitionReason", ""))
                if match and state == "stopped":
                    stopped_since = match.group(1)
                volume_ids = []
                for disk in i.get("BlockDeviceMappings", []):
                    if "Ebs" in disk:
                        volume_ids.append(disk["Ebs"]["VolumeId"])
                found.append(Resource(
                    kind="instance", region=region, id=i["InstanceId"], name=get_tag(i.get("Tags"), "Name"),
                    state=state, created=i["LaunchTime"],
                    info={"type": i["InstanceType"], "public_ip": i.get("PublicIpAddress"),
                          "stopped_since": stopped_since, "volume_ids": volume_ids}))
                if state == "running":
                    dims = [{"Name": "InstanceId", "Value": i["InstanceId"]}]
                    metrics[i["InstanceId"]] = Metrics(
                        cpu_avg=hourly(cw, "AWS/EC2", "CPUUtilization", dims, "Average", start, hours),
                        cpu_max=hourly(cw, "AWS/EC2", "CPUUtilization", dims, "Maximum", start, hours))

    # disks
    volume_ids = set()
    for page in ec2.get_paginator("describe_volumes").paginate():
        for v in page["Volumes"]:
            volume_ids.add(v["VolumeId"])
            attached_to = None
            if v.get("Attachments"):
                attached_to = v["Attachments"][0]["InstanceId"]
            found.append(Resource(
                kind="volume", region=region, id=v["VolumeId"], name=get_tag(v.get("Tags"), "Name"),
                state=v["State"], created=v["CreateTime"],
                info={"size_gb": v["Size"], "type": v["VolumeType"], "iops": v.get("Iops"),
                      "throughput": v.get("Throughput"), "attached_to": attached_to}))

    # elastic IPs
    for a in ec2.describe_addresses()["Addresses"]:
        # AWS can send an empty string here, which also means "not attached"
        attached_to = a.get("InstanceId") or a.get("NetworkInterfaceId") or None
        found.append(Resource(kind="elastic_ip", region=region, id=a["AllocationId"], name=a["PublicIp"],
                              info={"public_ip": a["PublicIp"], "attached_to": attached_to}))

    # snapshots that belong to our own machine images (AMIs) must not be deleted
    ami_snapshots = set()
    for image in ec2.describe_images(Owners=["self"])["Images"]:
        for disk in image.get("BlockDeviceMappings", []):
            if "SnapshotId" in disk.get("Ebs", {}):
                ami_snapshots.add(disk["Ebs"]["SnapshotId"])

    # snapshots
    for page in ec2.get_paginator("describe_snapshots").paginate(OwnerIds=["self"]):
        for s in page["Snapshots"]:
            if s.get("Description", "").startswith("Auto-created snapshot for AMI"):
                continue  # moto (fake AWS) adds these by itself
            found.append(Resource(
                kind="snapshot", region=region, id=s["SnapshotId"], name=get_tag(s.get("Tags"), "Name"),
                state=s["State"], created=s["StartTime"],
                info={"size_gb": s["VolumeSize"], "volume_id": s.get("VolumeId"),
                      "volume_exists": s.get("VolumeId") in volume_ids,
                      "used_by_ami": s["SnapshotId"] in ami_snapshots,
                      "made_by_us": get_tag(s.get("Tags"), "created-by") == "aws-cost-cleaner"}))

    # NAT gateways and how much data they sent in the last 7 days
    nats = ec2.describe_nat_gateways(Filters=[{"Name": "state", "Values": ["pending", "available"]}])
    for n in nats["NatGateways"]:
        dims = [{"Name": "NatGatewayId", "Value": n["NatGatewayId"]}]
        sent = hourly(cw, "AWS/NATGateway", "BytesOutToDestination", dims, "Sum",
                      now - timedelta(days=7), 7 * 24)
        total = 0
        for x in sent:
            if x:
                total += x
        found.append(Resource(kind="nat_gateway", region=region, id=n["NatGatewayId"],
                              name=get_tag(n.get("Tags"), "Name"), state=n["State"], created=n["CreateTime"],
                              info={"bytes_sent_7d": total}))

    # load balancers and how many servers are behind each one
    for lb in elb.describe_load_balancers()["LoadBalancers"]:
        try:
            groups = elb.describe_target_groups(LoadBalancerArn=lb["LoadBalancerArn"])["TargetGroups"]
        except ClientError as e:
            if e.response["Error"]["Code"] != "TargetGroupNotFound":
                raise
            groups = []
        targets = 0
        for tg in groups:
            health = elb.describe_target_health(TargetGroupArn=tg["TargetGroupArn"])
            targets += len(health["TargetHealthDescriptions"])
        found.append(Resource(kind="load_balancer", region=region, id=lb["LoadBalancerArn"],
                              name=lb["LoadBalancerName"], state=lb["State"]["Code"], created=lb["CreatedTime"],
                              info={"lb_type": lb["Type"], "targets": targets}))

    return found, metrics


def scan_account(session):
    # CloudWatch works in whole hours, so round "now" down to the hour
    now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    taken = datetime.now(timezone.utc)
    regions = enabled_regions(session)
    scan = Scan(id=f"scan-{taken:%Y%m%d-%H%M%S}", account=whoami(session)["account"], scanned_at=taken,
                fake_aws=is_fake_aws(), regions=regions)

    for region in regions:
        try:
            found, metrics = scan_region(session, region, now)
            scan.resources += found
            scan.metrics.update(metrics)
        except (BotoCoreError, ClientError) as e:
            # skip a region we can't read, but remember why
            scan.errors.append(f"{region}: {e}")

    # S3 is not per region: find buckets that have no lifecycle rule
    s3 = session.client("s3")
    try:
        for bucket in s3.list_buckets()["Buckets"]:
            try:
                s3.get_bucket_lifecycle_configuration(Bucket=bucket["Name"])
            except ClientError as e:
                if e.response["Error"]["Code"] == "NoSuchLifecycleConfiguration":
                    scan.buckets_without_lifecycle.append(bucket["Name"])
    except ClientError as e:
        scan.errors.append(f"S3: {e}")

    return scan

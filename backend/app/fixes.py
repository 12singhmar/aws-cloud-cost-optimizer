# Clean-up actions. This is the only file that changes anything in AWS.
# main.py calls these only after the user confirms, and only for something the scan flagged.


def run_fix(session, region, action, resource_id):
    ec2 = session.client("ec2", region_name=region)

    if action == "stop":
        ec2.stop_instances(InstanceIds=[resource_id])
        return f"Stopping server {resource_id}."

    if action == "terminate":
        ec2.terminate_instances(InstanceIds=[resource_id])
        return f"Deleting server {resource_id}."

    if action == "delete_volume":
        # back it up first, wait for the backup to finish, then delete the disk
        snap = ec2.create_snapshot(
            VolumeId=resource_id, Description=f"Backup before deleting {resource_id}",
            TagSpecifications=[{"ResourceType": "snapshot",
                                "Tags": [{"Key": "created-by", "Value": "aws-cost-cleaner"}]}])
        ec2.get_waiter("snapshot_completed").wait(SnapshotIds=[snap["SnapshotId"]])
        ec2.delete_volume(VolumeId=resource_id)
        return f"Backed up as {snap['SnapshotId']}, then deleted disk {resource_id}."

    if action == "to_gp3":
        size = ec2.describe_volumes(VolumeIds=[resource_id])["Volumes"][0]["Size"]
        throughput = 125 if size <= 170 else 250
        ec2.modify_volume(VolumeId=resource_id, VolumeType="gp3", Iops=3000, Throughput=throughput)
        return f"Changing disk {resource_id} to gp3. It keeps working while AWS does this."

    if action == "release_ip":
        ec2.release_address(AllocationId=resource_id)
        return f"Released IP {resource_id}."

    if action == "delete_snapshot":
        ec2.delete_snapshot(SnapshotId=resource_id)
        return f"Deleted backup {resource_id}."

    if action == "delete_nat":
        ec2.delete_nat_gateway(NatGatewayId=resource_id)
        return f"Deleting NAT gateway {resource_id}. Its IP address can be released after."

    if action == "delete_lb":
        session.client("elbv2", region_name=region).delete_load_balancer(LoadBalancerArn=resource_id)
        return "Deleted load balancer."

    raise ValueError(f"Unknown action {action}")

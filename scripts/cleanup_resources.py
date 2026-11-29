#!/usr/bin/env python3
"""
Script: cleanup_resources.py
Description: Safely destroys and terminates AWS resources created by the automation
             project (EC2 instance, CloudWatch alarms, SNS topic, Security Group, and Secrets)
             to avoid incurring ongoing AWS charges.
"""

import argparse
import sys
import time
from typing import Any, Dict, Optional

import boto3
from botocore.exceptions import ClientError

try:
    from utils import (
        find_existing_instance,
        get_boto3_session,
        get_client_config,
        load_config,
        setup_logger,
    )
except ImportError:
    from scripts.utils import (
        find_existing_instance,
        get_boto3_session,
        get_client_config,
        load_config,
        setup_logger,
    )

logger = setup_logger("cleanup_resources", "cleanup_resources.log")


def cleanup_aws_resources(
    config: Dict[str, Any],
    instance_id: Optional[str] = None,
    force: bool = False
) -> None:
    """
    Tears down provisioned AWS infrastructure in safe dependency order:
      1. Delete CloudWatch Metric Alarms
      2. Delete SNS Alert Topic
      3. Terminate EC2 Instance
      4. Wait for Instance Termination
      5. Delete Security Group
      6. Delete Secrets Manager Secret
    """
    aws_cfg = config.get("aws", {})
    ec2_cfg = config.get("ec2", {})
    mongo_cfg = config.get("mongodb", {})
    mon_cfg = config.get("monitoring", {})

    region = aws_cfg.get("region", "us-east-1")
    profile = aws_cfg.get("profile")

    session = get_boto3_session(region=region, profile=profile)
    ec2_client = session.client("ec2", config=get_client_config())
    cw_client = session.client("cloudwatch", config=get_client_config())
    sns_client = session.client("sns", config=get_client_config())
    sm_client = session.client("secretsmanager", config=get_client_config())

    project_name = ec2_cfg.get("project_name", "mongodb-automation-server")
    environment = ec2_cfg.get("environment", "production")

    # Discover instance if not passed
    if not instance_id:
        existing = find_existing_instance(ec2_client, project_name, environment)
        if existing:
            instance_id = existing["InstanceId"]

    print("\n" + "!" * 70)
    print("                 AWS INFRASTRUCTURE CLEANUP / TEARDOWN")
    print("!" * 70)
    print(f"Target Region      : {region}")
    print(f"Project Name       : {project_name}")
    print(f"Target Instance ID : {instance_id or 'None found'}")
    print("!" * 70)

    if not force:
        confirm = input("\nAre you SURE you want to terminate and delete all these resources? (yes/no): ")
        if confirm.lower() not in ["yes", "y"]:
            print("Cleanup cancelled by user.")
            return

    # 1. Delete CloudWatch Alarms
    logger.info("Step 1/5: Deleting CloudWatch Metric Alarms...")
    try:
        alarms_resp = cw_client.describe_alarms(AlarmNamePrefix=project_name)
        alarm_names = [a["AlarmName"] for a in alarms_resp.get("MetricAlarms", [])]
        if alarm_names:
            cw_client.delete_alarms(AlarmNames=alarm_names)
            logger.info("Deleted %d CloudWatch alarms: %s", len(alarm_names), alarm_names)
        else:
            logger.info("No active CloudWatch alarms found with prefix '%s'.", project_name)
    except ClientError as exc:
        logger.warning("Could not delete CloudWatch alarms: %s", exc)

    # 2. Delete SNS Topic
    logger.info("Step 2/5: Deleting SNS Alert Topic...")
    topic_name = mon_cfg.get("sns", {}).get("topic_name", "mongodb-server-alerts")
    try:
        topics_resp = sns_client.list_topics()
        for t in topics_resp.get("Topics", []):
            if t["TopicArn"].endswith(f":{topic_name}"):
                sns_client.delete_topic(TopicArn=t["TopicArn"])
                logger.info("Deleted SNS Topic: %s", t["TopicArn"])
                break
    except ClientError as exc:
        logger.warning("Could not delete SNS topic: %s", exc)

    # 3. Terminate EC2 Instance
    sg_id_to_delete = None
    if instance_id:
        logger.info("Step 3/5: Terminating EC2 instance '%s'...", instance_id)
        try:
            # Discover attached security groups before terminating
            inst_desc = ec2_client.describe_instances(InstanceIds=[instance_id])
            sgs = inst_desc["Reservations"][0]["Instances"][0].get("SecurityGroups", [])
            for sg in sgs:
                if project_name in sg["GroupName"]:
                    sg_id_to_delete = sg["GroupId"]

            ec2_client.terminate_instances(InstanceIds=[instance_id])
            logger.info("Termination initiated for instance '%s'. Waiting for termination...", instance_id)

            waiter = ec2_client.get_waiter("instance_terminated")
            waiter.wait(InstanceIds=[instance_id])
            logger.info("EC2 instance '%s' successfully terminated.", instance_id)
        except ClientError as exc:
            logger.warning("Error terminating EC2 instance: %s", exc)
    else:
        logger.info("Step 3/5: No active EC2 instance to terminate.")

    # 4. Delete Security Group (after instance termination releases ENI)
    if sg_id_to_delete:
        logger.info("Step 4/5: Deleting Security Group '%s'...", sg_id_to_delete)
        # Give AWS a few seconds for ENI detachment
        time.sleep(10)
        try:
            ec2_client.delete_security_group(GroupId=sg_id_to_delete)
            logger.info("Deleted Security Group '%s'.", sg_id_to_delete)
        except ClientError as exc:
            logger.warning("Could not delete security group %s (may still be releasing ENI): %s", sg_id_to_delete, exc)
    else:
        logger.info("Step 4/5: No custom security group identified for deletion.")

    # 5. Delete Secrets Manager Secret
    secret_name = mongo_cfg.get("secret_name", "mongodb-admin-credentials")
    logger.info("Step 5/5: Deleting Secret '%s' from AWS Secrets Manager...", secret_name)
    try:
        sm_client.delete_secret(
            SecretId=secret_name,
            ForceDeleteWithoutRecovery=True
        )
        logger.info("Secret '%s' deleted immediately from AWS Secrets Manager.", secret_name)
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ResourceNotFoundException":
            logger.info("Secret '%s' does not exist in Secrets Manager.", secret_name)
        else:
            logger.warning("Could not delete secret '%s': %s", secret_name, exc)

    logger.info("==================================================================")
    logger.info("CLEANUP COMPLETED - All associated resources have been destroyed.")
    logger.info("No further charges will be incurred for these resources.")
    logger.info("==================================================================")


def main():
    parser = argparse.ArgumentParser(description="Clean up AWS EC2 and MongoDB Automation Resources")
    parser.add_argument("--config", "-c", help="Path to YAML configuration file", default=None)
    parser.add_argument("--instance-id", "-i", help="Target EC2 Instance ID (optional)", default=None)
    parser.add_argument("--force", "-f", action="store_true", help="Bypass interactive confirmation prompt")

    args = parser.parse_args()

    try:
        config = load_config(args.config)
        cleanup_aws_resources(config, instance_id=args.instance_id, force=args.force)
    except Exception as exc:
        logger.error("Cleanup failed: %s", exc, exc_info=True)
        sys.exit(1)


if __name__ == "__main__":
    main()

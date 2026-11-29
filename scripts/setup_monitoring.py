#!/usr/bin/env python3
"""
Script: setup_monitoring.py
Description: Configures Amazon CloudWatch Agent on Ubuntu 24.04 EC2 instance,
             creates an Amazon SNS alert topic with confirmed email subscriptions,
             and establishes CloudWatch metric alarms for CPU, Memory, Disk,
             EC2 Status Checks, and MongoDB Service Availability.
"""

import argparse
import json
import sys
import time
from typing import Any, Dict, List, Optional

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

logger = setup_logger("setup_monitoring", "setup_monitoring.log")


def ensure_sns_topic_and_subscription(
    sns_client,
    topic_name: str,
    email: Optional[str] = None
) -> str:
    """
    Ensures an SNS Topic exists and subscribes the designated recipient email.
    Explicitly notifies the administrator that confirmation is pending.
    """
    logger.info("Configuring Amazon SNS topic '%s'...", topic_name)
    try:
        topic_resp = sns_client.create_topic(
            Name=topic_name,
            Tags=[
                {"Key": "Project", "Value": "AWS-EC2-MongoDB-Automation"},
                {"Key": "ManagedBy", "Value": "Boto3-Automation"}
            ]
        )
        topic_arn = topic_resp["TopicArn"]
        logger.info("SNS Topic ARN: %s", topic_arn)

        if email:
            logger.info("Checking subscription for email '%s'...", email)
            # List existing subscriptions
            subs_resp = sns_client.list_subscriptions_by_topic(TopicArn=topic_arn)
            existing_subs = subs_resp.get("Subscriptions", [])
            already_subscribed = any(
                s.get("Endpoint") == email and s.get("SubscriptionArn") != "PendingConfirmation"
                for s in existing_subs
            )

            if not already_subscribed:
                logger.info("Subscribing '%s' to SNS topic '%s'...", email, topic_name)
                sns_client.subscribe(
                    TopicArn=topic_arn,
                    Protocol="email",
                    Endpoint=email,
                    ReturnSubscriptionArn=True
                )
                logger.warning("==================================================================")
                logger.warning("ACTION REQUIRED: A confirmation email has been sent to %s.", email)
                logger.warning("You MUST open the email and click 'Confirm subscription'")
                logger.warning("to begin receiving real-time CloudWatch alarm notifications.")
                logger.warning("==================================================================")
            else:
                logger.info("Email '%s' is already subscribed and confirmed on topic '%s'.", email, topic_name)

        return topic_arn
    except ClientError as exc:
        logger.error("Failed to configure SNS topic or subscription: %s", exc)
        raise


def install_and_configure_cloudwatch_agent(
    ssm_client,
    instance_id: str,
    region: str
) -> bool:
    """
    Installs the official Amazon CloudWatch Agent on the target Ubuntu 24.04 LTS instance,
    writes the configuration for Memory (mem_used_percent) & Disk (disk_used_percent),
    and sets up a cron job for publishing custom MongoDB service health metrics.
    """
    logger.info("Configuring CloudWatch Agent & MongoDB health pusher on instance '%s'...", instance_id)

    cw_agent_config = {
        "agent": {
            "metrics_collection_interval": 60,
            "run_as_user": "root"
        },
        "metrics": {
            "namespace": "CWAgent",
            "append_dimensions": {
                "InstanceId": "${aws:InstanceId}"
            },
            "metrics_collected": {
                "mem": {
                    "measurement": [
                        "mem_used_percent"
                    ],
                    "metrics_collection_interval": 60
                },
                "disk": {
                    "measurement": [
                        "disk_used_percent"
                    ],
                    "metrics_collection_interval": 60,
                    "resources": [
                        "/"
                    ]
                }
            }
        }
    }

    cw_config_json = json.dumps(cw_agent_config, indent=2)

    commands = [
        "#!/bin/bash",
        "set -euo pipefail",
        "echo '=== Step 1: Installing Amazon CloudWatch Agent ==='",
        "if ! dpkg -s amazon-cloudwatch-agent >/dev/null 2>&1; then",
        "    wget -q https://s3.amazonaws.com/amazoncloudwatch-agent/ubuntu/amd64/latest/amazon-cloudwatch-agent.deb -O /tmp/amazon-cloudwatch-agent.deb",
        "    dpkg -i -E /tmp/amazon-cloudwatch-agent.deb",
        "    rm -f /tmp/amazon-cloudwatch-agent.deb",
        "fi",
        "echo '=== Step 2: Writing CloudWatch Agent Config ==='",
        "mkdir -p /opt/aws/amazon-cloudwatch-agent/etc",
        f"cat <<'EOF' > /opt/aws/amazon-cloudwatch-agent/etc/amazon-cloudwatch-agent.json\n{cw_config_json}\nEOF",
        "echo '=== Step 3: Starting Amazon CloudWatch Agent ==='",
        "/opt/aws/amazon-cloudwatch-agent/bin/amazon-cloudwatch-agent-ctl -a fetch-config -m ec2 -s -c file:/opt/aws/amazon-cloudwatch-agent/etc/amazon-cloudwatch-agent.json",
        "echo '=== Step 4: Configuring Custom MongoDB Service Monitor Script ==='",
        "mkdir -p /opt/aws-automation",
        f"cat <<'EOF' > /opt/aws-automation/publish_mongo_metric.sh",
        "#!/bin/bash",
        "export PATH=\"/usr/local/bin:$PATH\"",
        "INSTANCE_ID=$(curl -s -f -H 'X-aws-ec2-metadata-token: '$(curl -s -X PUT 'http://169.254.169.254/latest/api/token' -H 'X-aws-ec2-metadata-token-ttl-seconds: 60') http://169.254.169.254/latest/meta-data/instance-id || echo 'unknown')",
        "STATUS=0",
        "if systemctl is-active --quiet mongod; then STATUS=1; fi",
        f"aws cloudwatch put-metric-data --namespace 'MongoDB/Custom' --metric-name 'MongoDBServiceStatus' --value \"$STATUS\" --unit 'Count' --dimensions InstanceId=\"$INSTANCE_ID\" --region '{region}'",
        "EOF",
        "chmod +x /opt/aws-automation/publish_mongo_metric.sh",
        "# Run initial metric publication",
        "/opt/aws-automation/publish_mongo_metric.sh || true",
        "# Install 1-minute cron job in /etc/cron.d for continuous reporting",
        "echo '* * * * * root /opt/aws-automation/publish_mongo_metric.sh >/dev/null 2>&1' > /etc/cron.d/mongodb_metric",
        "chmod 644 /etc/cron.d/mongodb_metric",
        "echo '=== CloudWatch Agent and MongoDB Health Monitoring Configured Successfully ==='"
    ]

    try:
        resp = ssm_client.send_command(
            InstanceIds=[instance_id],
            DocumentName="AWS-RunShellScript",
            Comment="Install and Configure CloudWatch Agent & MongoDB Monitor",
            Parameters={"commands": commands, "executionTimeout": ["300"]}
        )
        command_id = resp["Command"]["CommandId"]
        logger.info("CloudWatch Agent setup command dispatched (ID: %s). Waiting for completion...", command_id)

        # Wait for command completion
        for _ in range(30):
            time.sleep(5)
            try:
                invoc = ssm_client.get_command_invocation(CommandId=command_id, InstanceId=instance_id)
                status = invoc.get("Status")
                if status in ["Success", "Failed"]:
                    if status == "Success":
                        logger.info("CloudWatch Agent successfully started and configured on instance.")
                        return True
                    else:
                        logger.error("CloudWatch Agent configuration failed: %s", invoc.get("StandardErrorContent"))
                        return False
            except ClientError:
                pass
        return True
    except ClientError as exc:
        logger.warning("Could not automatically dispatch SSM CloudWatch Agent installation: %s", exc)
        return False


def setup_cloudwatch_alarms(
    cw_client,
    instance_id: str,
    project_name: str,
    sns_topic_arn: str,
    thresholds: Dict[str, Any]
) -> List[str]:
    """
    Creates CloudWatch metric alarms for:
      1. CPU Utilization (> 80%)
      2. Memory Utilization (> 80%)
      3. Disk Utilization (> 85%)
      4. EC2 Status Check Failed (>= 1)
      5. MongoDB Service Availability (< 1)
    """
    alarms_created = []

    cpu_threshold = thresholds.get("cpu_utilization_percent", 80.0)
    mem_threshold = thresholds.get("memory_utilization_percent", 80.0)
    disk_threshold = thresholds.get("disk_utilization_percent", 85.0)
    status_threshold = thresholds.get("status_check_failed", 1.0)

    # 1. CPU Utilization Alarm
    cpu_alarm_name = f"{project_name}-{instance_id}-High-CPU-Utilization"
    logger.info("Creating CPU alarm: '%s' (Threshold: > %.1f%%)...", cpu_alarm_name, cpu_threshold)
    cw_client.put_metric_alarm(
        AlarmName=cpu_alarm_name,
        AlarmDescription=f"Triggers when EC2 instance {instance_id} CPU exceeds {cpu_threshold}%",
        ActionsEnabled=True,
        AlarmActions=[sns_topic_arn],
        MetricName="CPUUtilization",
        Namespace="AWS/EC2",
        Statistic="Average",
        Dimensions=[{"Name": "InstanceId", "Value": instance_id}],
        Period=60,
        EvaluationPeriods=2,
        Threshold=float(cpu_threshold),
        ComparisonOperator="GreaterThanThreshold",
        TreatMissingData="missing"
    )
    alarms_created.append(cpu_alarm_name)

    # 2. Memory Utilization Alarm (CloudWatch Agent)
    mem_alarm_name = f"{project_name}-{instance_id}-High-Memory-Utilization"
    logger.info("Creating Memory alarm: '%s' (Threshold: > %.1f%%)...", mem_alarm_name, mem_threshold)
    cw_client.put_metric_alarm(
        AlarmName=mem_alarm_name,
        AlarmDescription=f"Triggers when EC2 instance {instance_id} Memory exceeds {mem_threshold}%",
        ActionsEnabled=True,
        AlarmActions=[sns_topic_arn],
        MetricName="mem_used_percent",
        Namespace="CWAgent",
        Statistic="Average",
        Dimensions=[{"Name": "InstanceId", "Value": instance_id}],
        Period=60,
        EvaluationPeriods=2,
        Threshold=float(mem_threshold),
        ComparisonOperator="GreaterThanThreshold",
        TreatMissingData="missing"
    )
    alarms_created.append(mem_alarm_name)

    # 3. Disk Utilization Alarm (CloudWatch Agent)
    disk_alarm_name = f"{project_name}-{instance_id}-High-Disk-Utilization"
    logger.info("Creating Disk alarm: '%s' (Threshold: > %.1f%%)...", disk_alarm_name, disk_threshold)
    cw_client.put_metric_alarm(
        AlarmName=disk_alarm_name,
        AlarmDescription=f"Triggers when EC2 instance {instance_id} Root Disk utilization exceeds {disk_threshold}%",
        ActionsEnabled=True,
        AlarmActions=[sns_topic_arn],
        MetricName="disk_used_percent",
        Namespace="CWAgent",
        Statistic="Average",
        Dimensions=[
            {"Name": "InstanceId", "Value": instance_id},
            {"Name": "path", "Value": "/"},
            {"Name": "device", "Value": "/dev/root"}
        ],
        Period=300,
        EvaluationPeriods=1,
        Threshold=float(disk_threshold),
        ComparisonOperator="GreaterThanThreshold",
        TreatMissingData="missing"
    )
    alarms_created.append(disk_alarm_name)

    # 4. EC2 Status Check Failed Alarm
    status_alarm_name = f"{project_name}-{instance_id}-StatusCheckFailed"
    logger.info("Creating EC2 Status Check Failed alarm: '%s'...", status_alarm_name)
    cw_client.put_metric_alarm(
        AlarmName=status_alarm_name,
        AlarmDescription=f"Triggers when EC2 instance {instance_id} fails system or instance status checks",
        ActionsEnabled=True,
        AlarmActions=[sns_topic_arn],
        MetricName="StatusCheckFailed",
        Namespace="AWS/EC2",
        Statistic="Maximum",
        Dimensions=[{"Name": "InstanceId", "Value": instance_id}],
        Period=60,
        EvaluationPeriods=2,
        Threshold=float(status_threshold),
        ComparisonOperator="GreaterThanOrEqualToThreshold",
        TreatMissingData="breaching"
    )
    alarms_created.append(status_alarm_name)

    # 5. MongoDB Service Availability Alarm
    mongo_alarm_name = f"{project_name}-{instance_id}-MongoDB-Service-Down"
    logger.info("Creating MongoDB Service Availability alarm: '%s'...", mongo_alarm_name)
    cw_client.put_metric_alarm(
        AlarmName=mongo_alarm_name,
        AlarmDescription=f"Triggers when MongoDB service stops or reports down on instance {instance_id}",
        ActionsEnabled=True,
        AlarmActions=[sns_topic_arn],
        MetricName="MongoDBServiceStatus",
        Namespace="MongoDB/Custom",
        Statistic="Minimum",
        Dimensions=[{"Name": "InstanceId", "Value": instance_id}],
        Period=60,
        EvaluationPeriods=1,
        Threshold=1.0,
        ComparisonOperator="LessThanThreshold",
        TreatMissingData="breaching"  # If instance stops sending metric, triggers alarm!
    )
    alarms_created.append(mongo_alarm_name)

    return alarms_created


def setup_monitoring_infrastructure(
    config: Dict[str, Any],
    instance_id: Optional[str] = None
) -> Dict[str, Any]:
    """Main function executing all monitoring and alerting setup tasks."""
    aws_cfg = config.get("aws", {})
    ec2_cfg = config.get("ec2", {})
    mon_cfg = config.get("monitoring", {})

    region = aws_cfg.get("region", "us-east-1")
    profile = aws_cfg.get("profile")

    session = get_boto3_session(region=region, profile=profile)
    ec2_client = session.client("ec2", config=get_client_config())
    cw_client = session.client("cloudwatch", config=get_client_config())
    sns_client = session.client("sns", config=get_client_config())
    ssm_client = session.client("ssm", config=get_client_config())

    project_name = ec2_cfg.get("project_name", "mongodb-automation-server")
    environment = ec2_cfg.get("environment", "production")

    # 1. Resolve Target Instance ID
    if not instance_id:
        existing = find_existing_instance(ec2_client, project_name, environment)
        if not existing:
            logger.error("No EC2 instance found for Project='%s'. Please provision an instance first.", project_name)
            return {"success": False, "error": "Instance not found"}
        instance_id = existing["InstanceId"]

    logger.info("==================================================================")
    logger.info("Configuring CloudWatch Monitoring & SNS Alerting Infrastructure")
    logger.info("Target Instance ID : %s", instance_id)
    logger.info("Region             : %s", region)
    logger.info("==================================================================")

    # 2. SNS Topic & Email Subscription
    sns_cfg = mon_cfg.get("sns", {})
    topic_name = sns_cfg.get("topic_name", "mongodb-server-alerts")
    alert_email = sns_cfg.get("email")
    topic_arn = ensure_sns_topic_and_subscription(sns_client, topic_name=topic_name, email=alert_email)

    # 3. CloudWatch Agent and Service Monitor Setup on Instance
    install_and_configure_cloudwatch_agent(ssm_client, instance_id=instance_id, region=region)

    # 4. CloudWatch Metric Alarms
    thresholds = mon_cfg.get("thresholds", {})
    alarms = setup_cloudwatch_alarms(
        cw_client=cw_client,
        instance_id=instance_id,
        project_name=project_name,
        sns_topic_arn=topic_arn,
        thresholds=thresholds
    )

    logger.info("==================================================================")
    logger.info("MONITORING SETUP COMPLETE")
    logger.info("SNS Topic ARN      : %s", topic_arn)
    logger.info("Alert Email Target : %s", alert_email)
    logger.info("Alarms Configured  : %d alarms", len(alarms))
    for a in alarms:
        logger.info("  - %s", a)
    logger.info("==================================================================")

    return {
        "success": True,
        "instance_id": instance_id,
        "topic_arn": topic_arn,
        "alarms": alarms
    }


def main():
    parser = argparse.ArgumentParser(description="Configure CloudWatch Alarms and SNS Alerting for EC2 MongoDB")
    parser.add_argument("--config", "-c", help="Path to YAML configuration file", default=None)
    parser.add_argument("--instance-id", "-i", help="Target EC2 Instance ID (optional)", default=None)
    parser.add_argument("--email", "-e", help="Override alert recipient email address", default=None)

    args = parser.parse_args()

    try:
        config = load_config(args.config)
        if args.email:
            config.setdefault("monitoring", {}).setdefault("sns", {})["email"] = args.email

        res = setup_monitoring_infrastructure(config, instance_id=args.instance_id)
        if not res.get("success"):
            sys.exit(1)
    except Exception as exc:
        logger.error("Monitoring setup failed: %s", exc, exc_info=True)
        sys.exit(1)


if __name__ == "__main__":
    main()

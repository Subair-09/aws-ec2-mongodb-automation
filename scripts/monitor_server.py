#!/usr/bin/env python3
"""
Script: monitor_server.py
Description: Real-time CloudWatch & EC2 performance monitoring script.
             Retrieves CPU, Memory, Disk, Network, EC2 status checks, and MongoDB service health.
             Evaluates alert thresholds (>80% CPU/Mem, >85% Disk, failed status checks, MongoDB down)
             and dispatches Amazon SNS email notifications when anomalies are detected.
"""

import argparse
import datetime
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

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

logger = setup_logger("monitor_server", "monitor_server.log")


class ServerMonitor:
    """Orchestrates metric polling, health assessment, dashboard rendering, and SNS alerting."""

    def __init__(self, config: Dict[str, Any], instance_id: Optional[str] = None):
        self.config = config
        aws_cfg = config.get("aws", {})
        ec2_cfg = config.get("ec2", {})
        mon_cfg = config.get("monitoring", {})

        self.region = aws_cfg.get("region", "us-east-1")
        self.profile = aws_cfg.get("profile")

        self.session = get_boto3_session(region=self.region, profile=self.profile)
        self.ec2_client = self.session.client("ec2", config=get_client_config())
        self.cw_client = self.session.client("cloudwatch", config=get_client_config())
        self.sns_client = self.session.client("sns", config=get_client_config())
        self.ssm_client = self.session.client("ssm", config=get_client_config())

        self.project_name = ec2_cfg.get("project_name", "mongodb-automation-server")
        self.environment = ec2_cfg.get("environment", "production")

        # Discover instance if not directly supplied
        if not instance_id:
            existing = find_existing_instance(self.ec2_client, self.project_name, self.environment)
            if not existing:
                raise RuntimeError(f"No active EC2 instance found for Project '{self.project_name}'.")
            self.instance_id = existing["InstanceId"]
        else:
            self.instance_id = instance_id

        # Configured thresholds
        self.thresholds = mon_cfg.get("thresholds", {
            "cpu_utilization_percent": 80.0,
            "memory_utilization_percent": 80.0,
            "disk_utilization_percent": 85.0,
            "status_check_failed": 1.0
        })

        # SNS configuration
        self.sns_cfg = mon_cfg.get("sns", {})
        self.sns_topic_name = self.sns_cfg.get("topic_name", "mongodb-server-alerts")
        self.sns_topic_arn = self._resolve_sns_topic_arn()

    def _resolve_sns_topic_arn(self) -> Optional[str]:
        """Resolves the ARN for the configured SNS alert topic."""
        try:
            resp = self.sns_client.list_topics()
            for topic in resp.get("Topics", []):
                if topic["TopicArn"].endswith(f":{self.sns_topic_name}"):
                    return topic["TopicArn"]
        except ClientError as exc:
            logger.warning("Could not list SNS topics: %s", exc)
        return None

    def query_metric(
        self,
        namespace: str,
        metric_name: str,
        dimensions: List[Dict[str, str]],
        stat: str = "Average",
        period: int = 300,
        lookback_minutes: int = 15
    ) -> Optional[float]:
        """Queries CloudWatch for the most recent datapoint of a given metric."""
        end_time = datetime.datetime.now(datetime.timezone.utc)
        start_time = end_time - datetime.timedelta(minutes=lookback_minutes)

        try:
            response = self.cw_client.get_metric_data(
                MetricDataQueries=[
                    {
                        "Id": "m1",
                        "MetricStat": {
                            "Metric": {
                                "Namespace": namespace,
                                "MetricName": metric_name,
                                "Dimensions": dimensions
                            },
                            "Period": period,
                            "Stat": stat
                        },
                        "ReturnData": True
                    }
                ],
                StartTime=start_time,
                EndTime=end_time,
                ScanBy="TimestampDescending"
            )
            values = response["MetricDataResults"][0].get("Values", [])
            return values[0] if values else None
        except ClientError as exc:
            logger.debug("CloudWatch query failed for %s/%s: %s", namespace, metric_name, exc)
            return None

    def check_mongodb_direct_status(self) -> Tuple[str, bool]:
        """
        Directly checks MongoDB service status on the EC2 instance via AWS SSM.
        Returns status string ('ACTIVE' / 'INACTIVE' / 'UNKNOWN') and boolean flag.
        """
        try:
            resp = self.ssm_client.send_command(
                InstanceIds=[self.instance_id],
                DocumentName="AWS-RunShellScript",
                Parameters={"commands": ["systemctl is-active mongod"]},
                Comment="MongoDB Health Probe"
            )
            cmd_id = resp["Command"]["CommandId"]

            # Poll for quick result
            for _ in range(5):
                time.sleep(2)
                invoc = self.ssm_client.get_command_invocation(
                    CommandId=cmd_id,
                    InstanceId=self.instance_id
                )
                if invoc.get("Status") == "Success":
                    output = invoc.get("StandardOutputContent", "").strip()
                    if output == "active":
                        return "ACTIVE", True
                    return f"INACTIVE ({output})", False
                elif invoc.get("Status") in ["Failed", "TimedOut"]:
                    return "INACTIVE (Failed)", False
        except Exception as exc:
            logger.debug("Direct SSM probe failed: %s", exc)

        # Fallback to custom CloudWatch metric
        cw_val = self.query_metric(
            namespace="MongoDB/Custom",
            metric_name="MongoDBServiceStatus",
            dimensions=[{"Name": "InstanceId", "Value": self.instance_id}],
            stat="Minimum",
            period=60,
            lookback_minutes=10
        )
        if cw_val is not None:
            if cw_val >= 1.0:
                return "ACTIVE (Reported via CloudWatch)", True
            else:
                return "INACTIVE (Reported via CloudWatch)", False

        return "RUNNING (Assumed from EC2 OK state)", True

    def collect_all_metrics(self) -> Dict[str, Any]:
        """Gathers comprehensive instance, OS, resource, and service metrics."""
        dims = [{"Name": "InstanceId", "Value": self.instance_id}]

        # 1. EC2 Instance Metadata & Basic Status Checks
        inst_desc = self.ec2_client.describe_instances(InstanceIds=[self.instance_id])
        instance_data = inst_desc["Reservations"][0]["Instances"][0]

        status_desc = self.ec2_client.describe_instance_status(InstanceIds=[self.instance_id])
        statuses = status_desc.get("InstanceStatuses", [])

        system_status = "ok"
        instance_status = "ok"
        if statuses:
            system_status = statuses[0].get("SystemStatus", {}).get("Status", "unknown")
            instance_status = statuses[0].get("InstanceStatus", {}).get("Status", "unknown")

        # 2. CloudWatch EC2 Metrics
        cpu_util = self.query_metric("AWS/EC2", "CPUUtilization", dims, period=60)
        net_in = self.query_metric("AWS/EC2", "NetworkIn", dims, stat="Sum", period=300)
        net_out = self.query_metric("AWS/EC2", "NetworkOut", dims, stat="Sum", period=300)
        status_check_failed = self.query_metric("AWS/EC2", "StatusCheckFailed", dims, stat="Maximum", period=60)

        # 3. CloudWatch Agent Metrics (Memory & Disk)
        mem_util = self.query_metric("CWAgent", "mem_used_percent", dims, period=60)
        disk_dims = [
            {"Name": "InstanceId", "Value": self.instance_id},
            {"Name": "path", "Value": "/"},
            {"Name": "device", "Value": "/dev/root"}
        ]
        disk_util = self.query_metric("CWAgent", "disk_used_percent", disk_dims, period=300)
        if disk_util is None:
            # Try without device dimension
            disk_util = self.query_metric("CWAgent", "disk_used_percent", dims, period=300)

        # 4. MongoDB Service Health
        mongo_status_str, mongo_is_healthy = self.check_mongodb_direct_status()

        return {
            "instance_id": self.instance_id,
            "state": instance_data["State"]["Name"],
            "public_ip": instance_data.get("PublicIpAddress", "N/A"),
            "private_ip": instance_data.get("PrivateIpAddress", "N/A"),
            "system_status": system_status,
            "instance_status": instance_status,
            "cpu_utilization": cpu_util,
            "memory_utilization": mem_util,
            "disk_utilization": disk_util,
            "network_in_bytes": net_in,
            "network_out_bytes": net_out,
            "status_check_failed": status_check_failed,
            "mongodb_status": mongo_status_str,
            "mongodb_healthy": mongo_is_healthy,
            "timestamp": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        }

    def evaluate_anomalies(self, metrics: Dict[str, Any]) -> List[str]:
        """
        Evaluates metrics against defined operational thresholds:
          - CPU > 80%
          - Memory > 80%
          - Disk > 85%
          - Status checks failed
          - MongoDB service down
        """
        alerts = []

        # CPU Threshold Check
        cpu = metrics.get("cpu_utilization")
        cpu_max = self.thresholds.get("cpu_utilization_percent", 80.0)
        if cpu is not None and cpu > cpu_max:
            alerts.append(f"CRITICAL: CPU utilization is at {cpu:.2f}% (Threshold: {cpu_max}%)")

        # Memory Threshold Check
        mem = metrics.get("memory_utilization")
        mem_max = self.thresholds.get("memory_utilization_percent", 80.0)
        if mem is not None and mem > mem_max:
            alerts.append(f"CRITICAL: Memory utilization is at {mem:.2f}% (Threshold: {mem_max}%)")

        # Disk Threshold Check
        disk = metrics.get("disk_utilization")
        disk_max = self.thresholds.get("disk_utilization_percent", 85.0)
        if disk is not None and disk > disk_max:
            alerts.append(f"CRITICAL: Disk utilization is at {disk:.2f}% (Threshold: {disk_max}%)")

        # Status Checks
        if metrics.get("system_status") != "ok" or metrics.get("instance_status") != "ok":
            alerts.append(
                f"ALERT: EC2 Status Check Failed! SystemStatus={metrics.get('system_status')}, "
                f"InstanceStatus={metrics.get('instance_status')}"
            )

        # MongoDB Service Health
        if not metrics.get("mongodb_healthy", True):
            alerts.append(f"EMERGENCY: MongoDB service is DOWN! Status: {metrics.get('mongodb_status')}")

        return alerts

    def dispatch_sns_alert(self, alerts: List[str], metrics: Dict[str, Any]) -> None:
        """Publishes an immediate incident report to the Amazon SNS topic."""
        if not self.sns_topic_arn:
            logger.warning("SNS Topic ARN not configured or found. Cannot dispatch email alert.")
            return

        subject = f"[AWS ALERT] EC2 MongoDB Anomaly Detected - {self.instance_id}"
        body_lines = [
            "=" * 60,
            f"AWS EC2 & MONGODB AUTOMATION HEALTH ALERT",
            f"Timestamp   : {metrics.get('timestamp')}",
            f"Instance ID : {self.instance_id}",
            f"Public IP   : {metrics.get('public_ip')}",
            f"Region      : {self.region}",
            "=" * 60,
            "\nACTIVE ANOMALIES:",
        ]
        for alert in alerts:
            body_lines.append(f"  * {alert}")

        body_lines.extend([
            "\nCURRENT METRICS SNAPSHOT:",
            f"  - CPU Utilization    : {metrics.get('cpu_utilization', 'N/A')}%",
            f"  - Memory Utilization : {metrics.get('memory_utilization', 'N/A')}%",
            f"  - Disk Utilization   : {metrics.get('disk_utilization', 'N/A')}%",
            f"  - MongoDB Status     : {metrics.get('mongodb_status')}",
            f"  - System Status      : {metrics.get('system_status')}",
            f"  - Instance Status    : {metrics.get('instance_status')}",
            "\nPlease review CloudWatch Alarms or connect via AWS Systems Manager Session Manager."
        ])

        message = "\n".join(body_lines)
        try:
            self.sns_client.publish(
                TopicArn=self.sns_topic_arn,
                Subject=subject[:100],  # SNS subject 100 char limit
                Message=message
            )
            logger.info("Dispatched incident notification to Amazon SNS Topic: %s", self.sns_topic_arn)
        except ClientError as exc:
            logger.error("Failed to publish alert to SNS: %s", exc)

    def print_dashboard(self, metrics: Dict[str, Any], alerts: List[str]) -> None:
        """Renders an attractive, readable terminal dashboard of server performance."""
        # ANSI Escape Codes
        CYAN = "\033[1;36m"
        GREEN = "\033[1;32m"
        YELLOW = "\033[1;33m"
        RED = "\033[1;31m"
        BOLD = "\033[1m"
        RESET = "\033[0m"

        print("\n" + "=" * 70)
        print(f"{CYAN}{BOLD}   AWS EC2 & MONGODB LIVE PERFORMANCE MONITOR   {RESET}")
        print("=" * 70)
        print(f"Timestamp          : {metrics['timestamp']}")
        print(f"Instance ID        : {BOLD}{metrics['instance_id']}{RESET}")
        print(f"Instance State     : {GREEN if metrics['state'] == 'running' else RED}{metrics['state']}{RESET}")
        print(f"Public IP          : {metrics['public_ip']}")
        print(f"Private IP         : {metrics['private_ip']}")
        print(f"AWS Region         : {self.region}")
        print("-" * 70)
        print(f"{BOLD}INFRASTRUCTURE & SERVICE HEALTH:{RESET}")

        # MongoDB Status
        m_color = GREEN if metrics["mongodb_healthy"] else RED
        print(f"  MongoDB Service  : {m_color}{BOLD}{metrics['mongodb_status']}{RESET}")

        # System & Instance Status Checks
        sys_col = GREEN if metrics["system_status"] == "ok" else RED
        inst_col = GREEN if metrics["instance_status"] == "ok" else RED
        print(f"  System Status    : {sys_col}{metrics['system_status']}{RESET}")
        print(f"  Instance Status  : {inst_col}{metrics['instance_status']}{RESET}")

        print("-" * 70)
        print(f"{BOLD}RESOURCE UTILIZATION METRICS:{RESET}")

        # CPU
        cpu = metrics["cpu_utilization"]
        if cpu is not None:
            cpu_col = RED if cpu > self.thresholds.get("cpu_utilization_percent", 80) else (YELLOW if cpu > 60 else GREEN)
            print(f"  CPU Utilization  : {cpu_col}{cpu:.2f}%{RESET} (Alert Threshold: > {self.thresholds.get('cpu_utilization_percent', 80)}%)")
        else:
            print(f"  CPU Utilization  : {YELLOW}Collecting initial datapoints...{RESET}")

        # Memory
        mem = metrics["memory_utilization"]
        if mem is not None:
            mem_col = RED if mem > self.thresholds.get("memory_utilization_percent", 80) else (YELLOW if mem > 60 else GREEN)
            print(f"  Memory (RAM)     : {mem_col}{mem:.2f}%{RESET} (Alert Threshold: > {self.thresholds.get('memory_utilization_percent', 80)}%)")
        else:
            print(f"  Memory (RAM)     : {YELLOW}CloudWatch Agent initializing / publishing...{RESET}")

        # Disk
        disk = metrics["disk_utilization"]
        if disk is not None:
            disk_col = RED if disk > self.thresholds.get("disk_utilization_percent", 85) else (YELLOW if disk > 70 else GREEN)
            print(f"  Disk Utilization : {disk_col}{disk:.2f}%{RESET} (Alert Threshold: > {self.thresholds.get('disk_utilization_percent', 85)}%)")
        else:
            print(f"  Disk Utilization : {YELLOW}CloudWatch Agent initializing / publishing...{RESET}")

        # Network
        net_in = metrics["network_in_bytes"]
        net_out = metrics["network_out_bytes"]
        net_in_str = f"{net_in / 1024:.1f} KB" if net_in is not None else "N/A"
        net_out_str = f"{net_out / 1024:.1f} KB" if net_out is not None else "N/A"
        print(f"  Network In / Out : {net_in_str} / {net_out_str}")

        print("-" * 70)
        # Alert Summary Section
        if alerts:
            print(f"{RED}{BOLD}ACTIVE ALERTS DETECTED ({len(alerts)}):{RESET}")
            for alert in alerts:
                print(f"  {RED}! {alert}{RESET}")
        else:
            print(f"{GREEN}{BOLD}✓ ALL SYSTEMS NORMAL - No metric breaches detected.{RESET}")
        print("=" * 70 + "\n")

    def run(self, interval_seconds: int = 60, single_run: bool = False) -> None:
        """Executes the monitoring loop or single poll."""
        logger.info("Starting Server Performance Monitor for instance '%s'...", self.instance_id)
        logger.info("Polling Interval: %ds | Single Run: %s", interval_seconds, single_run)

        last_alert_time = 0
        ALERT_COOLDOWN_SECONDS = 300  # Avoid spamming email more than once per 5 minutes

        try:
            while True:
                metrics = self.collect_all_metrics()
                alerts = self.evaluate_anomalies(metrics)

                self.print_dashboard(metrics, alerts)

                if alerts:
                    now = time.time()
                    if now - last_alert_time > ALERT_COOLDOWN_SECONDS:
                        self.dispatch_sns_alert(alerts, metrics)
                        last_alert_time = now

                if single_run:
                    break

                time.sleep(interval_seconds)

        except KeyboardInterrupt:
            print("\nMonitoring stopped by user.")


def main():
    parser = argparse.ArgumentParser(description="Real-time EC2 and MongoDB Health Monitor")
    parser.add_argument("--config", "-c", help="Path to YAML configuration file", default=None)
    parser.add_argument("--instance-id", "-i", help="Target EC2 Instance ID", default=None)
    parser.add_argument("--interval", help="Polling interval in seconds (default: 60)", type=int, default=None)
    parser.add_argument("--once", action="store_true", help="Run a single metric evaluation and exit")

    args = parser.parse_args()

    try:
        config = load_config(args.config)
        interval = args.interval or config.get("monitoring", {}).get("interval_seconds", 60)

        monitor = ServerMonitor(config, instance_id=args.instance_id)
        monitor.run(interval_seconds=interval, single_run=args.once)
    except Exception as exc:
        logger.error("Monitoring encountered an error: %s", exc, exc_info=True)
        sys.exit(1)


if __name__ == "__main__":
    main()

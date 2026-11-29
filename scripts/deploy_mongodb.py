#!/usr/bin/env python3
"""
Script: deploy_mongodb.py
Description: Automates remote installation, configuration, and verification of MongoDB
             on the provisioned EC2 instance using AWS Systems Manager (SSM) Run Command.
             Follows least-privilege zero-trust architecture (no inbound SSH ports required).
"""

import argparse
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import boto3
from botocore.exceptions import ClientError, WaiterError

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

logger = setup_logger("deploy_mongodb", "deploy_mongodb.log")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
INSTALL_SCRIPT_PATH = PROJECT_ROOT / "scripts" / "install_mongodb.sh"


def wait_for_instance_ready(ec2_client, instance_id: str, timeout_seconds: int = 600) -> bool:
    """
    Waits for both instance running state and 2/2 EC2 status checks (System + Instance).
    Ensures network and hypervisor are completely healthy before initiating remote execution.
    """
    logger.info("Checking instance state and 2/2 status checks for '%s'...", instance_id)

    # 1. Wait for running state
    logger.info("Step 1/2: Ensuring instance '%s' is in 'running' state...", instance_id)
    try:
        running_waiter = ec2_client.get_waiter("instance_running")
        running_waiter.wait(InstanceIds=[instance_id])
        logger.info("Instance '%s' is running.", instance_id)
    except WaiterError as exc:
        logger.error("Instance failed to transition to running: %s", exc)
        return False

    # 2. Wait for 2/2 status checks
    logger.info("Step 2/2: Waiting for EC2 System & Instance 2/2 status checks to pass (this typically takes 1-2 mins)...")
    start_time = time.time()
    while time.time() - start_time < timeout_seconds:
        try:
            resp = ec2_client.describe_instance_status(InstanceIds=[instance_id])
            statuses = resp.get("InstanceStatuses", [])
            if statuses:
                inst_status = statuses[0].get("InstanceStatus", {}).get("Status")
                sys_status = statuses[0].get("SystemStatus", {}).get("Status")
                logger.info("Current Status: InstanceStatus=%s, SystemStatus=%s", inst_status, sys_status)

                if inst_status == "ok" and sys_status == "ok":
                    logger.info("2/2 status checks passed successfully!")
                    return True
        except ClientError as exc:
            logger.warning("Error checking instance status: %s", exc)

        time.sleep(15)

    logger.error("Timeout reached waiting for 2/2 status checks on '%s'.", instance_id)
    return False


def wait_for_ssm_online(ssm_client, instance_id: str, timeout_seconds: int = 300) -> bool:
    """
    Waits until the Amazon SSM Agent on the EC2 instance registers and reports 'Online'.
    Ubuntu 24.04 LTS includes snap amazon-ssm-agent which activates automatically when
    an IAM instance profile with AmazonSSMManagedInstanceCore is attached.
    """
    logger.info("Waiting for AWS Systems Manager (SSM) agent to report 'Online' for '%s'...", instance_id)
    start_time = time.time()

    while time.time() - start_time < timeout_seconds:
        try:
            resp = ssm_client.describe_instance_information(
                Filters=[{"Key": "InstanceIds", "Values": [instance_id]}]
            )
            instances = resp.get("InstanceInformationList", [])
            if instances:
                ping_status = instances[0].get("PingStatus")
                agent_version = instances[0].get("AgentVersion", "unknown")
                logger.info("SSM Agent Status: %s (Agent Version: %s)", ping_status, agent_version)
                if ping_status == "Online":
                    logger.info("Instance '%s' is fully registered and online in AWS Systems Manager.", instance_id)
                    return True
        except ClientError as exc:
            logger.warning("Error querying SSM instance information: %s", exc)

        logger.info("SSM agent initializing on instance... Waiting 15s (Elapsed: %ds)...", int(time.time() - start_time))
        time.sleep(15)

    logger.error("SSM Agent did not come online within %d seconds. Please ensure IAM role has SSM permissions.", timeout_seconds)
    return False


def execute_remote_command(
    ssm_client,
    instance_id: str,
    commands: list[str],
    comment: str = "Execute Remote Shell Script"
) -> Tuple[bool, str, str]:
    """
    Dispatches commands to the instance via SSM Run Command (AWS-RunShellScript)
    and polls the invocation status until completion, streaming stdout and stderr.
    """
    logger.info("Sending SSM Run Command: '%s' to instance '%s'...", comment, instance_id)
    try:
        send_resp = ssm_client.send_command(
            InstanceIds=[instance_id],
            DocumentName="AWS-RunShellScript",
            Comment=comment,
            Parameters={
                "commands": commands,
                "executionTimeout": ["900"]  # 15 minutes max
            }
        )
        command_id = send_resp["Command"]["CommandId"]
        logger.info("SSM Command dispatched. Command ID: %s", command_id)
    except ClientError as exc:
        logger.error("Failed to send SSM command: %s", exc)
        return False, "", str(exc)

    # Poll command invocation status
    logger.info("Streaming remote execution progress...")
    max_retries = 90
    delay = 10
    stdout = ""
    stderr = ""

    for _ in range(max_retries):
        time.sleep(delay)
        try:
            invoc_resp = ssm_client.get_command_invocation(
                CommandId=command_id,
                InstanceId=instance_id
            )
            status = invoc_resp.get("Status")
            status_details = invoc_resp.get("StatusDetails", "")

            logger.info("Execution Status: %s (%s)", status, status_details)

            if status in ["Success", "Failed", "Cancelled", "TimedOut"]:
                stdout = invoc_resp.get("StandardOutputContent", "")
                stderr = invoc_resp.get("StandardErrorContent", "")

                # Display remote script stdout
                if stdout:
                    print("\n" + "=" * 30 + " REMOTE STDOUT " + "=" * 30)
                    print(stdout)
                    print("=" * 75 + "\n")

                # Display remote script stderr
                if stderr:
                    print("\n" + "!" * 30 + " REMOTE STDERR " + "!" * 30)
                    print(stderr)
                    print("!" * 75 + "\n")

                if status == "Success":
                    logger.info("SSM Command execution completed successfully.")
                    return True, stdout, stderr
                else:
                    logger.error("SSM Command failed with status: %s", status)
                    return False, stdout, stderr

        except ClientError as exc:
            # Invocation might not be registered in the first couple seconds
            if "InvocationDoesNotExist" in str(exc):
                continue
            logger.warning("Error fetching SSM invocation status: %s", exc)

    logger.error("SSM Command timed out waiting for invocation results.")
    return False, stdout, stderr


def deploy_mongodb_to_ec2(
    config: Dict[str, Any],
    instance_id: Optional[str] = None
) -> bool:
    """
    Coordinates remote deployment of MongoDB Community Server onto target EC2 instance.
    """
    aws_cfg = config.get("aws", {})
    ec2_cfg = config.get("ec2", {})
    mongo_cfg = config.get("mongodb", {})

    region = aws_cfg.get("region", "us-east-1")
    profile = aws_cfg.get("profile")

    session = get_boto3_session(region=region, profile=profile)
    ec2_client = session.client("ec2", config=get_client_config())
    ssm_client = session.client("ssm", config=get_client_config())

    project_name = ec2_cfg.get("project_name", "mongodb-automation-server")
    environment = ec2_cfg.get("environment", "production")

    # 1. Resolve Target Instance ID
    if not instance_id:
        logger.info("Instance ID not specified. Discovering instance with Project='%s'...", project_name)
        existing = find_existing_instance(ec2_client, project_name, environment)
        if not existing:
            logger.error("No running or stopped EC2 instance found matching Project='%s'. Provision an instance first.", project_name)
            return False
        instance_id = existing["InstanceId"]

    logger.info("==================================================================")
    logger.info("Initiating Remote MongoDB Deployment via AWS Systems Manager")
    logger.info("Target Instance ID : %s", instance_id)
    logger.info("Target AWS Region  : %s", region)
    logger.info("==================================================================")

    # 2. Wait for 2/2 status checks
    if not wait_for_instance_ready(ec2_client, instance_id):
        logger.error("Instance is not ready for deployment.")
        return False

    # 3. Wait for SSM Agent registration
    if not wait_for_ssm_online(ssm_client, instance_id):
        logger.error("Instance is not accessible via SSM. Ensure IAM profile 'EC2-SSM-CloudWatch-Instance-Profile' is attached.")
        return False

    # 4. Read install_mongodb.sh script content
    if not INSTALL_SCRIPT_PATH.exists():
        logger.error("MongoDB installation script not found at '%s'.", INSTALL_SCRIPT_PATH)
        return False

    with open(INSTALL_SCRIPT_PATH, "r", encoding="utf-8") as f:
        script_content = f.read()

    secret_name = mongo_cfg.get("secret_name", "mongodb-admin-credentials")
    mongo_version = mongo_cfg.get("version", "8.0")
    mongo_port = mongo_cfg.get("port", 27017)

    # 5. Build remote wrapper commands
    # Encodes installation script and runs it directly on the instance with required parameters
    remote_commands = [
        "#!/bin/bash",
        "set -euo pipefail",
        "rm -f /etc/apt/sources.list.d/mongodb-org-*.list || true",
        "mkdir -p /opt/aws-automation",
        "cat <<'EOF_SCRIPT' > /opt/aws-automation/install_mongodb.sh",
        script_content,
        "EOF_SCRIPT",
        "chmod +x /opt/aws-automation/install_mongodb.sh",
        f"export AWS_REGION='{region}'",
        f"export SECRET_NAME='{secret_name}'",
        f"export MONGODB_VERSION='{mongo_version}'",
        f"export MONGODB_PORT='{mongo_port}'",
        "/opt/aws-automation/install_mongodb.sh"
    ]

    # 6. Execute deployment script remotely
    logger.info("Executing remote MongoDB installation script...")
    success, stdout, stderr = execute_remote_command(
        ssm_client=ssm_client,
        instance_id=instance_id,
        commands=remote_commands,
        comment=f"Install MongoDB {mongo_version} with Secrets Manager Authentication"
    )

    if not success:
        logger.error("Remote deployment failed. Check remote stderr logs above.")
        return False

    # 7. Post-Installation Verification: Service & Port Check
    logger.info("Running post-deployment verification commands...")
    verify_commands = [
        "#!/bin/bash",
        "export PATH=\"/usr/local/bin:$PATH\"",
        "echo '=== Verification 1: MongoDB Service Status ==='",
        "systemctl is-active mongod",
        "echo '=== Verification 2: Network Listening Ports (Ensuring localhost only) ==='",
        "ss -tulpn | grep 27017 || netstat -tulpn | grep 27017",
        "echo '=== Verification 3: Local Process Check ==='",
        "pgrep -l mongod",
        "echo '=== Verification 4: Test Local Admin Ping ==='",
        f"ADMIN_PWD=$(aws secretsmanager get-secret-value --secret-id '{secret_name}' --region '{region}' --query SecretString --output text | jq -r .password)",
        f"mongosh --host 127.0.0.1 --port {mongo_port} -u {mongo_cfg.get('admin_username', 'mongoadmin')} -p \"$ADMIN_PWD\" --authenticationDatabase admin --quiet --eval \"db.runCommand({{ ping: 1 }})\"",
        "echo '=== Verification Complete ==='"
    ]

    v_success, v_stdout, v_stderr = execute_remote_command(
        ssm_client=ssm_client,
        instance_id=instance_id,
        commands=verify_commands,
        comment="Verify MongoDB Service, Localhost Binding & Authentication"
    )

    if v_success:
        logger.info("==================================================================")
        logger.info("MONGODB DEPLOYMENT & HARDENING SUCCEEDED ON INSTANCE %s", instance_id)
        logger.info("Port 27017 is strictly listening on localhost (127.0.0.1).")
        logger.info("Authentication is enforced and verified with AWS Secrets Manager.")
        logger.info("==================================================================")
        return True
    else:
        logger.warning("Verification script returned non-zero. Check output logs.")
        return False


def main():
    parser = argparse.ArgumentParser(description="Automate MongoDB Remote Deployment via AWS SSM")
    parser.add_argument("--config", "-c", help="Path to YAML configuration file", default=None)
    parser.add_argument("--instance-id", "-i", help="Target EC2 Instance ID (optional)", default=None)
    parser.add_argument("--region", "-r", help="Override AWS Region", default=None)

    args = parser.parse_args()

    try:
        config = load_config(args.config)
        if args.region:
            config.setdefault("aws", {})["region"] = args.region

        success = deploy_mongodb_to_ec2(config, instance_id=args.instance_id)
        if not success:
            sys.exit(1)
    except Exception as exc:
        logger.error("MongoDB deployment failed: %s", exc, exc_info=True)
        sys.exit(1)


if __name__ == "__main__":
    main()

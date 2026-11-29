"""
Shared Utilities and Helper Functions for AWS EC2 & MongoDB Automation
Provides configuration parsing, AWS session management, logging,
public IP auto-detection, IAM provisioning, and Secrets Manager integration.
"""

import os
import sys
import json
import logging
import secrets
import string
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import boto3
import botocore
from botocore.config import Config
from botocore.exceptions import ClientError
import requests
import yaml

# Resolve project base directory
PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = PROJECT_ROOT / "config"
LOGS_DIR = PROJECT_ROOT / "logs"

# Ensure logs directory exists
LOGS_DIR.mkdir(parents=True, exist_ok=True)


class ColoredFormatter(logging.Formatter):
    """Custom logging formatter adding ANSI color output to console logs."""

    COLOR_CODES = {
        logging.DEBUG: "\033[0;36m",    # Cyan
        logging.INFO: "\033[0;32m",     # Green
        logging.WARNING: "\033[1;33m",  # Yellow
        logging.ERROR: "\033[0;31m",    # Red
        logging.CRITICAL: "\033[1;35m", # Magenta
    }
    RESET_CODE = "\033[0m"

    def format(self, record: logging.LogRecord) -> str:
        color = self.COLOR_CODES.get(record.levelno, self.RESET_CODE)
        message = super().format(record)
        return f"{color}{message}{self.RESET_CODE}"


def setup_logger(name: str = "aws_automation", log_file: Optional[str] = None) -> logging.Logger:
    """Configures a standardized logger with dual stream & file handlers."""
    logger = logging.getLogger(name)
    if logger.handlers:
        return logger

    logger.setLevel(logging.INFO)

    # Console Handler with colors
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setLevel(logging.INFO)
    console_fmt = ColoredFormatter(
        "[%(asctime)s] [%(levelname)s] [%(name)s]: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S"
    )
    console_handler.setFormatter(console_fmt)
    logger.addHandler(console_handler)

    # File Handler
    if not log_file:
        log_file = f"{name}.log"
    log_path = LOGS_DIR / log_file
    file_handler = logging.FileHandler(log_path, encoding="utf-8")
    file_handler.setLevel(logging.DEBUG)
    file_fmt = logging.Formatter(
        "[%(asctime)s] [%(levelname)s] [%(name)s] [%(filename)s:%(lineno)d]: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S"
    )
    file_handler.setFormatter(file_fmt)
    logger.addHandler(file_handler)

    return logger


logger = setup_logger("automation_utils")


def load_config(config_path: Optional[str] = None) -> Dict[str, Any]:
    """
    Loads configuration from YAML file with environment variable overrides.
    Falls back from config.yaml to config.example.yaml if config.yaml is absent.
    """
    default_config_path = CONFIG_DIR / "config.yaml"
    example_config_path = CONFIG_DIR / "config.example.yaml"

    target_path = Path(config_path) if config_path else default_config_path
    if not target_path.exists():
        if example_config_path.exists():
            logger.info("Config file '%s' not found. Falling back to '%s'.", target_path, example_config_path)
            target_path = example_config_path
        else:
            raise FileNotFoundError(f"Neither '{default_config_path}' nor '{example_config_path}' found.")

    with open(target_path, "r", encoding="utf-8") as file:
        config = yaml.safe_load(file) or {}

    # Environment variable overrides (AWS_REGION takes precedence over AWS_DEFAULT_REGION)
    if os.getenv("AWS_DEFAULT_REGION"):
        config.setdefault("aws", {})["region"] = os.getenv("AWS_DEFAULT_REGION")
    if os.getenv("AWS_REGION"):
        config.setdefault("aws", {})["region"] = os.getenv("AWS_REGION")
    if os.getenv("ENVIRONMENT"):
        config.setdefault("ec2", {})["environment"] = os.getenv("ENVIRONMENT")
    if os.getenv("PROJECT_NAME"):
        config.setdefault("ec2", {})["project_name"] = os.getenv("PROJECT_NAME")
    if os.getenv("ALLOWED_SSH_CIDR"):
        config.setdefault("ec2", {}).setdefault("security", {})["allowed_ssh_cidr"] = os.getenv("ALLOWED_SSH_CIDR")
    if os.getenv("ALERT_EMAIL"):
        config.setdefault("monitoring", {}).setdefault("sns", {})["email"] = os.getenv("ALERT_EMAIL")

    return config


def get_boto3_session(region: Optional[str] = None, profile: Optional[str] = None) -> boto3.Session:
    """Creates a Boto3 Session with configured region, profile, and adaptive retry policy."""
    session_kwargs: Dict[str, Any] = {}
    if profile:
        session_kwargs["profile_name"] = profile
    if region:
        session_kwargs["region_name"] = region

    return boto3.Session(**session_kwargs)


def get_client_config() -> Config:
    """Returns standard botocore client configuration with exponential backoff retries."""
    return Config(
        retries={
            "max_attempts": 5,
            "mode": "adaptive"
        },
        connect_timeout=10,
        read_timeout=30
    )


def get_public_ip() -> str:
    """
    Determines caller's current public IP address using external secure endpoints.
    Used for configuring zero-trust SSH security group access.
    """
    endpoints = [
        "https://checkip.amazonaws.com",
        "https://api.ipify.org",
        "https://ifconfig.me/ip"
    ]
    for url in endpoints:
        try:
            resp = requests.get(url, timeout=5)
            if resp.status_code == 200:
                ip = resp.text.strip()
                if ip:
                    logger.info("Auto-detected public IP address: %s", ip)
                    return f"{ip}/32"
        except Exception as exc:
            logger.debug("Failed to query IP from %s: %s", url, exc)

    logger.warning("Unable to automatically detect public IP. Falling back to localhost restriction.")
    return "127.0.0.1/32"


def generate_secure_password(length: int = 32) -> str:
    """Generates a cryptographically strong alphanumeric and symbol password."""
    alphabet = string.ascii_letters + string.digits + "!@#$%^&*()-_=+"
    while True:
        password = ''.join(secrets.choice(alphabet) for _ in range(length))
        # Ensure at least 1 lowercase, 1 uppercase, 1 digit, 1 special symbol
        if (any(c.islower() for c in password)
                and any(c.isupper() for c in password)
                and any(c.isdigit() for c in password)
                and any(c in "!@#$%^&*()-_=+" for c in password)):
            return password


def ensure_secrets_manager_secret(
    session: boto3.Session,
    secret_name: str,
    username: str = "mongoadmin",
    password: Optional[str] = None
) -> Tuple[str, Dict[str, str]]:
    """
    Retrieves or provisions database administrator credentials in AWS Secrets Manager.
    Avoids hardcoding passwords and ensures idempotent storage.
    """
    client = session.client("secretsmanager", config=get_client_config())
    try:
        response = client.get_secret_value(SecretId=secret_name)
        secret_data = json.loads(response["SecretString"])
        logger.info("Found existing secret in AWS Secrets Manager: '%s'", secret_name)
        return response["ARN"], secret_data
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ResourceNotFoundException":
            logger.info("Secret '%s' does not exist. Creating new credential secret...", secret_name)
            if not password:
                password = generate_secure_password(32)

            secret_payload = {
                "username": username,
                "password": password
            }
            create_resp = client.create_secret(
                Name=secret_name,
                Description="Automated MongoDB administrative credentials managed by Boto3",
                SecretString=json.dumps(secret_payload),
                Tags=[
                    {"Key": "ManagedBy", "Value": "Boto3-EC2-Automation"},
                    {"Key": "Service", "Value": "MongoDB"}
                ]
            )
            logger.info("Secret '%s' created successfully in AWS Secrets Manager.", secret_name)
            return create_resp["ARN"], secret_payload
        logger.error("Failed to access Secrets Manager: %s", exc)
        raise


def get_latest_ubuntu_ami(ec2_client) -> str:
    """
    Dynamically discovers the latest official Canonical Ubuntu 24.04 LTS (Noble)
    HVM SSD GP3 AMI ID for amd64 architecture in the target region.
    """
    logger.info("Querying AWS for latest official Ubuntu 24.04 LTS (Noble) AMI...")
    # Canonical official AWS Account ID: 099720109477
    try:
        response = ec2_client.describe_images(
            Owners=["099720109477"],
            Filters=[
                {"Name": "name", "Values": ["ubuntu/images/hvm-ssd-gp3/ubuntu-noble-24.04-amd64-server-*"]},
                {"Name": "state", "Values": ["available"]},
                {"Name": "architecture", "Values": ["x86_64"]}
            ]
        )
        images = response.get("Images", [])
        if not images:
            # Fallback to general hvm-ssd filter
            response = ec2_client.describe_images(
                Owners=["099720109477"],
                Filters=[
                    {"Name": "name", "Values": ["ubuntu/images/hvm-ssd/ubuntu-noble-24.04-amd64-server-*"]},
                    {"Name": "state", "Values": ["available"]}
                ]
            )
            images = response.get("Images", [])

        if not images:
            raise RuntimeError("No official Canonical Ubuntu 24.04 LTS AMI found in current region.")

        # Sort images by CreationDate descending to retrieve the most recent image
        images.sort(key=lambda x: x["CreationDate"], reverse=True)
        latest_ami = images[0]["ImageId"]
        logger.info("Resolved latest Ubuntu 24.04 LTS AMI: %s (%s)", latest_ami, images[0]["Name"])
        return latest_ami
    except ClientError as exc:
        logger.error("Failed to query Ubuntu 24.04 AMI: %s", exc)
        raise


def find_existing_instance(ec2_client, project_name: str, environment: str = "production") -> Optional[Dict[str, Any]]:
    """
    Checks if an EC2 instance matching the Project and Environment tags already exists.
    Ignores terminated instances to support idempotency.
    """
    try:
        response = ec2_client.describe_instances(
            Filters=[
                {"Name": "tag:Project", "Values": [project_name]},
                {"Name": "tag:Environment", "Values": [environment]},
                {"Name": "instance-state-name", "Values": ["pending", "running", "stopping", "stopped"]}
            ]
        )
        for reservation in response.get("Reservations", []):
            for instance in reservation.get("Instances", []):
                return instance
        return None
    except ClientError as exc:
        logger.error("Error looking up existing EC2 instances: %s", exc)
        raise


def ensure_iam_instance_profile(
    iam_client,
    role_name: str = "EC2-SSM-CloudWatch-Role",
    profile_name: str = "EC2-SSM-CloudWatch-Instance-Profile"
) -> str:
    """
    Ensures an IAM Role and Instance Profile exist with permissions for:
      - AWS Systems Manager (SSM)
      - CloudWatch Agent
      - Secrets Manager read access for MongoDB credentials
    """
    trust_policy = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Principal": {"Service": "ec2.amazonaws.com"},
                "Action": "sts:AssumeRole"
            }
        ]
    }

    # 1. Ensure IAM Role exists
    try:
        iam_client.get_role(RoleName=role_name)
        logger.info("IAM Role '%s' already exists.", role_name)
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "NoSuchEntity":
            logger.info("Creating IAM Role '%s'...", role_name)
            iam_client.create_role(
                RoleName=role_name,
                AssumeRolePolicyDocument=json.dumps(trust_policy),
                Description="Role for EC2 to connect to SSM, CloudWatch Agent, and Secrets Manager",
                Tags=[{"Key": "ManagedBy", "Value": "Boto3-Automation"}]
            )
        else:
            raise

    # 2. Attach Required Managed Policies
    managed_policies = [
        "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore",
        "arn:aws:iam::aws:policy/CloudWatchAgentServerPolicy"
    ]
    for policy_arn in managed_policies:
        try:
            iam_client.attach_role_policy(RoleName=role_name, PolicyArn=policy_arn)
            logger.info("Attached policy '%s' to role '%s'.", policy_arn.split("/")[-1], role_name)
        except ClientError as exc:
            logger.warning("Could not attach policy %s: %s", policy_arn, exc)

    # 3. Attach Inline Policy for Secrets Manager read access
    secrets_policy = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "AllowMongoDBSecretsAccess",
                "Effect": "Allow",
                "Action": [
                    "secretsmanager:GetSecretValue",
                    "secretsmanager:DescribeSecret"
                ],
                "Resource": "*"
            }
        ]
    }
    try:
        iam_client.put_role_policy(
            RoleName=role_name,
            PolicyName="MongoDBSecretsManagerAccessPolicy",
            PolicyDocument=json.dumps(secrets_policy)
        )
        logger.info("Attached Secrets Manager access policy to role '%s'.", role_name)
    except ClientError as exc:
        logger.warning("Could not put inline policy on role %s: %s", role_name, exc)

    # 4. Ensure Instance Profile exists
    try:
        iam_client.get_instance_profile(InstanceProfileName=profile_name)
        logger.info("IAM Instance Profile '%s' already exists.", profile_name)
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "NoSuchEntity":
            logger.info("Creating IAM Instance Profile '%s'...", profile_name)
            iam_client.create_instance_profile(
                InstanceProfileName=profile_name,
                Tags=[{"Key": "ManagedBy", "Value": "Boto3-Automation"}]
            )
        else:
            raise

    # 5. Add Role to Instance Profile if not already attached
    try:
        profile_info = iam_client.get_instance_profile(InstanceProfileName=profile_name)
        roles = [r["RoleName"] for r in profile_info["InstanceProfile"].get("Roles", [])]
        if role_name not in roles:
            iam_client.add_role_to_instance_profile(
                InstanceProfileName=profile_name,
                RoleName=role_name
            )
            logger.info("Added Role '%s' to Instance Profile '%s'.", role_name, profile_name)
            # Sleep briefly for IAM profile propagation
            time.sleep(10)
    except ClientError as exc:
        logger.warning("Error associating role with instance profile: %s", exc)

    return profile_name

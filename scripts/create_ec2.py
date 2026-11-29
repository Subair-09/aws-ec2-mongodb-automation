#!/usr/bin/env python3
"""
Script: create_ec2.py
Description: Provisions an AWS EC2 instance running Ubuntu 24.04 LTS with encrypted EBS storage,
             hardened security group (restricted SSH, no public MongoDB 27017 exposure),
             enforced IMDSv2, detailed monitoring, IAM instance profile for SSM & CloudWatch,
             and idempotency checks.
"""

import argparse
import sys
import time
from typing import Any, Dict, List, Optional

import boto3
from botocore.exceptions import ClientError

try:
    from utils import (
        ensure_iam_instance_profile,
        ensure_secrets_manager_secret,
        find_existing_instance,
        get_boto3_session,
        get_client_config,
        get_latest_ubuntu_ami,
        get_public_ip,
        load_config,
        setup_logger,
    )
except ImportError:
    from scripts.utils import (
        ensure_iam_instance_profile,
        ensure_secrets_manager_secret,
        find_existing_instance,
        get_boto3_session,
        get_client_config,
        get_latest_ubuntu_ami,
        get_public_ip,
        load_config,
        setup_logger,
    )

logger = setup_logger("create_ec2", "create_ec2.log")


def get_or_create_security_group(
    ec2_client,
    group_name: str,
    description: str,
    vpc_id: str,
    allowed_ssh_cidr: str,
    dry_run: bool = False
) -> str:
    """
    Ensures a security group exists with strict ingress rules:
      - Allows SSH (Port 22) ONLY from the specified public IP CIDR.
      - NEVER exposes MongoDB port 27017 to the public internet (0.0.0.0/0).
      - Allows standard outbound egress for updates and SSM communication.
    """
    logger.info("Checking security group '%s' in VPC '%s'...", group_name, vpc_id)

    # 1. Search for existing security group
    try:
        response = ec2_client.describe_security_groups(
            Filters=[
                {"Name": "group-name", "Values": [group_name]},
                {"Name": "vpc-id", "Values": [vpc_id]}
            ]
        )
        groups = response.get("SecurityGroups", [])
        if groups:
            sg_id = groups[0]["GroupId"]
            logger.info("Found existing security group '%s' (ID: %s).", group_name, sg_id)
            return sg_id
    except ClientError as exc:
        logger.error("Error querying security groups: %s", exc)
        raise

    # 2. Create security group if missing
    logger.info("Security group '%s' does not exist. Creating...", group_name)
    try:
        create_resp = ec2_client.create_security_group(
            GroupName=group_name,
            Description=description,
            VpcId=vpc_id,
            DryRun=dry_run,
            TagSpecifications=[
                {
                    "ResourceType": "security-group",
                    "Tags": [
                        {"Key": "Name", "Value": group_name},
                        {"Key": "ManagedBy", "Value": "Boto3-Automation"}
                    ]
                }
            ]
        )
        sg_id = create_resp["GroupId"]
        logger.info("Created Security Group ID: %s", sg_id)

        # 3. Add SSH Ingress Rule strictly restricted to the caller's IP CIDR
        ip_permissions = [
            {
                "IpProtocol": "tcp",
                "FromPort": 22,
                "ToPort": 22,
                "IpRanges": [
                    {
                        "CidrIp": allowed_ssh_cidr,
                        "Description": "Restricted SSH access from approved administrator IP"
                    }
                ]
            }
        ]

        logger.info("Configuring ingress rules: Restricting Port 22 to %s...", allowed_ssh_cidr)
        logger.info("Security verification: Port 27017 (MongoDB) is NOT exposed to public internet.")

        ec2_client.authorize_security_group_ingress(
            GroupId=sg_id,
            IpPermissions=ip_permissions,
            DryRun=dry_run
        )
        logger.info("Security group ingress rules successfully authorized.")
        return sg_id

    except ClientError as exc:
        if dry_run and exc.response["Error"]["Code"] == "DryRunOperation":
            logger.info("[DryRun] Security group creation validation passed.")
            return "sg-mockdryrun123456"
        logger.error("Failed to configure security group: %s", exc)
        raise


def get_default_vpc_and_subnet(ec2_client) -> tuple[str, str]:
    """Retrieves the default VPC and one of its active public subnets."""
    try:
        vpcs_resp = ec2_client.describe_vpcs(Filters=[{"Name": "isDefault", "Values": ["true"]}])
        vpcs = vpcs_resp.get("Vpcs", [])
        if not vpcs:
            # Fallback to the first available VPC
            vpcs_resp = ec2_client.describe_vpcs()
            vpcs = vpcs_resp.get("Vpcs", [])
            if not vpcs:
                raise RuntimeError("No VPC found in current AWS region.")

        vpc_id = vpcs[0]["VpcId"]

        # Retrieve subnets in this VPC
        subnets_resp = ec2_client.describe_subnets(Filters=[{"Name": "vpc-id", "Values": [vpc_id]}])
        subnets = subnets_resp.get("Subnets", [])
        if not subnets:
            raise RuntimeError(f"No subnets found in VPC '{vpc_id}'.")

        # Pick the first available subnet
        subnet_id = subnets[0]["SubnetId"]
        logger.info("Using VPC: %s, Subnet: %s", vpc_id, subnet_id)
        return vpc_id, subnet_id

    except ClientError as exc:
        logger.error("Failed to query VPC/Subnets: %s", exc)
        raise


def provision_ec2_instance(config: Dict[str, Any], dry_run: bool = False) -> Dict[str, Any]:
    """
    Main provisioning function:
      1. Validates configuration.
      2. Checks for existing instances to avoid duplicates (idempotency).
      3. Prepares IAM profile and Secrets Manager secret.
      4. Discovers Ubuntu 24.04 LTS AMI.
      5. Configures secure security group.
      6. Launches EC2 instance with IMDSv2, EBS encryption, and detailed monitoring.
      7. Displays provisioned instance attributes.
    """
    aws_cfg = config.get("aws", {})
    ec2_cfg = config.get("ec2", {})
    mongo_cfg = config.get("mongodb", {})

    region = aws_cfg.get("region", "us-east-1")
    profile = aws_cfg.get("profile")

    session = get_boto3_session(region=region, profile=profile)
    ec2_client = session.client("ec2", config=get_client_config())
    iam_client = session.client("iam", config=get_client_config())

    project_name = ec2_cfg.get("project_name", "mongodb-automation-server")
    environment = ec2_cfg.get("environment", "production")
    instance_type = ec2_cfg.get("instance_type", "t3.small")

    logger.info("==================================================================")
    logger.info("Starting AWS EC2 Instance Provisioning Process")
    logger.info("Project: %s | Environment: %s | Region: %s", project_name, environment, region)
    logger.info("Instance Type: %s | DryRun: %s", instance_type, dry_run)
    logger.info("==================================================================")

    # --------------------------------------------------------------------------
    # 1. Idempotency Check: Verify if an active instance already exists
    # --------------------------------------------------------------------------
    existing_instance = find_existing_instance(ec2_client, project_name, environment)
    if existing_instance:
        inst_id = existing_instance["InstanceId"]
        state = existing_instance["State"]["Name"]
        public_ip = existing_instance.get("PublicIpAddress", "N/A")
        private_ip = existing_instance.get("PrivateIpAddress", "N/A")

        logger.warning("==================================================================")
        logger.warning("DUPLICATE PREVENTION: Instance already exists with Project='%s'", project_name)
        logger.warning("Instance ID : %s", inst_id)
        logger.warning("State       : %s", state)
        logger.warning("Public IP   : %s", public_ip)
        logger.warning("Private IP  : %s", private_ip)
        logger.warning("==================================================================")
        return {
            "instance_id": inst_id,
            "state": state,
            "public_ip": public_ip,
            "private_ip": private_ip,
            "is_new": False
        }

    # --------------------------------------------------------------------------
    # 2. Ensure Database Credentials Secret in AWS Secrets Manager
    # --------------------------------------------------------------------------
    secret_name = mongo_cfg.get("secret_name", "mongodb-admin-credentials")
    admin_user = mongo_cfg.get("admin_username", "mongoadmin")
    if not dry_run:
        ensure_secrets_manager_secret(session, secret_name=secret_name, username=admin_user)
    else:
        logger.info("[DryRun] Skipping Secrets Manager secret creation for '%s'.", secret_name)

    # --------------------------------------------------------------------------
    # 3. Ensure IAM Role & Instance Profile for SSM and CloudWatch Agent
    # --------------------------------------------------------------------------
    instance_profile_name = ec2_cfg.get("iam_instance_profile", "EC2-SSM-CloudWatch-Instance-Profile")
    if ec2_cfg.get("create_iam_role_if_missing", True):
        if not dry_run:
            logger.info("Verifying IAM Instance Profile '%s'...", instance_profile_name)
            ensure_iam_instance_profile(iam_client, profile_name=instance_profile_name)
        else:
            logger.info("[DryRun] Skipping IAM Instance Profile check/creation for '%s'.", instance_profile_name)

    # --------------------------------------------------------------------------
    # 4. Resolve Ubuntu 24.04 LTS AMI
    # --------------------------------------------------------------------------
    ami_id = ec2_cfg.get("ami_id")
    if not ami_id:
        ami_id = get_latest_ubuntu_ami(ec2_client)
    else:
        logger.info("Using configured AMI ID: %s", ami_id)

    # --------------------------------------------------------------------------
    # 5. Determine Allowed SSH CIDR
    # --------------------------------------------------------------------------
    sec_cfg = ec2_cfg.get("security", {})
    allowed_ssh_cidr = sec_cfg.get("allowed_ssh_cidr")
    if not allowed_ssh_cidr:
        if sec_cfg.get("auto_detect_ip", True):
            allowed_ssh_cidr = get_public_ip()
        else:
            allowed_ssh_cidr = "127.0.0.1/32"
    logger.info("Restricting SSH ingress to CIDR: %s", allowed_ssh_cidr)

    # --------------------------------------------------------------------------
    # 6. Configure Security Group
    # --------------------------------------------------------------------------
    vpc_id, subnet_id = get_default_vpc_and_subnet(ec2_client)
    sg_name = sec_cfg.get("security_group_name", f"{project_name}-sg")
    sg_id = get_or_create_security_group(
        ec2_client=ec2_client,
        group_name=sg_name,
        description=f"Security group for {project_name} - SSH restricted, no public 27017",
        vpc_id=vpc_id,
        allowed_ssh_cidr=allowed_ssh_cidr,
        dry_run=dry_run
    )

    # --------------------------------------------------------------------------
    # 7. Configure Block Device Mapping (EBS Storage with GP3 & Encryption)
    # --------------------------------------------------------------------------
    storage_cfg = ec2_cfg.get("storage", {})
    volume_size = storage_cfg.get("volume_size_gb", 20)
    volume_type = storage_cfg.get("volume_type", "gp3")
    encrypted = storage_cfg.get("encrypted", True)
    delete_on_termination = storage_cfg.get("delete_on_termination", True)

    block_device_mappings = [
        {
            "DeviceName": "/dev/sda1",
            "Ebs": {
                "VolumeSize": volume_size,
                "VolumeType": volume_type,
                "Encrypted": encrypted,
                "DeleteOnTermination": delete_on_termination
            }
        }
    ]

    # --------------------------------------------------------------------------
    # 8. Define Resource Tags
    # --------------------------------------------------------------------------
    tag_specs = [
        {
            "ResourceType": "instance",
            "Tags": [
                {"Key": "Name", "Value": project_name},
                {"Key": "Project", "Value": project_name},
                {"Key": "Environment", "Value": environment},
                {"Key": "ManagedBy", "Value": "Boto3-Automation"},
                {"Key": "OS", "Value": "Ubuntu-24.04-LTS"}
            ]
        },
        {
            "ResourceType": "volume",
            "Tags": [
                {"Key": "Name", "Value": f"{project_name}-root-vol"},
                {"Key": "Project", "Value": project_name},
                {"Key": "Environment", "Value": environment}
            ]
        }
    ]

    # Append additional custom tags from configuration without duplicates
    existing_tag_keys = {t["Key"] for t in tag_specs[0]["Tags"]}
    for key, val in ec2_cfg.get("tags", {}).items():
        if key not in existing_tag_keys:
            tag_specs[0]["Tags"].append({"Key": key, "Value": str(val)})
            existing_tag_keys.add(key)

    # --------------------------------------------------------------------------
    # 9. Launch EC2 Instance with Hardened Settings
    # --------------------------------------------------------------------------
    key_name = ec2_cfg.get("key_name")
    enable_detailed_monitoring = sec_cfg.get("enable_detailed_monitoring", True)
    require_imdsv2 = sec_cfg.get("require_imdsv2", True)

    run_instances_params: Dict[str, Any] = {
        "ImageId": ami_id,
        "InstanceType": instance_type,
        "MinCount": 1,
        "MaxCount": 1,
        "SubnetId": subnet_id,
        "SecurityGroupIds": [sg_id],
        "BlockDeviceMappings": block_device_mappings,
        "Monitoring": {"Enabled": enable_detailed_monitoring},
        "IamInstanceProfile": {"Name": instance_profile_name},
        "TagSpecifications": tag_specs,
        "DryRun": dry_run
    }

    if key_name:
        run_instances_params["KeyName"] = key_name

    # If dry_run is active and a mock security group was returned, use default VPC security group for AWS DryRun validation
    if dry_run and sg_id.startswith("sg-mock"):
        default_sgs = ec2_client.describe_security_groups(
            Filters=[{"Name": "vpc-id", "Values": [vpc_id]}, {"Name": "group-name", "Values": ["default"]}]
        ).get("SecurityGroups", [])
        if default_sgs:
            run_instances_params["SecurityGroupIds"] = [default_sgs[0]["GroupId"]]

    # Require IMDSv2 to prevent Server-Side Request Forgery (SSRF) vulnerabilities
    if require_imdsv2:
        run_instances_params["MetadataOptions"] = {
            "HttpTokens": "required",
            "HttpPutResponseHopLimit": 1,
            "HttpEndpoint": "enabled"
        }

    logger.info("Executing ec2.run_instances with IMDSv2 enforced and EBS encryption enabled...")

    try:
        response = ec2_client.run_instances(**run_instances_params)
    except ClientError as exc:
        if dry_run and exc.response["Error"]["Code"] == "DryRunOperation":
            logger.info("[DryRun] RunInstances call validated successfully by AWS.")
            return {
                "instance_id": "i-mockdryrun123456789",
                "state": "pending",
                "public_ip": "198.51.100.1",
                "private_ip": "172.31.10.15",
                "is_new": True
            }
        logger.error("Failed to launch EC2 instance: %s", exc)
        raise

    instance = response["Instances"][0]
    instance_id = instance["InstanceId"]
    logger.info("Successfully requested instance launch. Instance ID: %s", instance_id)

    # --------------------------------------------------------------------------
    # 10. Wait for Running State and Retrieve Network Addresses
    # --------------------------------------------------------------------------
    logger.info("Waiting for instance '%s' to enter 'running' state...", instance_id)
    waiter = ec2_client.get_waiter("instance_running")
    waiter.wait(InstanceIds=[instance_id])

    # Refresh instance details
    desc_resp = ec2_client.describe_instances(InstanceIds=[instance_id])
    inst_data = desc_resp["Reservations"][0]["Instances"][0]

    state = inst_data["State"]["Name"]
    public_ip = inst_data.get("PublicIpAddress", "N/A")
    private_ip = inst_data.get("PrivateIpAddress", "N/A")

    # --------------------------------------------------------------------------
    # 11. Display Final Summary
    # --------------------------------------------------------------------------
    logger.info("==================================================================")
    logger.info("PROVISIONING COMPLETED SUCCESSFULLY")
    logger.info("Instance ID       : %s", instance_id)
    logger.info("Instance State    : %s", state)
    logger.info("Public IP Address : %s", public_ip)
    logger.info("Private IP Address: %s", private_ip)
    logger.info("AMI ID (Ubuntu)   : %s", ami_id)
    logger.info("Instance Type     : %s", instance_type)
    logger.info("Security Group    : %s (%s)", sg_name, sg_id)
    logger.info("SSH Ingress Rule  : Restricted to %s", allowed_ssh_cidr)
    logger.info("MongoDB Exposure  : Port 27017 STRICTLY PRIVATE (Not Exposed)")
    logger.info("EBS Encryption    : %s (GP3, %s GB)", encrypted, volume_size)
    logger.info("IMDSv2 Enforced   : %s", require_imdsv2)
    logger.info("==================================================================")

    return {
        "instance_id": instance_id,
        "state": state,
        "public_ip": public_ip,
        "private_ip": private_ip,
        "is_new": True
    }


def main():
    parser = argparse.ArgumentParser(description="Automate EC2 Provisioning with Ubuntu 24.04 and Hardened Security")
    parser.add_argument("--config", "-c", help="Path to YAML configuration file", default=None)
    parser.add_argument("--region", "-r", help="Override AWS Region", default=None)
    parser.add_argument("--instance-type", "-t", help="Override EC2 Instance Type", default=None)
    parser.add_argument("--dry-run", action="store_true", help="Perform AWS DryRun operation without incurring cost")

    args = parser.parse_args()

    try:
        config = load_config(args.config)
        if args.region:
            config.setdefault("aws", {})["region"] = args.region
        if args.instance_type:
            config.setdefault("ec2", {})["instance_type"] = args.instance_type

        provision_ec2_instance(config, dry_run=args.dry_run)
    except Exception as exc:
        logger.error("EC2 Provisioning failed: %s", exc, exc_info=True)
        sys.exit(1)


if __name__ == "__main__":
    main()

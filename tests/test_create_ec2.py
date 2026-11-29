"""
Unit and Mock Tests for create_ec2.py
Verifies:
  - Idempotency / duplicate instance detection
  - Security group creation with restricted SSH and strictly blocked MongoDB 27017
  - IMDSv2 enforcement
  - EBS GP3 storage encryption
"""

from unittest.mock import MagicMock, patch
import pytest
from botocore.exceptions import ClientError
from create_ec2 import (
    find_existing_instance,
    get_or_create_security_group,
    provision_ec2_instance,
)


def test_find_existing_instance_found():
    """Verifies that an active existing instance is discovered properly."""
    mock_ec2 = MagicMock()
    mock_ec2.describe_instances.return_value = {
        "Reservations": [
            {
                "Instances": [
                    {
                        "InstanceId": "i-0123456789abcdef0",
                        "State": {"Name": "running"},
                        "PublicIpAddress": "54.210.10.20",
                        "PrivateIpAddress": "172.31.5.12"
                    }
                ]
            }
        ]
    }

    inst = find_existing_instance(mock_ec2, "test-mongodb-server", "test")
    assert inst is not None
    assert inst["InstanceId"] == "i-0123456789abcdef0"
    assert inst["State"]["Name"] == "running"


def test_find_existing_instance_none():
    """Verifies that empty results return None."""
    mock_ec2 = MagicMock()
    mock_ec2.describe_instances.return_value = {"Reservations": []}

    inst = find_existing_instance(mock_ec2, "non-existent-server", "test")
    assert inst is None


def test_get_or_create_security_group_existing():
    """Verifies existing security group is reused without creating a duplicate."""
    mock_ec2 = MagicMock()
    mock_ec2.describe_security_groups.return_value = {
        "SecurityGroups": [{"GroupId": "sg-existing12345"}]
    }

    sg_id = get_or_create_security_group(
        ec2_client=mock_ec2,
        group_name="test-sg",
        description="test",
        vpc_id="vpc-12345",
        allowed_ssh_cidr="203.0.113.10/32"
    )
    assert sg_id == "sg-existing12345"
    mock_ec2.create_security_group.assert_not_called()


def test_get_or_create_security_group_creates_with_restricted_ssh():
    """Verifies new security group creates restricted SSH and blocks port 27017 from public access."""
    mock_ec2 = MagicMock()
    mock_ec2.describe_security_groups.return_value = {"SecurityGroups": []}
    mock_ec2.create_security_group.return_value = {"GroupId": "sg-new123456"}

    allowed_cidr = "198.51.100.25/32"
    sg_id = get_or_create_security_group(
        ec2_client=mock_ec2,
        group_name="test-sg",
        description="test desc",
        vpc_id="vpc-12345",
        allowed_ssh_cidr=allowed_cidr
    )
    assert sg_id == "sg-new123456"
    mock_ec2.create_security_group.assert_called_once()

    # Check authorize_security_group_ingress call
    mock_ec2.authorize_security_group_ingress.assert_called_once()
    call_args = mock_ec2.authorize_security_group_ingress.call_args[1]
    perms = call_args["IpPermissions"]

    # Verify only Port 22 is permitted, and restricted to allowed_cidr
    assert len(perms) == 1
    assert perms[0]["FromPort"] == 22
    assert perms[0]["ToPort"] == 22
    assert perms[0]["IpRanges"][0]["CidrIp"] == allowed_cidr

    # Crucial security check: Verify port 27017 is NEVER authorized
    for perm in perms:
        assert perm.get("FromPort") != 27017
        assert perm.get("ToPort") != 27017


def test_provision_ec2_duplicate_prevention(sample_config):
    """Verifies that if an instance already exists, provision_ec2_instance does not launch a new one."""
    with patch("create_ec2.get_boto3_session") as mock_session_getter:
        mock_session = MagicMock()
        mock_ec2 = MagicMock()
        mock_session.client.return_value = mock_ec2
        mock_session_getter.return_value = mock_session

        mock_ec2.describe_instances.return_value = {
            "Reservations": [
                {
                    "Instances": [
                        {
                            "InstanceId": "i-existing999",
                            "State": {"Name": "running"},
                            "PublicIpAddress": "54.10.20.30",
                            "PrivateIpAddress": "172.31.1.2"
                        }
                    ]
                }
            ]
        }

        result = provision_ec2_instance(sample_config)
        assert result["instance_id"] == "i-existing999"
        assert result["is_new"] is False
        mock_ec2.run_instances.assert_not_called()


def test_provision_ec2_launches_with_imdsv2_and_encryption(sample_config):
    """Verifies that a new launch enforces IMDSv2, EBS encryption, and detailed monitoring."""
    with patch("create_ec2.get_boto3_session") as mock_session_getter, \
         patch("create_ec2.find_existing_instance", return_value=None), \
         patch("create_ec2.ensure_secrets_manager_secret", return_value=("arn:aws:secret", {})), \
         patch("create_ec2.ensure_iam_instance_profile", return_value="Test-Role"), \
         patch("create_ec2.get_default_vpc_and_subnet", return_value=("vpc-1", "subnet-1")), \
         patch("create_ec2.get_or_create_security_group", return_value="sg-123"):

        mock_session = MagicMock()
        mock_ec2 = MagicMock()
        mock_session.client.return_value = mock_ec2
        mock_session_getter.return_value = mock_session

        mock_ec2.run_instances.return_value = {
            "Instances": [{"InstanceId": "i-newlaunch123"}]
        }
        mock_waiter = MagicMock()
        mock_ec2.get_waiter.return_value = mock_waiter
        mock_ec2.describe_instances.return_value = {
            "Reservations": [
                {
                    "Instances": [
                        {
                            "InstanceId": "i-newlaunch123",
                            "State": {"Name": "running"},
                            "PublicIpAddress": "54.200.1.2",
                            "PrivateIpAddress": "172.31.2.3"
                        }
                    ]
                }
            ]
        }

        result = provision_ec2_instance(sample_config)

        assert result["instance_id"] == "i-newlaunch123"
        assert result["is_new"] is True

        # Verify run_instances parameters
        mock_ec2.run_instances.assert_called_once()
        params = mock_ec2.run_instances.call_args[1]

        # 1. IMDSv2 check
        assert params["MetadataOptions"]["HttpTokens"] == "required"
        assert params["MetadataOptions"]["HttpPutResponseHopLimit"] == 1

        # 2. EBS GP3 and Encryption check
        ebs_cfg = params["BlockDeviceMappings"][0]["Ebs"]
        assert ebs_cfg["Encrypted"] is True
        assert ebs_cfg["VolumeType"] == "gp3"

        # 3. Detailed Monitoring check
        assert params["Monitoring"]["Enabled"] is True

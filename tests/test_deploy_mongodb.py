"""
Unit and Mock Tests for deploy_mongodb.py
Verifies:
  - Instance readiness and 2/2 status checks
  - SSM Agent online check
  - SSM command dispatch and output capture
  - deploy_mongodb_to_ec2 orchestration
"""

from unittest.mock import MagicMock, patch
import pytest
from deploy_mongodb import (
    deploy_mongodb_to_ec2,
    execute_remote_command,
    wait_for_instance_ready,
    wait_for_ssm_online,
)


def test_wait_for_instance_ready_success():
    """Verifies that wait_for_instance_ready succeeds when 2/2 status checks pass."""
    mock_ec2 = MagicMock()
    mock_waiter = MagicMock()
    mock_ec2.get_waiter.return_value = mock_waiter

    mock_ec2.describe_instance_status.return_value = {
        "InstanceStatuses": [
            {
                "InstanceStatus": {"Status": "ok"},
                "SystemStatus": {"Status": "ok"}
            }
        ]
    }

    assert wait_for_instance_ready(mock_ec2, "i-test123", timeout_seconds=10) is True


def test_wait_for_ssm_online_success():
    """Verifies that wait_for_ssm_online detects Online agent status."""
    mock_ssm = MagicMock()
    mock_ssm.describe_instance_information.return_value = {
        "InstanceInformationList": [
            {
                "InstanceId": "i-test123",
                "PingStatus": "Online",
                "AgentVersion": "3.3.0.0"
            }
        ]
    }

    assert wait_for_ssm_online(mock_ssm, "i-test123", timeout_seconds=10) is True


def test_execute_remote_command_success():
    """Verifies that SSM Run Command sends the script and streams output."""
    mock_ssm = MagicMock()
    mock_ssm.send_command.return_value = {
        "Command": {"CommandId": "cmd-123456"}
    }
    mock_ssm.get_command_invocation.return_value = {
        "Status": "Success",
        "StatusDetails": "Success",
        "StandardOutputContent": "MongoDB installed successfully",
        "StandardErrorContent": ""
    }

    success, stdout, stderr = execute_remote_command(
        ssm_client=mock_ssm,
        instance_id="i-test123",
        commands=["echo 'test'"]
    )

    assert success is True
    assert "MongoDB installed successfully" in stdout
    assert stderr == ""


def test_deploy_mongodb_orchestration(sample_config):
    """Verifies complete remote deployment flow end-to-end with mocks."""
    with patch("deploy_mongodb.get_boto3_session") as mock_session_getter, \
         patch("deploy_mongodb.wait_for_instance_ready", return_value=True), \
         patch("deploy_mongodb.wait_for_ssm_online", return_value=True), \
         patch("deploy_mongodb.execute_remote_command") as mock_exec:

        mock_session = MagicMock()
        mock_ec2 = MagicMock()
        mock_ssm = MagicMock()
        mock_session.client.side_effect = lambda service, **kwargs: mock_ec2 if service == "ec2" else mock_ssm
        mock_session_getter.return_value = mock_session

        # Mock two remote executions: 1 for install, 1 for verify
        mock_exec.side_effect = [
            (True, "Installation complete", ""),
            (True, "Verification passed: ping ok", "")
        ]

        result = deploy_mongodb_to_ec2(sample_config, instance_id="i-test123")
        assert result is True
        assert mock_exec.call_count == 2

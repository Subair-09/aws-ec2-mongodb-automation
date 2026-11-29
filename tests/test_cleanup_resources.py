"""
Unit and Mock Tests for cleanup_resources.py
"""

from unittest.mock import MagicMock, patch
import pytest
from cleanup_resources import cleanup_aws_resources


def test_cleanup_aws_resources_flow(sample_config):
    """Verifies that cleanup terminates the instance, deletes alarms, SNS topic, and secret."""
    with patch("cleanup_resources.get_boto3_session") as mock_session_getter, \
         patch("cleanup_resources.find_existing_instance") as mock_find, \
         patch("cleanup_resources.time.sleep"):

        mock_find.return_value = {"InstanceId": "i-test123"}

        mock_session = MagicMock()
        mock_ec2 = MagicMock()
        mock_cw = MagicMock()
        mock_sns = MagicMock()
        mock_sm = MagicMock()

        def client_side_effect(service, **kwargs):
            if service == "ec2":
                return mock_ec2
            if service == "cloudwatch":
                return mock_cw
            if service == "sns":
                return mock_sns
            if service == "secretsmanager":
                return mock_sm
            return MagicMock()

        mock_session.client.side_effect = client_side_effect
        mock_session_getter.return_value = mock_session

        # Mock CW alarms
        mock_cw.describe_alarms.return_value = {
            "MetricAlarms": [{"AlarmName": "test-mongodb-server-High-CPU"}]
        }

        # Mock SNS topic
        mock_sns.list_topics.return_value = {
            "Topics": [{"TopicArn": "arn:aws:sns:us-east-1:123456789012:test-mongodb-server-alerts"}]
        }

        # Mock EC2 describe instances
        mock_ec2.describe_instances.return_value = {
            "Reservations": [
                {
                    "Instances": [
                        {
                            "InstanceId": "i-test123",
                            "SecurityGroups": [{"GroupName": "test-mongodb-server-sg", "GroupId": "sg-12345"}]
                        }
                    ]
                }
            ]
        }

        mock_waiter = MagicMock()
        mock_ec2.get_waiter.return_value = mock_waiter

        cleanup_aws_resources(sample_config, instance_id="i-test123", force=True)

        # Verify calls
        mock_cw.delete_alarms.assert_called_once_with(AlarmNames=["test-mongodb-server-High-CPU"])
        mock_sns.delete_topic.assert_called_once_with(TopicArn="arn:aws:sns:us-east-1:123456789012:test-mongodb-server-alerts")
        mock_ec2.terminate_instances.assert_called_once_with(InstanceIds=["i-test123"])
        mock_sm.delete_secret.assert_called_once_with(
            SecretId="test-mongodb-credentials",
            ForceDeleteWithoutRecovery=True
        )

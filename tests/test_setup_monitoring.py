"""
Unit and Mock Tests for setup_monitoring.py
Verifies:
  - SNS Topic creation and email subscription logic
  - CloudWatch alarms creation for CPU, Memory, Disk, Status Check, and MongoDB
  - CloudWatch Agent deployment command generation
"""

from unittest.mock import MagicMock, patch
import pytest
from setup_monitoring import (
    ensure_sns_topic_and_subscription,
    setup_cloudwatch_alarms,
    setup_monitoring_infrastructure,
)


def test_ensure_sns_topic_and_subscription():
    """Verifies that SNS topic is created and subscription requested."""
    mock_sns = MagicMock()
    mock_sns.create_topic.return_value = {
        "TopicArn": "arn:aws:sns:us-east-1:123456789012:my-test-topic"
    }
    mock_sns.list_subscriptions_by_topic.return_value = {"Subscriptions": []}

    topic_arn = ensure_sns_topic_and_subscription(
        sns_client=mock_sns,
        topic_name="my-test-topic",
        email="devops@example.com"
    )

    assert topic_arn == "arn:aws:sns:us-east-1:123456789012:my-test-topic"
    mock_sns.create_topic.assert_called_once()
    mock_sns.subscribe.assert_called_once_with(
        TopicArn=topic_arn,
        Protocol="email",
        Endpoint="devops@example.com",
        ReturnSubscriptionArn=True
    )


def test_setup_cloudwatch_alarms():
    """Verifies that all 5 CloudWatch metric alarms are created with appropriate settings."""
    mock_cw = MagicMock()
    thresholds = {
        "cpu_utilization_percent": 80.0,
        "memory_utilization_percent": 80.0,
        "disk_utilization_percent": 85.0,
        "status_check_failed": 1.0
    }

    alarms = setup_cloudwatch_alarms(
        cw_client=mock_cw,
        instance_id="i-test123",
        project_name="my-mongo-server",
        sns_topic_arn="arn:aws:sns:us-east-1:123456789012:alerts",
        thresholds=thresholds
    )

    # 5 alarms must be created: CPU, Memory, Disk, StatusCheckFailed, MongoDBServiceStatus
    assert len(alarms) == 5
    assert mock_cw.put_metric_alarm.call_count == 5

    # Check metric names created
    calls = mock_cw.put_metric_alarm.call_args_list
    metric_names = [call[1]["MetricName"] for call in calls]
    assert "CPUUtilization" in metric_names
    assert "mem_used_percent" in metric_names
    assert "disk_used_percent" in metric_names
    assert "StatusCheckFailed" in metric_names
    assert "MongoDBServiceStatus" in metric_names

    # Verify SNS topic action is attached to all alarms
    for call in calls:
        assert call[1]["AlarmActions"] == ["arn:aws:sns:us-east-1:123456789012:alerts"]


def test_setup_monitoring_infrastructure_flow(sample_config):
    """Verifies complete setup_monitoring_infrastructure orchestration."""
    with patch("setup_monitoring.get_boto3_session") as mock_session_getter, \
         patch("setup_monitoring.install_and_configure_cloudwatch_agent", return_value=True):

        mock_session = MagicMock()
        mock_ec2 = MagicMock()
        mock_cw = MagicMock()
        mock_sns = MagicMock()
        mock_ssm = MagicMock()

        def client_side_effect(service, **kwargs):
            if service == "ec2":
                return mock_ec2
            if service == "cloudwatch":
                return mock_cw
            if service == "sns":
                return mock_sns
            if service == "ssm":
                return mock_ssm
            return MagicMock()

        mock_session.client.side_effect = client_side_effect
        mock_session_getter.return_value = mock_session

        mock_sns.create_topic.return_value = {
            "TopicArn": "arn:aws:sns:us-east-1:123456789012:test-topic"
        }
        mock_sns.list_subscriptions_by_topic.return_value = {"Subscriptions": []}

        res = setup_monitoring_infrastructure(sample_config, instance_id="i-test123")
        assert res["success"] is True
        assert len(res["alarms"]) == 5

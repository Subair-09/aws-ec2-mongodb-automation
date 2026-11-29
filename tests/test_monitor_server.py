"""
Unit and Mock Tests for monitor_server.py
Verifies:
  - Metric collection from CloudWatch and CloudWatch Agent
  - Evaluation of alert thresholds (CPU > 80%, Memory > 80%, Disk > 85%, Status Checks, MongoDB Down)
  - SNS alert formatting and dispatch
"""

from unittest.mock import MagicMock, patch
import pytest
from monitor_server import ServerMonitor


@pytest.fixture
def monitor_instance(sample_config):
    with patch("monitor_server.get_boto3_session") as mock_session_getter:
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

        mock_sns.list_topics.return_value = {
            "Topics": [{"TopicArn": "arn:aws:sns:us-east-1:123456789012:test-mongodb-server-alerts"}]
        }

        mon = ServerMonitor(sample_config, instance_id="i-test123")
        return mon


def test_evaluate_anomalies_normal(monitor_instance):
    """Verifies that normal metrics produce zero alerts."""
    normal_metrics = {
        "cpu_utilization": 25.0,
        "memory_utilization": 45.0,
        "disk_utilization": 50.0,
        "system_status": "ok",
        "instance_status": "ok",
        "mongodb_healthy": True,
        "mongodb_status": "ACTIVE"
    }
    alerts = monitor_instance.evaluate_anomalies(normal_metrics)
    assert len(alerts) == 0


def test_evaluate_anomalies_cpu_breach(monitor_instance):
    """Verifies alert when CPU > 80%."""
    metrics = {
        "cpu_utilization": 88.5,
        "memory_utilization": 40.0,
        "disk_utilization": 50.0,
        "system_status": "ok",
        "instance_status": "ok",
        "mongodb_healthy": True,
        "mongodb_status": "ACTIVE"
    }
    alerts = monitor_instance.evaluate_anomalies(metrics)
    assert len(alerts) == 1
    assert "CPU utilization is at 88.50%" in alerts[0]


def test_evaluate_anomalies_memory_breach(monitor_instance):
    """Verifies alert when Memory > 80%."""
    metrics = {
        "cpu_utilization": 30.0,
        "memory_utilization": 85.2,
        "disk_utilization": 50.0,
        "system_status": "ok",
        "instance_status": "ok",
        "mongodb_healthy": True,
        "mongodb_status": "ACTIVE"
    }
    alerts = monitor_instance.evaluate_anomalies(metrics)
    assert len(alerts) == 1
    assert "Memory utilization is at 85.20%" in alerts[0]


def test_evaluate_anomalies_disk_breach(monitor_instance):
    """Verifies alert when Disk > 85%."""
    metrics = {
        "cpu_utilization": 30.0,
        "memory_utilization": 50.0,
        "disk_utilization": 92.4,
        "system_status": "ok",
        "instance_status": "ok",
        "mongodb_healthy": True,
        "mongodb_status": "ACTIVE"
    }
    alerts = monitor_instance.evaluate_anomalies(metrics)
    assert len(alerts) == 1
    assert "Disk utilization is at 92.40%" in alerts[0]


def test_evaluate_anomalies_mongodb_down(monitor_instance):
    """Verifies alert when MongoDB service is down."""
    metrics = {
        "cpu_utilization": 15.0,
        "memory_utilization": 30.0,
        "disk_utilization": 40.0,
        "system_status": "ok",
        "instance_status": "ok",
        "mongodb_healthy": False,
        "mongodb_status": "INACTIVE (inactive)"
    }
    alerts = monitor_instance.evaluate_anomalies(metrics)
    assert any("MongoDB service is DOWN" in a for a in alerts)


def test_evaluate_anomalies_status_check_failed(monitor_instance):
    """Verifies alert when EC2 system status check fails."""
    metrics = {
        "cpu_utilization": 15.0,
        "memory_utilization": 30.0,
        "disk_utilization": 40.0,
        "system_status": "impaired",
        "instance_status": "ok",
        "mongodb_healthy": True,
        "mongodb_status": "ACTIVE"
    }
    alerts = monitor_instance.evaluate_anomalies(metrics)
    assert any("EC2 Status Check Failed" in a for a in alerts)


def test_dispatch_sns_alert(monitor_instance):
    """Verifies that dispatch_sns_alert calls SNS publish with formatted incident message."""
    alerts = ["CRITICAL: CPU utilization is at 90.00%"]
    metrics = {
        "timestamp": "2026-11-29 12:00:00",
        "public_ip": "54.1.2.3",
        "cpu_utilization": 90.0,
        "memory_utilization": 40.0,
        "disk_utilization": 50.0,
        "mongodb_status": "ACTIVE",
        "system_status": "ok",
        "instance_status": "ok"
    }

    monitor_instance.dispatch_sns_alert(alerts, metrics)
    monitor_instance.sns_client.publish.assert_called_once()
    call_args = monitor_instance.sns_client.publish.call_args[1]

    assert call_args["TopicArn"] == "arn:aws:sns:us-east-1:123456789012:test-mongodb-server-alerts"
    assert "CPU utilization is at 90.00%" in call_args["Message"]

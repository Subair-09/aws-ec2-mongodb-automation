"""
Pytest configuration and global fixtures for AWS EC2 & MongoDB Automation test suite.
Injects mock AWS credentials to prevent any accidental interaction with real AWS environments.
"""

import os
import sys
from pathlib import Path
import pytest

# Ensure scripts directory is in python search path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PROJECT_ROOT / "scripts"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


@pytest.fixture(autouse=True)
def mock_aws_credentials(monkeypatch):
    """Prevents Boto3 from accessing live AWS infrastructure during testing."""
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing-mock-access-key")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing-mock-secret-key")
    monkeypatch.setenv("AWS_SECURITY_TOKEN", "testing-mock-security-token")
    monkeypatch.setenv("AWS_SESSION_TOKEN", "testing-mock-session-token")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_REGION", "us-east-1")


@pytest.fixture
def sample_config():
    """Provides a standardized configuration dictionary for testing."""
    return {
        "aws": {
            "region": "us-east-1",
            "profile": None
        },
        "ec2": {
            "project_name": "test-mongodb-server",
            "environment": "test",
            "instance_type": "t3.small",
            "ami_id": "ami-0123456789abcdef0",
            "iam_instance_profile": "Test-EC2-SSM-Role",
            "create_iam_role_if_missing": False,
            "storage": {
                "volume_size_gb": 20,
                "volume_type": "gp3",
                "encrypted": True,
                "delete_on_termination": True
            },
            "security": {
                "security_group_name": "test-mongodb-sg",
                "allowed_ssh_cidr": "203.0.113.10/32",
                "auto_detect_ip": False,
                "enable_detailed_monitoring": True,
                "require_imdsv2": True
            },
            "tags": {
                "Project": "test-mongodb-server",
                "Environment": "test"
            }
        },
        "mongodb": {
            "version": "8.0",
            "port": 27017,
            "bind_ip": "127.0.0.1",
            "admin_username": "mongoadmin",
            "secret_name": "test-mongodb-credentials",
            "generate_strong_password": True
        },
        "monitoring": {
            "interval_seconds": 60,
            "thresholds": {
                "cpu_utilization_percent": 80.0,
                "memory_utilization_percent": 80.0,
                "disk_utilization_percent": 85.0,
                "status_check_failed": 1.0
            },
            "sns": {
                "topic_name": "test-mongodb-server-alerts",
                "email": "test-alerts@example.com"
            }
        }
    }

"""
Unit tests for configuration loading and validation.
"""

import os
from pathlib import Path
import pytest
from utils import load_config, generate_secure_password


def test_load_example_config():
    """Verifies that config.example.yaml loads cleanly and contains all essential blocks."""
    config = load_config()
    assert "aws" in config
    assert "ec2" in config
    assert "mongodb" in config
    assert "monitoring" in config

    assert config["aws"]["region"] == "us-east-1"
    assert config["ec2"]["instance_type"] == "t3.small"
    assert config["ec2"]["storage"]["encrypted"] is True
    assert config["ec2"]["security"]["require_imdsv2"] is True
    assert config["mongodb"]["port"] == 27017
    assert config["mongodb"]["bind_ip"] == "127.0.0.1"


def test_env_var_overrides(monkeypatch):
    """Verifies that environment variables take precedence over YAML config."""
    monkeypatch.setenv("AWS_REGION", "eu-west-1")
    monkeypatch.setenv("PROJECT_NAME", "custom-mongo-server")
    monkeypatch.setenv("ALLOWED_SSH_CIDR", "198.51.100.5/32")
    monkeypatch.setenv("ALERT_EMAIL", "ops@customcompany.com")

    config = load_config()
    assert config["aws"]["region"] == "eu-west-1"
    assert config["ec2"]["project_name"] == "custom-mongo-server"
    assert config["ec2"]["security"]["allowed_ssh_cidr"] == "198.51.100.5/32"
    assert config["monitoring"]["sns"]["email"] == "ops@customcompany.com"


def test_generate_secure_password():
    """Verifies password generation meets complexity and length requirements."""
    password = generate_secure_password(length=32)
    assert len(password) == 32
    assert any(c.islower() for c in password)
    assert any(c.isupper() for c in password)
    assert any(c.isdigit() for c in password)
    assert any(c in "!@#$%^&*()-_=+" for c in password)

<div align="center">

# Automated AWS EC2 Provisioning, Hardened MongoDB 8.0 & CloudWatch Infrastructure Monitoring

[![AWS SDK](https://img.shields.io/badge/AWS-Boto3%20v1.34%2B-orange.svg?style=for-the-badge&logo=amazon-aws)](https://aws.amazon.com/)
[![Ubuntu 24.04 LTS](https://img.shields.io/badge/OS-Ubuntu%2024.04%20LTS-E95420.svg?style=for-the-badge&logo=ubuntu)](https://releases.ubuntu.com/noble/)
[![MongoDB Version](https://img.shields.io/badge/Database-MongoDB%208.0%20Community-47A248.svg?style=for-the-badge&logo=mongodb)](https://www.mongodb.com/)
[![Python](https://img.shields.io/badge/Python-3.10%20%7C%203.11%20%7C%203.12%20%7C%203.15-3776AB.svg?style=for-the-badge&logo=python)](https://www.python.org/)
[![Tests Passing](https://img.shields.io/badge/Tests-26%20Passed%20(100%25)-brightgreen.svg?style=for-the-badge&logo=pytest)](https://docs.pytest.org/)
[![Security Standards](https://img.shields.io/badge/Security-IMDSv2%20%7C%20EBS%20Encrypted%20%7C%20Zero--Trust-107C41.svg?style=for-the-badge)](https://aws.amazon.com/security/)

An enterprise-grade Infrastructure Automation and DevOps engineering project that provisions a hardened **Ubuntu 24.04 LTS** virtual server on AWS, installs and secures **MongoDB Community Server 8.0** with **AWS Secrets Manager** authentication and localhost network isolation, and establishes real-time **Amazon CloudWatch** performance monitoring with **Amazon SNS** email alerting.

[Architecture](#architecture-overview) • [Key Features](#key-features--security-best-practices) • [Screenshots](#visual-showcase--live-screenshots) • [Quickstart](#step-by-step-deployment-guide) • [Verification & Tests](#testing--verification) • [Teardown](#teardown--cleanup-avoid-aws-charges)

</div>

---

## Architecture Overview

```mermaid
flowchart TD
    subgraph Management["DevOps Workstation"]
        DevOps["Cloud / DevOps Engineer"]
        Scripts["Python Automation Suite (Boto3)"]
    end

    subgraph AWS_Cloud["AWS Cloud (us-east-1)"]
        subgraph Security_Identity["Security, Identity & Secrets"]
            IAM["IAM Instance Profile\n• AmazonSSMManagedInstanceCore\n• CloudWatchAgentServerPolicy\n• SecretsManager Read Access"]
            SM["AWS Secrets Manager\n(Cryptographically Generated Credentials)"]
        end

        subgraph EC2_VPC["EC2 Instance (Ubuntu 24.04 LTS Noble)"]
            IMDS["IMDSv2 Enforced\n(HttpTokens=required)"]
            EBS[("Encrypted GP3 Volume\n(KMS Key Protected)")]
            SSM["AWS Systems Manager\n(SSM Agent / Snap)"]
            CWAgent["CloudWatch Agent\n(RAM & Disk Telemetry)"]
            Mongo["MongoDB 8.0 Server\n(Strictly Bound: 127.0.0.1:27017)"]
        end

        subgraph Monitoring_Alerts["Monitoring & Notification Tier"]
            CW["Amazon CloudWatch\n(Metrics, Alarms & Logs)"]
            SNS["Amazon SNS Alert Topic\n(Confirmed Email Endpoint)"]
        end
    end

    DevOps -->|Runs Python Suite| Scripts
    Scripts -->|1. Provisions EC2, SG & EBS| EC2_VPC
    Scripts -->|2. Provisions DB Credentials| SM
    Scripts -->|3. Dispatches install_mongodb.sh via SSM| SSM
    SSM -->|Executes Hardened Bash Script| Mongo
    Mongo -->|Fetches Admin Secret via IAM Role| SM
    CWAgent -->|Streams RAM, Disk & Custom MongoDB Metrics| CW
    CW -->|Triggers Alarm on Threshold Breach| SNS
    SNS -->|Delivers Incident Notification| DevOps
```

---

## Visual Showcase & Live Screenshots

Adding live screenshots of your deployment provides visual verification for technical portfolio reviews:

| Component | Screenshot | Description |
| :--- | :--- | :--- |
| **Terminal Dashboard** | ![Terminal Dashboard](docs/screenshots/01-terminal-dashboard.png) | Real-time CLI performance dashboard displaying CPU, RAM, Disk, and MongoDB service health. |
| **AWS EC2 Console** | ![AWS EC2 Console](docs/screenshots/02-aws-ec2-instance.png) | Provisioned Ubuntu 24.04 LTS instance with `2/2 status checks passed`, encrypted EBS, and tags. |
| **CloudWatch Alarms** | ![CloudWatch Alarms](docs/screenshots/03-aws-cloudwatch-alarms.png) | All 5 automated alarms (CPU, RAM, Disk, Status Check, MongoDB Service) in active `OK` state. |
| **Secrets Manager** | ![AWS Secrets Manager](docs/screenshots/04-aws-secrets-manager.png) | Secure credential storage with auto-generated 32-character database credentials. |
| **VS Code Test Suite** | ![VS Code Tests](docs/screenshots/05-vscode-test-suite.png) | Pytest test runner executing 26 unit and mock tests with 100% pass rate. |
| **SNS Email Alert** | ![SNS Email Alert](docs/screenshots/06-sns-email-confirmation.png) | Amazon SNS subscription confirmation and incident notification delivery. |

> *Tip: Save your screenshots into the `docs/screenshots/` directory using the filenames above to display them automatically.*

---

## Key Features & Security Best Practices

### 1. Zero-Trust Network Architecture
- **Zero Public Database Exposure**: MongoDB port `27017` is blocked from the internet at the AWS Security Group level and bound strictly to `127.0.0.1` in `/etc/mongod.conf`.
- **Restricted SSH Access**: Port `22` ingress is dynamically restricted to the administrator's auto-detected `/32` public IP.
- **SSM Remote Management**: All commands and deployment scripts are executed through **AWS Systems Manager (SSM) Run Command**, eliminating the need for open inbound SSH ports or bastion hosts.

### 2. Secrets Management & Least Privilege
- **No Hardcoded Credentials**: Administrative credentials are generated cryptographically (32 characters with upper, lower, digits, and symbols) and stored in **AWS Secrets Manager**.
- **IAM Instance Profile**: The EC2 instance assumes an IAM role (`EC2-SSM-CloudWatch-Role`) granting least-privilege permissions for SSM, CloudWatch Agent, and Secrets Manager. No static access keys reside on the server.

### 3. Compute & Storage Hardening
- **Ubuntu 24.04 LTS (Noble Numbat)**: Dynamically resolves Canonical's latest official AMI ID from the AWS SSM/EC2 registry.
- **Mandatory IMDSv2**: Enforces `HttpTokens=required` and `HttpPutResponseHopLimit=1` to eliminate Server-Side Request Forgery (SSRF) privilege escalation vectors.
- **EBS Encryption**: Root storage is provisioned as AWS GP3 with KMS encryption enabled (`Encrypted=True`).

### 4. Automated Proactive Alerting
- **Amazon CloudWatch Agent**: Installed and configured to collect memory (`mem_used_percent`) and root volume disk utilization (`disk_used_percent`).
- **Custom Health Metric**: Publishes `MongoDB/Custom: MongoDBServiceStatus` on a 1-minute schedule.
- **Automated Metric Alarms**:
  - `CPUUtilization > 80%` (2 evaluation periods)
  - `mem_used_percent > 80%` (2 evaluation periods)
  - `disk_used_percent > 85%` (1 evaluation period)
  - `StatusCheckFailed >= 1` (Instance or System failure)
  - `MongoDBServiceStatus < 1` (MongoDB process crash or stopped)
- **Amazon SNS Email Delivery**: Alerts are published to a dedicated SNS topic and delivered to confirmed subscriber inboxes.

---

## Repository Structure

```text
aws-ec2-automation/
├── scripts/
│   ├── create_ec2.py          # Provisions hardened EC2 instance with encrypted EBS & IMDSv2
│   ├── install_mongodb.sh     # Hardened bash installer pulling credentials from Secrets Manager
│   ├── deploy_mongodb.py      # SSM Run Command orchestrator for remote deployment & verification
│   ├── setup_monitoring.py    # Installs CloudWatch Agent, creates SNS topic & CloudWatch alarms
│   ├── monitor_server.py      # Real-time terminal health dashboard with anomaly detection
│   ├── cleanup_resources.py   # Teardown script to destroy all resources and prevent AWS costs
│   └── utils.py               # Shared utility module (Boto3 session, config loader, logging)
│
├── config/
│   ├── config.yaml            # Active configuration (Git-ignored)
│   └── config.example.yaml    # Master configuration template
│
├── docs/
│   └── screenshots/           # Live architecture and deployment verification images
│
├── logs/                      # Timestamped audit logs (Git-ignored)
│
├── tests/                     # 26 Unit and mock tests (100% offline testing without AWS cost)
│   ├── conftest.py
│   ├── test_bash_syntax.py
│   ├── test_cleanup_resources.py
│   ├── test_config.py
│   ├── test_create_ec2.py
│   ├── test_deploy_mongodb.py
│   ├── test_monitor_server.py
│   └── test_setup_monitoring.py
│
├── requirements.txt           # Python package dependencies
├── .env.example               # Environment variables template
├── .gitignore                 # Protects keys, credentials, and virtual environments
└── README.md                  # Comprehensive engineering guide
```

---

## Step-by-Step Deployment Guide

### Prerequisites
1. **Python 3.10+** installed on your workstation.
2. **AWS Account & Credentials** configured via `aws configure` or environment variables with permissions for EC2, IAM, SSM, Secrets Manager, CloudWatch, and SNS.

### Step 1: Clone Repository & Install Dependencies
```bash
# Clone the repository
git clone https://github.com/subair-09/aws-ec2-mongodb-automation.git
cd aws-ec2-mongodb-automation

# Create and activate virtual environment
python -m venv venv

# On Windows (PowerShell):
.\venv\Scripts\Activate.ps1
# On Linux / macOS:
source venv/bin/activate

# Install required packages
pip install --upgrade pip
pip install -r requirements.txt
```

### Step 2: Configure Settings
```bash
# Copy example configuration
cp config/config.example.yaml config/config.yaml
```

Edit `config/config.yaml` to specify your target region, instance type, and alert email address:
```yaml
aws:
  region: "us-east-1"
  profile: null

ec2:
  project_name: "mongodb-automation-server"
  environment: "production"
  instance_type: "t3.small"
  storage:
    volume_size_gb: 20
    volume_type: "gp3"
    encrypted: true
  security:
    auto_detect_ip: true
    enable_detailed_monitoring: true
    require_imdsv2: true

mongodb:
  version: "8.0"
  port: 27017
  bind_ip: "127.0.0.1"
  admin_username: "mongoadmin"
  secret_name: "mongodb-admin-credentials"

monitoring:
  interval_seconds: 60
  thresholds:
    cpu_utilization_percent: 80.0
    memory_utilization_percent: 80.0
    disk_utilization_percent: 85.0
    status_check_failed: 1
  sns:
    topic_name: "mongodb-server-alerts"
    email: "your-email@example.com"
```

---

### Step 3: Run Offline Unit & Mock Tests
Verify the complete codebase offline without making live AWS API calls or incurring charges:
```bash
pytest tests/ -v
```

**Test Results:**
```text
collected 26 items

tests/test_bash_syntax.py::test_install_mongodb_script_exists PASSED            [  3%]
tests/test_bash_syntax.py::test_install_mongodb_bash_syntax PASSED              [  7%]
tests/test_cleanup_resources.py::test_cleanup_aws_resources_flow PASSED        [ 11%]
tests/test_config.py::test_load_example_config PASSED                           [ 15%]
tests/test_config.py::test_env_var_overrides PASSED                             [ 19%]
tests/test_config.py::test_generate_secure_password PASSED                      [ 23%]
tests/test_create_ec2.py::test_find_existing_instance_found PASSED             [ 26%]
tests/test_create_ec2.py::test_find_existing_instance_none PASSED              [ 30%]
tests/test_create_ec2.py::test_get_or_create_security_group_existing PASSED   [ 34%]
tests/test_create_ec2.py::test_get_or_create_security_group_creates_with_restricted_ssh PASSED [ 38%]
tests/test_create_ec2.py::test_provision_ec2_duplicate_prevention PASSED       [ 42%]
tests/test_create_ec2.py::test_provision_ec2_launches_with_imdsv2_and_encryption PASSED [ 46%]
tests/test_deploy_mongodb.py::test_wait_for_instance_ready_success PASSED     [ 50%]
tests/test_deploy_mongodb.py::test_wait_for_ssm_online_success PASSED         [ 53%]
tests/test_deploy_mongodb.py::test_execute_remote_command_success PASSED       [ 57%]
tests/test_deploy_mongodb.py::test_deploy_mongodb_orchestration PASSED         [ 61%]
tests/test_monitor_server.py::test_evaluate_anomalies_normal PASSED            [ 65%]
tests/test_monitor_server.py::test_evaluate_anomalies_cpu_breach PASSED        [ 69%]
tests/test_monitor_server.py::test_evaluate_anomalies_memory_breach PASSED     [ 73%]
tests/test_monitor_server.py::test_evaluate_anomalies_disk_breach PASSED       [ 76%]
tests/test_monitor_server.py::test_evaluate_anomalies_mongodb_down PASSED      [ 80%]
tests/test_monitor_server.py::test_evaluate_anomalies_status_check_failed PASSED [ 84%]
tests/test_monitor_server.py::test_dispatch_sns_alert PASSED                   [ 88%]
tests/test_setup_monitoring.py::test_ensure_sns_topic_and_subscription PASSED  [ 92%]
tests/test_setup_monitoring.py::test_setup_cloudwatch_alarms PASSED           [ 96%]
tests/test_setup_monitoring.py::test_setup_monitoring_infrastructure_flow PASSED [100%]

============================= 26 passed in 11.88s =============================
```

---

### Step 4: Validate Provisioning (Dry-Run Mode)
Perform an AWS API DryRun validation to verify parameters without launching resources:
```bash
python scripts/create_ec2.py --dry-run
```

---

### Step 5: Provision Live EC2 Instance
```bash
python scripts/create_ec2.py
```
*Creates the database secret in AWS Secrets Manager, attaches the IAM instance profile, restricts SSH to your IP, and launches the Ubuntu 24.04 instance with IMDSv2 and encrypted GP3 storage.*

---

### Step 6: Deploy & Harden MongoDB Remotely via SSM
```bash
python scripts/deploy_mongodb.py
```
*Waits for 2/2 status checks and SSM Agent online, transmits `install_mongodb.sh` via SSM Run Command, downloads official AWS CLI v2, installs MongoDB 8.0, binds to `127.0.0.1:27017`, and verifies authentication.*

---

### Step 7: Configure CloudWatch Monitoring & SNS Alerts
```bash
python scripts/setup_monitoring.py
```
*Deploys the CloudWatch Agent, schedules the MongoDB health metric pusher, sets up the SNS topic, and establishes all 5 CloudWatch metric alarms.*

> **Important**: Check your email inbox for an email from **AWS Notifications** with the subject `"AWS Notification - Subscription Confirmation"` and click the **Confirm subscription** link.

---

### Step 8: View Real-Time Terminal Performance Dashboard
```bash
# Continuous monitoring mode (polls every 60s)
python scripts/monitor_server.py

# Single-run evaluation mode (ideal for CI/CD pipelines)
python scripts/monitor_server.py --once
```

**Terminal Dashboard:**
```text
======================================================================
   AWS EC2 & MONGODB LIVE PERFORMANCE MONITOR   
======================================================================
Timestamp          : 2026-11-29 12:37:28
Instance ID        : i-065d514a7d0f6b282
Instance State     : running
Public IP          : 54.91.221.225
Private IP         : 172.31.22.128
AWS Region         : us-east-1
----------------------------------------------------------------------
INFRASTRUCTURE & SERVICE HEALTH:
  MongoDB Service  : ACTIVE
  System Status    : ok
  Instance Status  : ok
----------------------------------------------------------------------
RESOURCE UTILIZATION METRICS:
  CPU Utilization  : 3.15% (Alert Threshold: > 80.0%)
  Memory (RAM)     : 19.51% (Alert Threshold: > 80.0%)
  Network In / Out : 77.6 MB / 404.9 KB
----------------------------------------------------------------------
✓ ALL SYSTEMS NORMAL - No metric breaches detected.
======================================================================
```

---

## Teardown & Cleanup (Avoid AWS Charges)

When you are finished testing, cleanly delete all resources to avoid ongoing AWS costs:

```bash
# Interactive cleanup (prompts for confirmation)
python scripts/cleanup_resources.py

# Force cleanup without confirmation prompt
python scripts/cleanup_resources.py --force
```

This automated cleanup performs the following actions:
1. Deletes CloudWatch metric alarms
2. Deletes the Amazon SNS alert topic
3. Terminates the EC2 instance and encrypted EBS volume
4. Deletes the security group
5. Deletes the administrative credentials secret in AWS Secrets Manager

---

## Technical Stack & Compatibility

| Technology | Specification | Purpose |
| :--- | :--- | :--- |
| **Python** | 3.10, 3.11, 3.12, 3.15 | Core Automation Logic & Boto3 SDK |
| **Boto3 / Botocore** | >= 1.34.0 | AWS Cloud Infrastructure Orchestration |
| **MongoDB Community**| 8.0 LTS | Production Database Engine |
| **Ubuntu Server** | 24.04 LTS (Noble Numbat) | Hardened Host Operating System |
| **AWS Systems Manager**| Agent Snap 3.3+ | Zero-Inbound-Port Remote Execution |
| **Amazon CloudWatch** | Agent & Metric Alarms | Real-Time Telemetry & Health Monitoring |
| **Amazon SNS** | Push Notifications | Incident & Alarm Email Alerting |
| **AWS Secrets Manager**| KMS Encrypted | Secure Credential Management |
| **Pytest** | 8.0+ | Automated Unit & Mock Testing |

---

## Author

**Subair Nurudeen**  
*Cloud & DevOps Engineer*  
- GitHub: [@subair-09](https://github.com/subair-09)  
- Email: [nuddywale@gmail.com](mailto:nuddywale@gmail.com)

---

## License

This project is licensed under the MIT License - see the [LICENSE](LICENSE) file for details.

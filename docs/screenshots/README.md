# Project Screenshots

This directory contains live verification screenshots from the production deployment of the AWS EC2 MongoDB Automation project:

1. **`01-terminal-dashboard.png`**:
   - Live CLI performance dashboard running `python scripts/monitor_server.py`, displaying CPU utilization, RAM usage, and real-time MongoDB daemon status.
2. **`02-aws-ec2-instance.png`**:
   - AWS EC2 Management Console showing `mongodb-automation-server` (`i-065d514a7d0f6b282`) running with `3/3 status checks passed` in `us-east-1d`.
3. **`03-aws-cloudwatch-alarms.png`**:
   - AWS CloudWatch Console overview displaying the active CloudWatch alarms (CPU, memory, disk, service status).
4. **`04-ec2-provisioning-terminal.png`**:
   - VS Code terminal log showing end-to-end execution of `python scripts/create_ec2.py`, including automated IAM role setup, Security Group ingress filtering, EBS encryption, and IMDSv2 enforcement.
5. **`05-aws-sns-topic.png`**:
   - AWS Simple Notification Service (SNS) Subscriptions console showing the confirmed email subscriber (`nuddywale@gmail.com`) for topic `mongodb-server-alerts`.
6. **`06-sns-email-confirmation.png`**:
   - Gmail inbox notification from AWS confirming the SNS subscription for automated infrastructure alerts.

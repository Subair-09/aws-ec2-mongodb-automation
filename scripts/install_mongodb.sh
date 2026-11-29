#!/usr/bin/env bash
# ==============================================================================
# Script: install_mongodb.sh
# Description: Automated installation, hardening, and authentication setup
#              for MongoDB Community Server on Ubuntu 24.04 LTS.
# Security: Retrieves credentials securely from AWS Secrets Manager.
#           Binds MongoDB strictly to 127.0.0.1 (localhost).
# ==============================================================================

set -euo pipefail

# ANSI Color Codes for readable logging
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

log_info() {
    echo -e "${BLUE}[INFO] $(date '+%Y-%m-%d %H:%M:%S') - $1${NC}"
}

log_success() {
    echo -e "${GREEN}[SUCCESS] $(date '+%Y-%m-%d %H:%M:%S') - $1${NC}"
}

log_warn() {
    echo -e "${YELLOW}[WARN] $(date '+%Y-%m-%d %H:%M:%S') - $1${NC}"
}

log_error() {
    echo -e "${RED}[ERROR] $(date '+%Y-%m-%d %H:%M:%S') - $1${NC}" >&2
}

# ------------------------------------------------------------------------------
# 1. Validation & Pre-requisites
# ------------------------------------------------------------------------------
if [[ $EUID -ne 0 ]]; then
   log_error "This script must be run as root. Please run with sudo or as root."
   exit 1
fi

export DEBIAN_FRONTEND=noninteractive

# Configuration variables (overridable via environment variables or flags)
MONGODB_VERSION="${MONGODB_VERSION:-7.0}"
AWS_REGION="${AWS_REGION:-us-east-1}"
SECRET_NAME="${SECRET_NAME:-mongodb-admin-credentials}"
MONGODB_PORT="${MONGODB_PORT:-27017}"

# Parse optional command-line arguments: --region, --secret-name, --version
while [[ $# -gt 0 ]]; do
    case "$1" in
        --region)
            AWS_REGION="$2"
            shift 2
            ;;
        --secret-name)
            SECRET_NAME="$2"
            shift 2
            ;;
        --version)
            MONGODB_VERSION="$2"
            shift 2
            ;;
        *)
            log_warn "Unknown parameter: $1"
            shift
            ;;
    esac
done

# Immediately purge any stale or invalid MongoDB repository source files from previous attempts
# BEFORE running any apt-get update
rm -f /etc/apt/sources.list.d/mongodb-org-*.list || true

log_info "Starting MongoDB ${MONGODB_VERSION} automated installation and hardening..."
log_info "Target AWS Region: ${AWS_REGION}"
log_info "Target Secret Name: ${SECRET_NAME}"

# ------------------------------------------------------------------------------
# 2. Install Core System Dependencies
# ------------------------------------------------------------------------------
log_info "Updating package lists and installing prerequisites..."
apt-get update -y -q
apt-get install -y -q \
    curl \
    gnupg \
    wget \
    openssl \
    ca-certificates \
    lsb-release \
    jq \
    unzip

# Install official AWS CLI v2 (Ubuntu 24.04 noble removed ancient awscli v1 from apt)
if ! command -v aws >/dev/null 2>&1; then
    log_info "Installing official AWS CLI v2..."
    curl -fsSL "https://awscli.amazonaws.com/awscli-exe-linux-x86_64.zip" -o "/tmp/awscliv2.zip"
    unzip -q -o /tmp/awscliv2.zip -d /tmp
    /tmp/aws/install --update || /tmp/aws/install
    rm -rf /tmp/awscliv2.zip /tmp/aws
fi

export PATH="/usr/local/bin:$PATH"

# Detect OS codename
OS_CODENAME=$(lsb_release -cs 2>/dev/null || echo "noble")
log_info "Detected Ubuntu codename: ${OS_CODENAME}"

# Auto-adjust for Ubuntu 24.04 (noble): MongoDB officially released 8.0 for noble (7.0 has no noble release file)
if [[ "${OS_CODENAME}" == "noble" && "${MONGODB_VERSION}" == "7.0" ]]; then
    log_warn "MongoDB 7.0 is not published for Ubuntu 24.04 (noble). Automatically upgrading to official supported MongoDB 8.0."
    MONGODB_VERSION="8.0"
fi

# Clean up any stale or invalid repository source files from previous runs
rm -f /etc/apt/sources.list.d/mongodb-org-*.list

# ------------------------------------------------------------------------------
# 3. Retrieve Credentials from AWS Secrets Manager
# ------------------------------------------------------------------------------
log_info "Fetching database admin credentials securely from AWS Secrets Manager..."

ADMIN_USER=""
ADMIN_PASSWORD=""

if aws secretsmanager describe-secret --secret-id "${SECRET_NAME}" --region "${AWS_REGION}" >/dev/null 2>&1; then
    SECRET_JSON=$(aws secretsmanager get-secret-value \
        --secret-id "${SECRET_NAME}" \
        --region "${AWS_REGION}" \
        --query SecretString \
        --output text)
    
    ADMIN_USER=$(echo "${SECRET_JSON}" | jq -r '.username // empty')
    ADMIN_PASSWORD=$(echo "${SECRET_JSON}" | jq -r '.password // empty')
else
    log_warn "Secret '${SECRET_NAME}' not found via AWS CLI. Checking environment variables..."
    ADMIN_USER="${MONGO_ADMIN_USER:-mongoadmin}"
    ADMIN_PASSWORD="${MONGO_ADMIN_PASSWORD:-}"
fi

if [[ -z "${ADMIN_USER}" || -z "${ADMIN_PASSWORD}" ]]; then
    log_error "Could not obtain admin credentials from AWS Secrets Manager or environment."
    exit 1
fi

log_success "Admin credentials successfully obtained (Username: ${ADMIN_USER})."

# ------------------------------------------------------------------------------
# 4. Import MongoDB GPG Key and Configure Repository
# ------------------------------------------------------------------------------
KEYRING_PATH="/usr/share/keyrings/mongodb-server-${MONGODB_VERSION}.gpg"
REPO_LIST_PATH="/etc/apt/sources.list.d/mongodb-org-${MONGODB_VERSION}.list"

log_info "Importing official MongoDB public GPG key..."
curl -fsSL "https://www.mongodb.org/static/pgp/server-${MONGODB_VERSION}.asc" | \
    gpg --dearmor --yes -o "${KEYRING_PATH}"

log_info "Configuring official MongoDB APT repository for ${OS_CODENAME}..."
echo "deb [ arch=amd64,arm64 signed-by=${KEYRING_PATH} ] https://repo.mongodb.org/apt/ubuntu ${OS_CODENAME}/mongodb-org/${MONGODB_VERSION} multiverse" \
    > "${REPO_LIST_PATH}"

log_info "Updating APT repositories..."
apt-get update -y -q

# ------------------------------------------------------------------------------
# 5. Install MongoDB Community Server Packages
# ------------------------------------------------------------------------------
log_info "Installing MongoDB Community Server packages..."
apt-get install -y -q mongodb-org

# Hold packages at current version to prevent accidental breaking upgrades
apt-mark hold mongodb-org mongodb-org-database mongodb-org-server mongodb-org-mongos mongodb-org-tools

log_success "MongoDB packages installed successfully."

# ------------------------------------------------------------------------------
# 6. Hardening & Network Configuration (/etc/mongod.conf)
# ------------------------------------------------------------------------------
log_info "Writing clean, hardened /etc/mongod.conf configuration..."
CONF_FILE="/etc/mongod.conf"

# Backup original configuration
cp "${CONF_FILE}" "${CONF_FILE}.bak.$(date +%Y%m%d%H%M%S)" 2>/dev/null || true

# Write a clean, canonical hardened configuration file
cat <<EOF > "${CONF_FILE}"
# mongod.conf - Hardened Configuration
# Managed by automated DevOps deployment

# Where and how to store data.
storage:
  dbPath: /var/lib/mongodb

# Where to write logging data.
systemLog:
  destination: file
  logAppend: true
  path: /var/log/mongodb/mongod.log

# Network interfaces - strictly bound to localhost to prevent public internet exposure
net:
  port: ${MONGODB_PORT}
  bindIp: 127.0.0.1

# How the process runs
processManagement:
  timeZoneInfo: /usr/share/zoneinfo

# Enforce authentication (Localhost exception active on fresh install)
security:
  authorization: enabled
EOF

chown mongodb:mongodb "${CONF_FILE}" 2>/dev/null || true
chmod 644 "${CONF_FILE}"
chown -R mongodb:mongodb /var/lib/mongodb /var/log/mongodb 2>/dev/null || true

log_success "Hardened /etc/mongod.conf: bindIp=127.0.0.1, port=${MONGODB_PORT}, authorization=enabled."

# ------------------------------------------------------------------------------
# 7. Service Management: Enable and Start Mongod
# ------------------------------------------------------------------------------
log_info "Configuring and restarting systemd service..."
systemctl daemon-reload
systemctl enable mongod
systemctl restart mongod

# Verify service is running
RETRY_COUNT=0
MAX_RETRIES=15
log_info "Waiting for MongoDB daemon to initialize..."

until systemctl is-active --quiet mongod || [[ ${RETRY_COUNT} -eq ${MAX_RETRIES} ]]; do
    sleep 2
    RETRY_COUNT=$((RETRY_COUNT + 1))
done

if ! systemctl is-active --quiet mongod; then
    log_error "MongoDB failed to start. Reviewing systemd journal:"
    journalctl -u mongod --no-pager -n 30
    exit 1
fi

log_success "MongoDB daemon is active and running."

# ------------------------------------------------------------------------------
# 8. Create Admin User (Supports fresh installs via localhost exception & idempotent re-runs)
# ------------------------------------------------------------------------------
log_info "Waiting for MongoDB to accept local connections..."
SOCKET_READY=false
for i in {1..25}; do
    # Check both unauthenticated (initial localhost exception) and authenticated (if re-running)
    if mongosh --host 127.0.0.1 --port "${MONGODB_PORT}" --quiet --eval "db.adminCommand('ping')" >/dev/null 2>&1 || \
       mongosh --host 127.0.0.1 --port "${MONGODB_PORT}" -u "${ADMIN_USER}" -p "${ADMIN_PASSWORD}" --authenticationDatabase admin --quiet --eval "db.adminCommand('ping')" >/dev/null 2>&1; then
        SOCKET_READY=true
        break
    fi
    sleep 2
done

if [[ "${SOCKET_READY}" != "true" ]]; then
    log_error "MongoDB socket ping failed on localhost:${MONGODB_PORT}"
    exit 1
fi

log_info "Configuring Administrative Database User in 'admin' database..."

# Check if admin user is already operational with current credentials
AUTH_OK=$(mongosh --host 127.0.0.1 --port "${MONGODB_PORT}" -u "${ADMIN_USER}" -p "${ADMIN_PASSWORD}" --authenticationDatabase admin --quiet --eval "db.runCommand({ ping: 1 }).ok" 2>/dev/null || echo "0")

if [[ "${AUTH_OK}" == "1" ]]; then
    log_info "User '${ADMIN_USER}' is already operational with valid credentials."
else
    log_info "Creating or updating administrative user '${ADMIN_USER}'..."
    mongosh --host 127.0.0.1 --port "${MONGODB_PORT}" admin --quiet --eval "
        try {
            db.createUser({
                user: '${ADMIN_USER}',
                pwd: '${ADMIN_PASSWORD}',
                roles: [
                    { role: 'userAdminAnyDatabase', db: 'admin' },
                    { role: 'readWriteAnyDatabase', db: 'admin' },
                    { role: 'dbAdminAnyDatabase', db: 'admin' },
                    { role: 'clusterAdmin', db: 'admin' }
                ]
            });
            print('User created successfully');
        } catch (e) {
            try {
                db.changeUserPassword('${ADMIN_USER}', '${ADMIN_PASSWORD}');
                print('User password updated');
            } catch (err) {
                print('Notice: ' + err.message);
            }
        }
    " 2>/dev/null || true
fi
log_success "Administrative database user successfully configured."

# ------------------------------------------------------------------------------
# 9. Verify Authentication
# ------------------------------------------------------------------------------
log_info "Verifying authenticated connection on localhost:${MONGODB_PORT}..."
AUTH_TEST=$(mongosh --host 127.0.0.1 \
    --port "${MONGODB_PORT}" \
    -u "${ADMIN_USER}" \
    -p "${ADMIN_PASSWORD}" \
    --authenticationDatabase admin \
    --quiet \
    --eval "db.runCommand({ ping: 1 }).ok" 2>/dev/null || echo "0")

if [[ "${AUTH_TEST}" == "1" ]]; then
    log_success "Authentication verification succeeded! Ping returned 1."
else
    log_error "Authentication verification failed! Ping output: ${AUTH_TEST}"
    exit 1
fi

# Verify unauthenticated connection is rejected
UNAUTH_TEST=$(mongosh --host 127.0.0.1 \
    --port "${MONGODB_PORT}" \
    --quiet \
    --eval "db.adminCommand({ listDatabases: 1 })" 2>&1 || true)

if echo "${UNAUTH_TEST}" | grep -qi "requires authentication"; then
    log_success "Security check passed: Unauthenticated queries are strictly rejected."
else
    log_warn "Unauthenticated check response: ${UNAUTH_TEST}"
fi

# Clean up sensitive variables from shell environment
unset ADMIN_PASSWORD
unset SECRET_JSON

log_success "=========================================================="
log_success "MongoDB installation and hardening completed successfully!"
log_success "MongoDB Version : ${MONGODB_VERSION}"
log_success "Listen Address  : 127.0.0.1:${MONGODB_PORT} (Localhost ONLY)"
log_success "Auth Enforced   : Enabled"
log_success "Admin User      : ${ADMIN_USER}"
log_success "=========================================================="

#!/usr/bin/env bash
set -euo pipefail

SERVICE_NAME="ansible-dashboard"
SERVICE_FILE="/etc/systemd/system/${SERVICE_NAME}.service"
INSTALL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_FILE="${INSTALL_DIR}/.env"
VENV_DIR="${INSTALL_DIR}/.venv"
ANSIBLE_ROOT="/root/ansible"
INVENTORY_PATH="/etc/ansible/hosts"
GROUP_VARS_PATH="/etc/ansible/group_vars"
SSH_DIR="/root/.ssh"
SSH_KEY="${SSH_DIR}/id_ed25519"
SSH_PUBLIC_KEY="${SSH_KEY}.pub"
KNOWN_HOSTS="${SSH_DIR}/known_hosts"
VAULT_PASSWORD_FILE="/root/.vault_pass"
CREATED_ENV=0

info() {
  printf '[install] %s\n' "$*"
}

fail() {
  printf '[install] FEJL: %s\n' "$*" >&2
  exit 1
}

require_root() {
  if [[ "${EUID}" -ne 0 ]]; then
    fail "kør som root eller med sudo: sudo ./install.sh"
  fi
}

require_ubuntu() {
  [[ -r /etc/os-release ]] || fail "/etc/os-release findes ikke."
  . /etc/os-release
  case "${ID:-}" in
    ubuntu|debian) return ;;
  esac
  case "${ID_LIKE:-}" in
    *ubuntu*|*debian*) return ;;
  esac
  fail "denne installer understøtter Ubuntu/Debian. Fundet: ${PRETTY_NAME:-ukendt}"
}

install_packages() {
  info "installerer systempakker"
  export DEBIAN_FRONTEND=noninteractive
  apt-get update
  apt-get install -y python3 python3-venv python3-pip ansible iputils-ping openssh-client curl
}

env_value() {
  local key="$1"
  local file="$2"
  local line
  while IFS= read -r line || [[ -n "${line}" ]]; do
    [[ -z "${line}" || "${line}" == \#* || "${line}" != *=* ]] && continue
    if [[ "${line%%=*}" == "${key}" ]]; then
      line="${line#*=}"
      line="${line%\"}"
      line="${line#\"}"
      line="${line%\'}"
      line="${line#\'}"
      printf '%s\n' "${line}"
      return
    fi
  done < "${file}"
}

validate_env() {
  [[ -f "${ENV_FILE}" ]] || fail ".env blev ikke oprettet."
  local password secret
  password="$(env_value DASHBOARD_PASSWORD "${ENV_FILE}")"
  secret="$(env_value DASHBOARD_SECRET_KEY "${ENV_FILE}")"
  [[ -n "${password}" && "${password}" != "change-me" ]] || fail "DASHBOARD_PASSWORD mangler i .env."
  [[ -n "${secret}" && "${secret}" != "change-me" ]] || fail "DASHBOARD_SECRET_KEY mangler i .env."
  chmod 600 "${ENV_FILE}"
}

create_env() {
  if [[ -f "${ENV_FILE}" ]]; then
    info "bevarer eksisterende .env"
    validate_env
    return
  fi

  info "opretter ny .env med tilfældige hemmeligheder"
  local password secret vault_password
  password="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
  secret="$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')"
  vault_password="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"

  cat > "${ENV_FILE}" <<EOF
DASHBOARD_HOST=0.0.0.0
DASHBOARD_PORT=5000
DASHBOARD_USERNAME=root
DASHBOARD_PASSWORD=${password}
DASHBOARD_SECRET_KEY=${secret}
ANSIBLE_ROOT=${ANSIBLE_ROOT}
INVENTORY_PATH=${INVENTORY_PATH}
SSH_PUBLIC_KEY_PATH=${SSH_PUBLIC_KEY}
KNOWN_HOSTS_PATH=${KNOWN_HOSTS}
GROUP_VARS_PATH=${GROUP_VARS_PATH}
VAULT_PASSWORD_FILE=${VAULT_PASSWORD_FILE}
SHELL_ENABLED=true
PING_ENABLED=true
PING_INTERVAL_SECONDS=1
PING_TIMEOUT_SECONDS=2
PING_MAX_SESSIONS=3
SCHEDULER_TIMEZONE=Europe/Copenhagen
EOF
  chmod 600 "${ENV_FILE}"
  if [[ ! -s "${VAULT_PASSWORD_FILE}" ]]; then
    umask 077
    printf '%s\n' "${vault_password}" > "${VAULT_PASSWORD_FILE}"
  fi
  CREATED_ENV=1
  validate_env
}

create_paths() {
  info "opretter standardstier"
  mkdir -p "${ANSIBLE_ROOT}" "${GROUP_VARS_PATH}" "${SSH_DIR}" "${INSTALL_DIR}/logs"
  chmod 700 "${SSH_DIR}" "${INSTALL_DIR}/logs"

  if [[ ! -e "${INVENTORY_PATH}" ]]; then
    umask 022
    printf '[all]\n' > "${INVENTORY_PATH}"
  fi
  chmod 644 "${INVENTORY_PATH}"

  if [[ ! -e "${VAULT_PASSWORD_FILE}" || ! -s "${VAULT_PASSWORD_FILE}" ]]; then
    umask 077
    python3 -c 'import secrets; print(secrets.token_urlsafe(32))' > "${VAULT_PASSWORD_FILE}"
  fi
  chmod 600 "${VAULT_PASSWORD_FILE}"

  if [[ ! -f "${SSH_KEY}" ]]; then
    info "genererer ny SSH-nøgle"
    ssh-keygen -q -t ed25519 -N '' -f "${SSH_KEY}" -C "${SERVICE_NAME}@$(hostname)"
  fi
  if [[ ! -f "${SSH_PUBLIC_KEY}" ]]; then
    ssh-keygen -y -f "${SSH_KEY}" </dev/null > "${SSH_PUBLIC_KEY}" || \
      fail "kunne ikke læse ${SSH_KEY}; eksisterende nøgle er måske passphrase-beskyttet."
  fi
  chmod 600 "${SSH_KEY}"
  chmod 644 "${SSH_PUBLIC_KEY}"

  if [[ ! -e "${KNOWN_HOSTS}" ]]; then
    umask 077
    : > "${KNOWN_HOSTS}"
  fi
  chmod 600 "${KNOWN_HOSTS}"
}

install_python_env() {
  info "opretter Python-miljø"
  if [[ ! -x "${VENV_DIR}/bin/python" ]]; then
    python3 -m venv "${VENV_DIR}"
  fi
  "${VENV_DIR}/bin/pip" install --upgrade pip
  "${VENV_DIR}/bin/pip" install -r "${INSTALL_DIR}/requirements.txt"
}

install_service() {
  if ! command -v systemctl >/dev/null 2>&1 || [[ ! -d /run/systemd/system ]]; then
    info "systemd kører ikke; spring service oprettelse over"
    info "start manuelt med: ${VENV_DIR}/bin/python ${INSTALL_DIR}/app.py"
    return 0
  fi

  info "opretter systemd-service ${SERVICE_NAME}"
  cat > "${SERVICE_FILE}" <<EOF
[Unit]
Description=ZL-Ansible Dashboard
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=root
Group=root
WorkingDirectory=${INSTALL_DIR}
Environment=PYTHONUNBUFFERED=1
ExecStart=${VENV_DIR}/bin/python ${INSTALL_DIR}/app.py
Restart=on-failure
RestartSec=5
UMask=0077

[Install]
WantedBy=multi-user.target
EOF

  systemctl daemon-reload
  systemctl enable "${SERVICE_NAME}.service"
  systemctl restart "${SERVICE_NAME}.service"
}

verify_service() {
  if ! command -v systemctl >/dev/null 2>&1 || [[ ! -d /run/systemd/system ]]; then
    return 0
  fi

  local attempt
  for attempt in {1..15}; do
    if systemctl is-active --quiet "${SERVICE_NAME}.service"; then
      break
    fi
    sleep 1
  done
  if ! systemctl is-active --quiet "${SERVICE_NAME}.service"; then
    journalctl -u "${SERVICE_NAME}.service" -n 50 --no-pager || true
    fail "servicen startede ikke. Se logs ovenfor."
  fi

  local port
  port="$(env_value DASHBOARD_PORT "${ENV_FILE}")"
  port="${port:-5000}"
  if command -v curl >/dev/null 2>&1; then
    if ! curl -fsS "http://127.0.0.1:${port}/login" >/dev/null; then
      fail "servicen kører, men /login svarer ikke på port ${port}."
    fi
  fi
}

print_result() {
  local username port ip
  username="$(env_value DASHBOARD_USERNAME "${ENV_FILE}")"
  port="$(env_value DASHBOARD_PORT "${ENV_FILE}")"
  username="${username:-root}"
  port="${port:-5000}"
  ip="$(hostname -I 2>/dev/null | awk '{print $1}')"
  ip="${ip:-SERVER-IP}"

  printf '\n'
  printf 'Dashboard: http://%s:%s\n' "${ip}" "${port}"
  printf 'Brugernavn: %s\n' "${username}"
  if [[ "${CREATED_ENV}" -eq 1 ]]; then
    printf 'Adgangskode: %s\n' "$(env_value DASHBOARD_PASSWORD "${ENV_FILE}")"
    printf 'Adgangskoden vises kun nu. Den er også gemt i %s\n' "${ENV_FILE}"
  else
    printf 'Adgangskode: findes i %s\n' "${ENV_FILE}"
  fi
  printf 'Vault-passwordfil: %s\n' "${VAULT_PASSWORD_FILE}"
  printf 'SSH public key: %s\n' "${SSH_PUBLIC_KEY}"
  printf '\n'
}

require_root
require_ubuntu
install_packages
create_env
create_paths
install_python_env
install_service
verify_service
print_result

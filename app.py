import base64
import fcntl
import getpass
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import posixpath
import pty
import re
import secrets
import select
import shutil
import signal
import socket
import sqlite3
import stat
import struct
import subprocess
import tempfile
import termios
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import paramiko
import yaml
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from flask import (
    Flask,
    Response,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_sock import Sock
from simple_websocket import ConnectionClosed
from werkzeug.exceptions import HTTPException

BASE_DIR = Path(__file__).resolve().parent


def load_env_file(path):
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


load_env_file(BASE_DIR / ".env")

ANSIBLE_ROOT = Path(os.environ.get("ANSIBLE_ROOT", "/root/ansible")).resolve()
DB_PATH = Path(os.environ.get("DASHBOARD_DB", BASE_DIR / "ansible_dashboard.db"))
LOG_DIR = BASE_DIR / "logs"
HOST = os.environ.get("DASHBOARD_HOST", "0.0.0.0")
PORT = int(os.environ.get("DASHBOARD_PORT", "5000"))
DASHBOARD_USERNAME = os.environ.get("DASHBOARD_USERNAME", "root")
DASHBOARD_PASSWORD = os.environ.get("DASHBOARD_PASSWORD", "")
DASHBOARD_SECRET_KEY = os.environ.get("DASHBOARD_SECRET_KEY", "")
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
MAX_OUTPUT_BYTES = 5 * 1024 * 1024
MAX_YAML_BYTES = 1024 * 1024
INVENTORY_PATH = Path(
    os.environ.get("INVENTORY_PATH", "/etc/ansible/hosts")
).resolve()
SSH_PUBLIC_KEY_PATH = Path(
    os.environ.get("SSH_PUBLIC_KEY_PATH", "/root/.ssh/id_ed25519.pub")
).resolve()
KNOWN_HOSTS_PATH = Path(
    os.environ.get("KNOWN_HOSTS_PATH", "/root/.ssh/known_hosts")
).resolve()
GROUP_VARS_PATH = Path(
    os.environ.get("GROUP_VARS_PATH", "/etc/ansible/group_vars")
).resolve()
VAULT_PASSWORD_FILE = Path(
    os.environ.get("VAULT_PASSWORD_FILE", "/root/.vault_pass")
).resolve()
MAX_VAULT_BYTES = 2 * 1024 * 1024
VAULT_MAX_ATTEMPTS = 5
VAULT_WINDOW_SECONDS = 300
GROUP_NAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,63}$")
SHELL_ENABLED = os.environ.get("SHELL_ENABLED", "true").lower() in {
    "1",
    "true",
    "yes",
    "on",
}
SSH_CONNECT_TIMEOUT = 12
PING_ENABLED = os.environ.get("PING_ENABLED", "true").lower() in {
    "1",
    "true",
    "yes",
    "on",
}
try:
    PING_INTERVAL_SECONDS = max(0.2, min(10.0, float(os.environ.get("PING_INTERVAL_SECONDS", "1"))))
except (TypeError, ValueError):
    PING_INTERVAL_SECONDS = 1.0
try:
    PING_TIMEOUT_SECONDS = max(0.2, min(10.0, float(os.environ.get("PING_TIMEOUT_SECONDS", "2"))))
except (TypeError, ValueError):
    PING_TIMEOUT_SECONDS = 2.0
try:
    PING_MAX_SESSIONS = max(1, min(20, int(os.environ.get("PING_MAX_SESSIONS", "3"))))
except (TypeError, ValueError):
    PING_MAX_SESSIONS = 3
PING_SUBNET_NAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9 ._-]{0,63}$")
SCHEDULER_TIMEZONE_NAME = os.environ.get("SCHEDULER_TIMEZONE", "Europe/Copenhagen")
try:
    SCHEDULER_TIMEZONE = ZoneInfo(SCHEDULER_TIMEZONE_NAME)
except Exception:
    SCHEDULER_TIMEZONE_NAME = "UTC"
    SCHEDULER_TIMEZONE = ZoneInfo("UTC")
LOGIN_MAX_ATTEMPTS = 5
LOGIN_WINDOW_SECONDS = 300
SSH_KEY_MAX_ATTEMPTS = 5
DEFAULT_PLAYBOOK_CONTENT = """---
- name: Ny playbook
  hosts: all
  become: true
  tasks: []
"""
VALID_INTERVALS = {"manual", "hourly", "2h", "4h", "6h", "daily", "weekly"}
VALID_DAYS = {"mon", "tue", "wed", "thu", "fri", "sat", "sun"}
TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
INVALID_NAME_RE = re.compile(r"[\\/\x00-\x1f\x7f]")

if HOST not in LOOPBACK_HOSTS and not DASHBOARD_PASSWORD:
    raise SystemExit(
        "DASHBOARD_PASSWORD mangler. Dashboardet nægter at lytte på "
        f"{HOST} uden login. Sæt DASHBOARD_PASSWORD i .env."
    )

if not DASHBOARD_SECRET_KEY:
    raise SystemExit(
        "DASHBOARD_SECRET_KEY mangler. Sæt en lang tilfældig værdi i .env."
    )

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("ansible-dashboard")

app = Flask(__name__)
app.json.sort_keys = False
app.secret_key = DASHBOARD_SECRET_KEY
app.config.update(
    SESSION_COOKIE_NAME="zl_ansible_session",
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=False,
)
sock = Sock(app)

LOG_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH.parent.mkdir(parents=True, exist_ok=True)

_login_attempts = {}
_login_attempts_lock = threading.Lock()
_ssh_key_attempts = {}
_ssh_key_attempts_lock = threading.Lock()
_vault_attempts = {}
_vault_attempts_lock = threading.Lock()
_ping_sessions = {}
_ping_sessions_lock = threading.Lock()


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def safe_next_url(value):
    if not isinstance(value, str) or not value:
        return None
    parsed = urlsplit(value)
    if parsed.scheme or parsed.netloc:
        return None
    if not value.startswith("/") or value.startswith("//"):
        return None
    return value


def csrf_token():
    token = session.get("csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["csrf_token"] = token
    return token


def valid_csrf_token():
    supplied = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token")
    expected = session.get("csrf_token")
    if not supplied or not expected:
        return False
    return hmac.compare_digest(str(supplied), str(expected))


def login_rate_limited(ip_address):
    now = time.monotonic()
    with _login_attempts_lock:
        attempts = [
            attempt
            for attempt in _login_attempts.get(ip_address, [])
            if now - attempt < LOGIN_WINDOW_SECONDS
        ]
        _login_attempts[ip_address] = attempts
        return len(attempts) >= LOGIN_MAX_ATTEMPTS


def record_failed_login(ip_address):
    with _login_attempts_lock:
        _login_attempts.setdefault(ip_address, []).append(time.monotonic())


def clear_failed_logins(ip_address):
    with _login_attempts_lock:
        _login_attempts.pop(ip_address, None)


def credentials_match(username, password):
    return hmac.compare_digest(username, DASHBOARD_USERNAME) and hmac.compare_digest(
        password, DASHBOARD_PASSWORD
    )


@contextmanager
def get_db():
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db():
    with get_db() as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                playbook_path TEXT NOT NULL,
                playbook_name TEXT NOT NULL,
                trigger_type TEXT NOT NULL DEFAULT 'manual',
                status TEXT NOT NULL DEFAULT 'running',
                started_at TEXT NOT NULL,
                finished_at TEXT,
                duration_seconds REAL,
                exit_code INTEGER,
                output TEXT NOT NULL DEFAULT ''
            );

            CREATE INDEX IF NOT EXISTS idx_runs_path_started
                ON runs(playbook_path, id DESC);

            CREATE TABLE IF NOT EXISTS schedules (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                playbook_path TEXT NOT NULL UNIQUE,
                interval_type TEXT NOT NULL,
                time_of_day TEXT,
                day_of_week TEXT,
                enabled INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS ping_subnets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                cidr TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL
            );
            """
        )


def mark_stale_runs():
    with get_db() as conn:
        rows = conn.execute("SELECT id FROM runs WHERE status = 'running'").fetchall()
        for row in rows:
            conn.execute(
                """
                UPDATE runs
                   SET status = 'failed',
                       finished_at = ?,
                       output = output || ?
                 WHERE id = ?
                """,
                (
                    now_iso(),
                    "\n[dashboard] Kørslen blev afbrudt, fordi dashboardet blev genstartet.",
                    row["id"],
                ),
            )
    if rows:
        log.warning("Markerede %s efterladt(e) kørsel(er) som afbrudt.", len(rows))


def validate_name(name, *, playbook=False):
    if not isinstance(name, str):
        raise ValueError("Navnet mangler.")
    name = name.strip()
    if not name or name in {".", ".."}:
        raise ValueError("Navnet må ikke være tomt.")
    if len(name) > 255:
        raise ValueError("Navnet er for langt.")
    if INVALID_NAME_RE.search(name):
        raise ValueError("Navnet må ikke indeholde /, \\ eller kontroltegn.")
    if name.startswith("."):
        raise ValueError("Navne må ikke starte med punktum.")
    if playbook:
        suffix = Path(name).suffix.lower()
        if not suffix:
            name = f"{name}.yml"
        elif suffix not in {".yml", ".yaml"}:
            raise ValueError("Playbooks skal ende med .yml eller .yaml.")
    return name


def checked_path(
    relative_path, *, must_exist=False, must_be_dir=False, must_be_file=False
):
    if not isinstance(relative_path, str):
        raise ValueError("Stien mangler.")
    relative_path = relative_path.strip()
    if "\x00" in relative_path:
        raise ValueError("Stien indeholder ugyldige tegn.")
    raw = Path(relative_path)
    if raw.is_absolute():
        raise ValueError("Stien skal være relativ til /root/ansible.")

    current = ANSIBLE_ROOT
    for part in raw.parts:
        if part in {"", "."}:
            continue
        if part == "..":
            raise ValueError("Stien må ikke indeholde '..'.")
        current = current / part
        if current.is_symlink():
            raise ValueError("Symlinks er ikke tilladte i filhåndteringen.")

    candidate = current.resolve(strict=False)
    try:
        candidate.relative_to(ANSIBLE_ROOT)
    except ValueError as exc:
        raise ValueError("Stien ligger uden for /root/ansible.") from exc

    if must_exist and not candidate.exists():
        raise ValueError("Stien findes ikke.")
    if must_be_dir and not candidate.is_dir():
        raise ValueError("Stien er ikke en mappe.")
    if must_be_file and not candidate.is_file():
        raise ValueError("Stien er ikke en fil.")
    return candidate


def reject_root_path(path):
    if path == ANSIBLE_ROOT:
        raise ValueError("Ansible-roden kan ikke ændres eller slettes.")


def resolve_playbook(relative_path):
    if not isinstance(relative_path, str) or not relative_path.strip():
        raise ValueError("Playbook-sti mangler.")
    candidate = checked_path(relative_path, must_exist=True, must_be_file=True)
    if candidate.suffix.lower() not in {".yml", ".yaml"}:
        raise ValueError("Kun .yml og .yaml playbooks er tilladte.")
    return candidate


def relative_path_for(path):
    return path.relative_to(ANSIBLE_ROOT).as_posix()


def is_playbook_file(path):
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            content = handle.read(MAX_YAML_BYTES + 1)
    except OSError:
        return False
    if len(content) > MAX_YAML_BYTES:
        return True
    try:
        data = yaml.safe_load(content)
    except yaml.YAMLError:
        # Vis filen, så en YAML-fejl kan køres og fejlsøges i terminalen.
        return True
    if not isinstance(data, list):
        return False
    for item in data:
        if isinstance(item, dict) and any(
            key in item
            for key in ("hosts", "import_playbook", "ansible.builtin.import_playbook")
        ):
            return True
    return False


class InventoryConflictError(Exception):
    pass


class UnknownHostKeyError(Exception):
    def __init__(self, fingerprint, key_type):
        super().__init__("Ukendt host key.")
        self.fingerprint = fingerprint
        self.key_type = key_type


class HostKeyMismatchError(Exception):
    def __init__(self, fingerprint):
        super().__init__("Host key stemmer ikke med known_hosts.")
        self.fingerprint = fingerprint


def inventory_command_env():
    env = os.environ.copy()
    env.update(
        {
            "ANSIBLE_FORCE_COLOR": "0",
            "ANSIBLE_NOCOLOR": "1",
            "PYTHONUNBUFFERED": "1",
        }
    )
    return env


def inventory_binary():
    binary = shutil.which("ansible-inventory")
    if not binary:
        raise ValueError("ansible-inventory blev ikke fundet.")
    return binary


def inventory_parse_failed(stderr):
    detail = stderr or ""
    return "No inventory was parsed" in detail or "Unable to parse" in detail


def inventory_snapshot():
    if not INVENTORY_PATH.is_file():
        raise ValueError(f"Inventory-filen findes ikke: {INVENTORY_PATH}")
    try:
        content = INVENTORY_PATH.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"Kunne ikke læse inventory-filen: {exc}") from exc
    if len(content.encode("utf-8")) > MAX_YAML_BYTES:
        raise ValueError("Inventory-filen er for stor.")
    file_stat = INVENTORY_PATH.stat()
    return content, file_stat


def validate_inventory_content(content):
    if not isinstance(content, str):
        raise ValueError("Indholdet mangler.")
    if len(content.encode("utf-8")) > MAX_YAML_BYTES:
        raise ValueError("Inventory-filen er for stor.")
    binary = inventory_binary()
    if not INVENTORY_PATH.parent.is_dir():
        raise ValueError(f"Mappen findes ikke: {INVENTORY_PATH.parent}")
    fd, temp_name = tempfile.mkstemp(
        prefix=".hosts-", suffix=".tmp", dir=str(INVENTORY_PATH.parent)
    )
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        result = subprocess.run(
            [binary, "--list", "-i", temp_name],
            cwd=str(ANSIBLE_ROOT),
            env=inventory_command_env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
        )
        if result.returncode != 0 or inventory_parse_failed(result.stderr):
            detail = (result.stderr or "").strip()
            if len(detail) > 2000:
                detail = detail[-2000:]
            raise ValueError(
                "Inventory-filen kunne ikke valideres af ansible-inventory."
                + (f"\n{detail}" if detail else "")
            )
    except subprocess.TimeoutExpired as exc:
        raise ValueError("Validering af inventory-filen tog for lang tid.") from exc
    finally:
        try:
            os.unlink(temp_name)
        except OSError:
            pass


def save_inventory_content(content, expected_mtime_ns):
    current_content, file_stat = inventory_snapshot()
    del current_content
    expected_mtime_ns = str(expected_mtime_ns or "").strip()
    if not expected_mtime_ns.isdigit():
        raise ValueError("mtime_ns mangler eller er ugyldig.")
    if str(file_stat.st_mtime_ns) != expected_mtime_ns:
        raise InventoryConflictError(
            "Filen er ændret af en anden siden den blev åbnet. Genindlæs og prøv igen."
        )
    validate_inventory_content(content)
    fd, temp_name = tempfile.mkstemp(
        prefix=".hosts-", suffix=".tmp", dir=str(INVENTORY_PATH.parent)
    )
    try:
        os.fchmod(fd, stat.S_IMODE(file_stat.st_mode))
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chown(temp_name, file_stat.st_uid, file_stat.st_gid)
        os.replace(temp_name, INVENTORY_PATH)
    finally:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
    new_stat = INVENTORY_PATH.stat()
    return str(new_stat.st_mtime_ns)


class GroupVarsConflictError(Exception):
    pass


class GroupVarsNotFoundError(Exception):
    pass


class VaultPasswordError(ValueError):
    def __init__(self, message, code="invalid_vault_password"):
        super().__init__(message)
        self.code = code


def validate_group_name(name):
    if not isinstance(name, str):
        raise ValueError("Gruppenavnet mangler.")
    name = name.strip()
    if not name:
        raise ValueError("Gruppenavnet mangler.")
    if not GROUP_NAME_RE.fullmatch(name):
        raise ValueError(
            "Gruppenavnet må kun indeholde bogstaver, tal, punktum, bindestreg og underscore."
        )
    return name


def group_vars_root():
    if GROUP_VARS_PATH.exists() and not GROUP_VARS_PATH.is_dir():
        raise ValueError(f"Stien er ikke en mappe: {GROUP_VARS_PATH}")
    return GROUP_VARS_PATH


def group_directory(group, must_exist=False):
    name = validate_group_name(group)
    root = group_vars_root()
    path = root / name
    if path.is_symlink():
        raise ValueError("Symlinks er ikke tilladt i group_vars.")
    if path.exists():
        if not path.is_dir():
            raise ValueError(f"Gruppen er ikke en mappe: {name}")
        try:
            resolved = path.resolve()
        except OSError as exc:
            raise ValueError(f"Kunne ikke kontrollere gruppen: {exc}") from exc
        if resolved.parent != root:
            raise ValueError("Gruppen ligger uden for group_vars.")
    else:
        resolved = path
    if must_exist and not resolved.is_dir():
        raise GroupVarsNotFoundError(f"Gruppen findes ikke: {name}")
    return resolved


def group_file_path(group, filename, must_exist=False):
    directory = group_directory(group, must_exist=True)
    path = directory / filename
    if path.is_symlink():
        raise ValueError("Symlinks er ikke tilladt i group_vars.")
    if path.exists() and not path.is_file():
        raise ValueError(f"{filename} er ikke en almindelig fil.")
    if must_exist and not path.is_file():
        raise GroupVarsNotFoundError(f"{filename} findes ikke for gruppen.")
    return path


def group_file_metadata(path):
    if path.is_symlink():
        return {"exists": False, "symlink": True}
    if not path.exists():
        return {"exists": False}
    try:
        file_stat = path.stat()
    except OSError:
        return {"exists": False, "unreadable": True}
    if not stat.S_ISREG(file_stat.st_mode):
        return {"exists": False, "invalid": True}
    return {
        "exists": True,
        "size": file_stat.st_size,
        "mtime_ns": str(file_stat.st_mtime_ns),
    }


def vault_file_encrypted(path):
    try:
        with path.open("rb") as handle:
            return handle.read(32).startswith(b"$ANSIBLE_VAULT;")
    except OSError:
        return False


def vault_password_available():
    try:
        return VAULT_PASSWORD_FILE.is_file() and VAULT_PASSWORD_FILE.stat().st_size > 0
    except OSError:
        return False


def group_vars_snapshot():
    root = group_vars_root()
    groups = []
    if root.is_dir():
        try:
            entries = sorted(root.iterdir(), key=lambda item: item.name.lower())
        except OSError as exc:
            raise ValueError(f"Kunne ikke læse group_vars: {exc}") from exc
        for entry in entries:
            if entry.name.startswith(".") or entry.is_symlink():
                continue
            try:
                name = validate_group_name(entry.name)
            except ValueError:
                continue
            if not entry.is_dir():
                continue
            vars_path = entry / "vars.yml"
            vault_path = entry / "vault.yml"
            vault_meta = group_file_metadata(vault_path)
            if vault_meta.get("exists"):
                vault_meta["encrypted"] = vault_file_encrypted(vault_path)
            groups.append(
                {
                    "name": name,
                    "path": str(entry),
                    "vars": group_file_metadata(vars_path),
                    "vault": vault_meta,
                }
            )
    return {
        "root": str(root),
        "root_exists": root.is_dir(),
        "groups": groups,
        "vault_password_file": str(VAULT_PASSWORD_FILE),
        "saved_password_available": vault_password_available(),
        "ansible_vault": shutil.which("ansible-vault"),
        "read_at": now_iso(),
    }


def read_group_text(path):
    try:
        with path.open("rb") as handle:
            raw = handle.read(MAX_YAML_BYTES + 1)
    except OSError as exc:
        raise ValueError(f"Kunne ikke læse {path.name}: {exc}") from exc
    if len(raw) > MAX_YAML_BYTES:
        raise ValueError(f"{path.name} er større end 1 MB.")
    try:
        content = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"{path.name} er ikke gyldig UTF-8.") from exc
    return content, path.stat()


def write_group_file(path, content, mode, expected_mtime_ns=None):
    validate_content(content)
    if path.is_symlink():
        raise ValueError("Symlinks er ikke tilladt i group_vars.")
    current_stat = None
    if path.exists():
        if not path.is_file():
            raise ValueError(f"{path.name} er ikke en almindelig fil.")
        current_stat = path.stat()
        expected = str(expected_mtime_ns or "").strip()
        if not expected.isdigit():
            raise ValueError("mtime_ns mangler eller er ugyldig.")
        if str(current_stat.st_mtime_ns) != expected:
            raise GroupVarsConflictError(
                "Filen er ændret af en anden siden den blev åbnet. Genindlæs og prøv igen."
            )
    elif expected_mtime_ns not in (None, "", 0, "0"):
        raise GroupVarsConflictError("Filen findes ikke længere. Genindlæs og prøv igen.")
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", dir=str(path.parent)
    )
    try:
        os.fchmod(descriptor, mode)
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        if current_stat is not None:
            os.chown(temporary_name, current_stat.st_uid, current_stat.st_gid)
        os.replace(temporary_name, path)
    except Exception:
        try:
            os.unlink(temporary_name)
        except OSError:
            pass
        raise
    return str(path.stat().st_mtime_ns)


def delete_group_directory(group, confirm_name):
    name = validate_group_name(group)
    if not isinstance(confirm_name, str) or confirm_name.strip() != name:
        raise ValueError("Bekræftelsen matcher ikke gruppenavnet.")
    directory = group_directory(name, must_exist=True)
    root = group_vars_root()
    allowed_files = {"vars.yml", "vault.yml"}
    try:
        entries = list(directory.iterdir())
    except OSError as exc:
        raise ValueError(f"Kunne ikke læse gruppen: {exc}") from exc
    blockers = [
        entry.name
        for entry in entries
        if entry.name not in allowed_files or entry.is_symlink() or not entry.is_file()
    ]
    if blockers:
        raise GroupVarsConflictError(
            "Gruppen kan ikke slettes, fordi den indeholder andre filer: "
            + ", ".join(sorted(blockers))
        )
    tombstone = root / f".deleting-{name}-{secrets.token_hex(8)}"
    try:
        os.replace(directory, tombstone)
    except OSError as exc:
        raise ValueError(f"Kunne ikke forberede sletningen: {exc}") from exc
    try:
        current_entries = list(tombstone.iterdir())
    except OSError as exc:
        try:
            os.replace(tombstone, directory)
        except OSError:
            pass
        raise ValueError(f"Kunne ikke kontrollere gruppen: {exc}") from exc
    unexpected = [
        entry.name
        for entry in current_entries
        if entry.name not in allowed_files or entry.is_symlink() or not entry.is_file()
    ]
    if unexpected:
        try:
            os.replace(tombstone, directory)
        except OSError:
            pass
        raise GroupVarsConflictError(
            "Gruppen kan ikke slettes, fordi den indeholder andre filer: "
            + ", ".join(sorted(unexpected))
        )
    try:
        for entry in current_entries:
            entry.unlink()
        tombstone.rmdir()
    except Exception:
        if tombstone.is_dir():
            try:
                os.replace(tombstone, directory)
            except OSError:
                pass
        raise
    return name


def vault_command_env():
    return {
        "PAGER": "cat",
        "ANSIBLE_FORCE_COLOR": "0",
        "ANSIBLE_NOCOLOR": "1",
        "PYTHONUNBUFFERED": "1",
    }


@contextmanager
def vault_config_env():
    descriptor, config_name = tempfile.mkstemp(
        prefix=".ansible-vault-", suffix=".cfg"
    )
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write("[defaults]\n")
        env = os.environ.copy()
        env.update(vault_command_env())
        for key in (
            "ANSIBLE_VAULT_PASSWORD_FILE",
            "ANSIBLE_VAULT_IDENTITY",
            "ANSIBLE_VAULT_IDENTITY_LIST",
        ):
            env.pop(key, None)
        env["ANSIBLE_CONFIG"] = config_name
        yield env
    finally:
        try:
            os.unlink(config_name)
        except OSError:
            pass


@contextmanager
def vault_password_context(payload):
    use_saved = payload.get("use_saved_password") is True
    if use_saved:
        if not vault_password_available():
            raise VaultPasswordError(
                f"Den gemte vault-nøglefil findes ikke eller er tom: {VAULT_PASSWORD_FILE}",
                "saved_password_missing",
            )
        yield str(VAULT_PASSWORD_FILE), "saved"
        return
    password = payload.get("password")
    if not isinstance(password, str) or not password:
        raise VaultPasswordError(
            "Vault-adgangskode eller gemt nøglefil mangler.",
            "vault_password_required",
        )
    if len(password) > 4096:
        raise VaultPasswordError(
            "Vault-adgangskoden er for lang.", "vault_password_invalid"
        )
    if any(character in password for character in ("\n", "\r", "\x00")):
        raise VaultPasswordError(
            "Vault-adgangskoden må ikke indeholde linjeskift.",
            "vault_password_invalid",
        )
    descriptor, password_name = tempfile.mkstemp(
        prefix=".vault-pass-", suffix=".tmp"
    )
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(password)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        yield password_name, "manual"
    finally:
        try:
            os.unlink(password_name)
        except OSError:
            pass


def ansible_vault_binary():
    binary = shutil.which("ansible-vault")
    if not binary:
        raise ValueError("ansible-vault blev ikke fundet.")
    return binary


def vault_auth_failed(stderr):
    detail = (stderr or "").lower()
    return any(
        marker in detail
        for marker in (
            "decryption failed",
            "no vault secrets",
            "invalid vault password",
            "hmac",
        )
    )


def run_ansible_vault(args, password_file, input_text=None, timeout=30):
    binary = ansible_vault_binary()
    command = [binary, *args, "--vault-password-file", str(password_file)]
    try:
        with vault_config_env() as env:
            result = subprocess.run(
                command,
                cwd=str(BASE_DIR),
                env=env,
                input=input_text,
                stdin=subprocess.DEVNULL if input_text is None else None,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
            )
    except subprocess.TimeoutExpired as exc:
        raise ValueError("ansible-vault tog for lang tid.") from exc
    detail = (result.stderr or "").strip()
    if len(detail) > 2000:
        detail = detail[-2000:]
    return result, detail


def vault_view_content(path, password_file):
    if not vault_file_encrypted(path):
        raise ValueError("vault.yml er ikke krypteret med ansible-vault.")
    result, detail = run_ansible_vault(["view", str(path)], password_file)
    if result.returncode != 0:
        if vault_auth_failed(detail):
            raise VaultPasswordError(
                "Vault-adgangskoden kunne ikke dekryptere vault.yml."
            )
        raise ValueError(
            "Kunne ikke låse vault.yml op." + (f"\n{detail}" if detail else "")
        )
    if len(result.stdout.encode("utf-8")) > MAX_YAML_BYTES:
        raise ValueError("Den dekrypterede vault.yml er større end 1 MB.")
    return result.stdout


def vault_encrypt_content(content, password_file):
    validate_content(content)
    result, detail = run_ansible_vault(
        ["encrypt", "--output", "-"], password_file, input_text=content
    )
    if result.returncode != 0:
        raise ValueError(
            "Kunne ikke kryptere vault.yml." + (f"\n{detail}" if detail else "")
        )
    encrypted = result.stdout
    if not encrypted.startswith("$ANSIBLE_VAULT;"):
        raise ValueError("ansible-vault returnerede ikke krypteret indhold.")
    if len(encrypted.encode("utf-8")) > MAX_VAULT_BYTES:
        raise ValueError("Den krypterede vault.yml er for stor.")
    return encrypted


def vault_rate_limited(ip_address):
    now = time.monotonic()
    with _vault_attempts_lock:
        attempts = [
            attempt
            for attempt in _vault_attempts.get(ip_address, [])
            if now - attempt < VAULT_WINDOW_SECONDS
        ]
        _vault_attempts[ip_address] = attempts
        return len(attempts) >= VAULT_MAX_ATTEMPTS


def record_vault_attempt(ip_address):
    with _vault_attempts_lock:
        _vault_attempts.setdefault(ip_address, []).append(time.monotonic())


def clear_vault_attempts(ip_address):
    with _vault_attempts_lock:
        _vault_attempts.pop(ip_address, None)


def _safe_inventory_host(name, hostvars):
    if not isinstance(name, str) or not name.strip():
        return None
    values = hostvars if isinstance(hostvars, dict) else {}
    user = values.get("ansible_user") or values.get("ansible_ssh_user") or "root"
    address = values.get("ansible_host") or name
    port = values.get("ansible_port") or values.get("ansible_ssh_port") or 22
    try:
        port = int(port)
    except (TypeError, ValueError):
        port = 22
    if not 1 <= port <= 65535:
        port = 22
    return {
        "name": name.strip(),
        "address": str(address).strip(),
        "user": str(user).strip() or "root",
        "port": port,
    }


def inventory_hosts():
    if not INVENTORY_PATH.is_file():
        raise ValueError(f"Inventory-filen findes ikke: {INVENTORY_PATH}")
    binary = inventory_binary()
    try:
        result = subprocess.run(
            [binary, "--list", "-i", str(INVENTORY_PATH)],
            cwd=str(ANSIBLE_ROOT),
            env=inventory_command_env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError("Indlæsning af inventory tog for lang tid.") from exc
    if result.returncode != 0 or inventory_parse_failed(result.stderr):
        detail = (result.stderr or "").strip()
        if len(detail) > 2000:
            detail = detail[-2000:]
        raise ValueError(
            "Inventory-filen kunne ikke læses."
            + (f"\n{detail}" if detail else "")
        )
    try:
        data = json.loads(result.stdout or "{}")
    except json.JSONDecodeError as exc:
        raise ValueError("ansible-inventory returnerede ugyldig JSON.") from exc
    hostvars = data.get("_meta", {}).get("hostvars", {})
    hosts = {}
    for group_name, group in data.items():
        if group_name.startswith("_") or not isinstance(group, dict):
            continue
        for name in group.get("hosts", []) or []:
            info = _safe_inventory_host(name, hostvars.get(name, {}))
            if info:
                hosts[info["name"]] = info
    for name, values in hostvars.items():
        info = _safe_inventory_host(name, values)
        if info:
            hosts[info["name"]] = info
    return sorted(hosts.values(), key=lambda item: item["name"].lower())


def find_inventory_host(name):
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Vælg en host fra inventory.")
    name = name.strip()
    for host in inventory_hosts():
        if host["name"] == name:
            return host
    raise ValueError("Host'en findes ikke i inventory.")


def normalize_ping_subnet(value):
    text = str(value or "").strip()
    if not text:
        raise ValueError("Angiv et subnet.")
    if text.endswith(("x", "X", "*")):
        prefix = text[:-1]
        if not prefix.endswith("."):
            raise ValueError("Brug formen 192.168.110.x.")
        text = prefix + "0/24"
    elif text.endswith("."):
        text += "0/24"
    try:
        network = ipaddress.ip_network(text, strict=False)
    except ValueError as exc:
        raise ValueError("Subnettet er ikke en gyldig IPv4-adresse.") from exc
    if network.version != 4 or network.prefixlen != 24:
        raise ValueError("Kun IPv4 /24-subnets understøttes.")
    return str(network)


def ping_subnet_label(cidr):
    network = ipaddress.ip_network(cidr)
    octets = str(network.network_address).split(".")
    return f"{octets[0]}.{octets[1]}.{octets[2]}.x"


def ping_target_from_input(subnet_cidr, host):
    text = str(host or "").strip()
    if not text:
        raise ValueError("Angiv en IP-adresse eller et hostnummer.")
    if "." in text:
        try:
            return str(ipaddress.IPv4Address(text))
        except ipaddress.AddressValueError as exc:
            raise ValueError("IP-adressen er ikke gyldig.") from exc
    if not subnet_cidr:
        raise ValueError("Vælg et subnet eller skriv en fuld IP-adresse.")
    if not text.isdigit():
        raise ValueError("Hostnummeret skal være et tal mellem 1 og 254.")
    number = int(text)
    if not 1 <= number <= 254:
        raise ValueError("Hostnummeret skal være mellem 1 og 254.")
    network = ipaddress.ip_network(subnet_cidr)
    if network.version != 4 or network.prefixlen != 24:
        raise ValueError("Det gemte subnet skal være et IPv4 /24-subnet.")
    return str(ipaddress.IPv4Address(int(network.network_address) + number))


def ping_binary():
    binary = shutil.which("ping")
    if not binary:
        raise ValueError("ping-kommandoen blev ikke fundet. Installér iputils-ping.")
    return binary


def ping_subnet_dict(row):
    return {
        "id": row["id"],
        "name": row["name"],
        "cidr": row["cidr"],
        "label": ping_subnet_label(row["cidr"]),
        "created_at": row["created_at"],
    }


def register_ping_session(client_key):
    with _ping_sessions_lock:
        count = _ping_sessions.get(client_key, 0)
        if count >= PING_MAX_SESSIONS:
            raise ValueError("For mange samtidige ping-sessioner.")
        _ping_sessions[client_key] = count + 1


def unregister_ping_session(client_key):
    with _ping_sessions_lock:
        count = _ping_sessions.get(client_key, 0)
        if count <= 1:
            _ping_sessions.pop(client_key, None)
        elif count > 1:
            _ping_sessions[client_key] = count - 1


def terminate_ping_process(proc):
    if proc is None or proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except OSError:
        pass
    try:
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            pass


def parse_ping_reply(line, stats):
    match = re.search(r"icmp_seq=\d+.*?time=([\d.]+) ms", line)
    if not match:
        return False
    value = float(match.group(1))
    stats["received"] += 1
    stats["last_ms"] = round(value, 3)
    total = stats["avg_ms"] * (stats["received"] - 1) + value
    stats["avg_ms"] = round(total / stats["received"], 3)
    return True


def read_public_keys():
    if not SSH_PUBLIC_KEY_PATH.is_file():
        raise ValueError(f"Den offentlige SSH-nøgle findes ikke: {SSH_PUBLIC_KEY_PATH}")
    try:
        raw = SSH_PUBLIC_KEY_PATH.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"Kunne ikke læse SSH-nøglen: {exc}") from exc
    lines = [
        line.strip()
        for line in raw.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    if not lines:
        raise ValueError("SSH-nøglefilen er tom.")
    for line in lines:
        if len(line) > 8192 or not re.match(
            r"^(ssh-|ecdsa-|sk-ssh-|sk-ecdsa-)", line
        ):
            raise ValueError("SSH-nøglefilen indeholder en ugyldig nøgle.")
    return lines


def public_key_fingerprint(public_key):
    try:
        blob = paramiko.PublicBlob.from_string(public_key)
    except (ValueError, paramiko.SSHException) as exc:
        raise ValueError("Kunne ikke læse den offentlige SSH-nøgle.") from exc
    digest = base64.b64encode(hashlib.sha256(blob.key_blob).digest()).decode("ascii")
    return "SHA256:" + digest.rstrip("=")


def remote_host_key_fingerprint(host_key):
    digest = base64.b64encode(hashlib.sha256(host_key.asbytes()).digest()).decode("ascii")
    return "SHA256:" + digest.rstrip("=")


def get_remote_host_key(host, port):
    sock = None
    transport = None
    try:
        sock = socket.create_connection((host, port), timeout=SSH_CONNECT_TIMEOUT)
        transport = paramiko.Transport(sock)
        transport.banner_timeout = SSH_CONNECT_TIMEOUT
        transport.handshake_timeout = SSH_CONNECT_TIMEOUT
        transport.start_client(timeout=SSH_CONNECT_TIMEOUT)
        return transport.get_remote_server_key()
    except (OSError, paramiko.SSHException) as exc:
        raise ValueError(f"Kunne ikke hente host key fra {host}:{port}: {exc}") from exc
    finally:
        if transport is not None:
            transport.close()
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass


def load_known_host_keys():
    keys = paramiko.HostKeys()
    for path in (
        Path("/etc/ssh/ssh_known_hosts"),
        Path("/etc/ssh/ssh_known_hosts2"),
        KNOWN_HOSTS_PATH,
    ):
        if not path.is_file():
            continue
        try:
            keys.load(str(path))
        except (OSError, paramiko.SSHException):
            log.warning("Kunne ikke læse known_hosts-filen %s", path)
    return keys


def known_host_entry(host, port):
    return host if port == 22 else f"[{host}]:{port}"


def known_host_keys_for(host, port):
    keys = load_known_host_keys()
    result = []
    for name in (known_host_entry(host, port), host):
        entry = keys.lookup(name)
        if not entry:
            continue
        values = entry.values() if hasattr(entry, "values") else [entry]
        for key in values:
            if key not in result:
                result.append(key)
    return result


def save_known_host(host, port, host_key):
    KNOWN_HOSTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(KNOWN_HOSTS_PATH.parent, 0o700)
    except OSError:
        pass
    line = (
        f"{known_host_entry(host, port)} {host_key.get_name()} "
        f"{host_key.get_base64()}\n"
    )
    with KNOWN_HOSTS_PATH.open("a", encoding="utf-8") as handle:
        handle.write(line)
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(KNOWN_HOSTS_PATH, 0o600)


def validate_ssh_target(host, port, username):
    if not isinstance(host, str):
        raise ValueError("Host mangler.")
    host = host.strip().strip("[]")
    if not host or len(host) > 255:
        raise ValueError("Host er ugyldig.")
    if host.startswith("-") or not re.fullmatch(r"[A-Za-z0-9._:%-]+", host):
        raise ValueError("Host indeholder ugyldige tegn.")
    try:
        port = int(port)
    except (TypeError, ValueError) as exc:
        raise ValueError("Port er ugyldig.") from exc
    if not 1 <= port <= 65535:
        raise ValueError("Port skal være mellem 1 og 65535.")
    if not isinstance(username, str):
        raise ValueError("Brugernavn mangler.")
    username = username.strip()
    if not username or len(username) > 64:
        raise ValueError("Brugernavn er ugyldigt.")
    if username.startswith("-") or not re.fullmatch(r"[A-Za-z0-9._-]+", username):
        raise ValueError("Brugernavn indeholder ugyldige tegn.")
    return host, port, username


def ssh_key_rate_limited(ip_address):
    now = time.monotonic()
    with _ssh_key_attempts_lock:
        attempts = [
            attempt
            for attempt in _ssh_key_attempts.get(ip_address, [])
            if now - attempt < LOGIN_WINDOW_SECONDS
        ]
        _ssh_key_attempts[ip_address] = attempts
        return len(attempts) >= SSH_KEY_MAX_ATTEMPTS


def record_ssh_key_attempt(ip_address):
    with _ssh_key_attempts_lock:
        _ssh_key_attempts.setdefault(ip_address, []).append(time.monotonic())


def clear_ssh_key_attempts(ip_address):
    with _ssh_key_attempts_lock:
        _ssh_key_attempts.pop(ip_address, None)


def install_public_keys(host, port, username, password, trust_host):
    public_keys = read_public_keys()
    server_key = get_remote_host_key(host, port)
    fingerprint = remote_host_key_fingerprint(server_key)
    known_keys = known_host_keys_for(host, port)
    same_type_keys = [
        key for key in known_keys if key.get_name() == server_key.get_name()
    ]
    if same_type_keys:
        if not any(key.asbytes() == server_key.asbytes() for key in same_type_keys):
            raise HostKeyMismatchError(fingerprint)
    elif not trust_host:
        raise UnknownHostKeyError(fingerprint, server_key.get_name())
    else:
        save_known_host(host, port, server_key)

    client = paramiko.SSHClient()
    client.load_system_host_keys()
    if KNOWN_HOSTS_PATH.is_file():
        client.load_host_keys(str(KNOWN_HOSTS_PATH))
    client.set_missing_host_key_policy(paramiko.RejectPolicy())
    sftp = None
    try:
        try:
            client.connect(
                hostname=host,
                port=port,
                username=username,
                password=password,
                timeout=SSH_CONNECT_TIMEOUT,
                auth_timeout=SSH_CONNECT_TIMEOUT,
                banner_timeout=SSH_CONNECT_TIMEOUT,
                allow_agent=False,
                look_for_keys=False,
            )
        except paramiko.AuthenticationException as exc:
            raise ValueError("Adgangskoden blev afvist af serveren.") from exc
        except paramiko.BadHostKeyException as exc:
            raise HostKeyMismatchError(
                remote_host_key_fingerprint(exc.key)
            ) from exc
        except paramiko.SSHException as exc:
            raise ValueError(f"SSH-forbindelsen fejlede: {exc}") from exc

        sftp = client.open_sftp()
        try:
            home = sftp.normalize(".")
        except OSError:
            home = ""
        if not home or home == ".":
            try:
                _, stdout, _ = client.exec_command('printf %s "$HOME"')
                home = stdout.read().decode("utf-8", "replace").strip()
            except Exception:
                home = ""
        if not home.startswith("/"):
            raise ValueError("Kunne ikke finde hjemmemappen på serveren.")

        ssh_dir = posixpath.join(home, ".ssh")
        try:
            dir_stat = sftp.stat(ssh_dir)
        except OSError:
            sftp.mkdir(ssh_dir, 0o700)
            dir_stat = sftp.stat(ssh_dir)
        if not stat.S_ISDIR(dir_stat.st_mode):
            raise ValueError(f"{ssh_dir} er ikke en mappe.")
        sftp.chmod(ssh_dir, 0o700)

        authorized_keys_path = posixpath.join(ssh_dir, "authorized_keys")
        try:
            with sftp.open(authorized_keys_path, "r") as handle:
                existing = handle.read().decode("utf-8", "replace")
        except OSError:
            existing = ""
        existing_lines = [
            line.strip() for line in existing.splitlines() if line.strip()
        ]
        added = 0
        new_content = existing
        for key in public_keys:
            if key in existing_lines:
                continue
            if new_content and not new_content.endswith("\n"):
                new_content += "\n"
            new_content += key + "\n"
            existing_lines.append(key)
            added += 1
        if added:
            temp_path = posixpath.join(
                ssh_dir, f".authorized_keys.tmp.{secrets.token_hex(8)}"
            )
            try:
                with sftp.open(temp_path, "w") as handle:
                    handle.write(new_content.encode("utf-8"))
                sftp.chmod(temp_path, 0o600)
                try:
                    sftp.posix_rename(temp_path, authorized_keys_path)
                except (OSError, AttributeError):
                    try:
                        sftp.remove(authorized_keys_path)
                    except OSError:
                        pass
                    sftp.rename(temp_path, authorized_keys_path)
            finally:
                try:
                    sftp.remove(temp_path)
                except OSError:
                    pass
            sftp.chmod(authorized_keys_path, 0o600)
        return {
            "added": added,
            "already_present": len(public_keys) - added,
            "path": authorized_keys_path,
            "key_fingerprint": public_key_fingerprint(public_keys[0]),
            "host_fingerprint": fingerprint,
        }
    finally:
        if sftp is not None:
            sftp.close()
        client.close()


def validate_shell_size(value, default, minimum, maximum):
    try:
        value = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, value))


def local_shell_binary():
    candidates = [os.environ.get("SHELL"), "/bin/bash", shutil.which("bash"), "/bin/sh"]
    for candidate in candidates:
        if not candidate:
            continue
        path = Path(candidate)
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    raise ValueError("Der blev ikke fundet en lokal shell.")


def local_shell_cwd():
    if ANSIBLE_ROOT.is_dir():
        return ANSIBLE_ROOT
    return Path.home()


def start_shell_session(cols, rows):
    shell = local_shell_binary()
    if shell.endswith("bash"):
        command = [shell, "-l", "-i"]
    else:
        command = [shell, "-i"]
    env = os.environ.copy()
    env.update({"TERM": "xterm-256color", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"})
    master_fd, slave_fd = pty.openpty()
    try:
        fcntl.ioctl(
            slave_fd,
            termios.TIOCSWINSZ,
            struct.pack("HHHH", rows, cols, 0, 0),
        )
        proc = subprocess.Popen(
            command,
            stdin=slave_fd,
            stdout=slave_fd,
            stderr=slave_fd,
            close_fds=True,
            start_new_session=True,
            cwd=str(local_shell_cwd()),
            env=env,
        )
    except Exception:
        os.close(master_fd)
        os.close(slave_fd)
        raise
    os.close(slave_fd)
    os.set_blocking(master_fd, False)
    return proc, master_fd


def close_shell_session(proc, master_fd):
    try:
        os.close(master_fd)
    except OSError:
        pass
    if proc is None or proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except OSError:
        pass
    try:
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            pass


def scan_tree():
    if not ANSIBLE_ROOT.is_dir():
        return []

    def walk(directory):
        try:
            entries = sorted(
                directory.iterdir(),
                key=lambda item: (not item.is_dir(), item.name.lower()),
            )
        except OSError:
            return []

        result = []
        for entry in entries:
            if entry.name.startswith("."):
                continue
            try:
                if entry.is_symlink():
                    continue
            except OSError:
                continue

            if entry.is_dir():
                result.append(
                    {
                        "type": "dir",
                        "name": entry.name,
                        "path": relative_path_for(entry),
                        "children": walk(entry),
                    }
                )
            elif entry.is_file() and entry.suffix.lower() in {".yml", ".yaml"}:
                result.append(
                    {
                        "type": "playbook",
                        "name": entry.name,
                        "path": relative_path_for(entry),
                        "is_playbook": is_playbook_file(entry),
                    }
                )
        return result

    return walk(ANSIBLE_ROOT)


def run_to_dict(row, include_output=False):
    if row is None:
        return None
    data = {key: row[key] for key in row.keys() if include_output or key != "output"}
    if include_output:
        data["output"] = row["output"] or ""
    return data


def latest_run_for(relative_path):
    with get_db() as conn:
        return conn.execute(
            "SELECT * FROM runs WHERE playbook_path = ? ORDER BY id DESC LIMIT 1",
            (relative_path,),
        ).fetchone()


def schedule_to_dict(row):
    if row is None:
        return None
    data = {
        "id": row["id"],
        "playbook_path": row["playbook_path"],
        "interval_type": row["interval_type"],
        "time_of_day": row["time_of_day"],
        "day_of_week": row["day_of_week"],
        "timezone": SCHEDULER_TIMEZONE_NAME,
        "enabled": bool(row["enabled"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "next_run": None,
    }
    if data["enabled"] and data["interval_type"] != "manual":
        data["next_run"] = next_run_for_schedule(row["id"])
    return data


def next_run_for_schedule(schedule_id):
    try:
        job = scheduler.get_job(f"schedule:{schedule_id}")
        if job and job.next_run_time:
            return job.next_run_time.isoformat(timespec="seconds")
    except Exception:
        return None
    return None


def schedule_for_path(relative_path):
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM schedules WHERE playbook_path = ?",
            (relative_path,),
        ).fetchone()
    return schedule_to_dict(row)


def remap_relative_path(path, old_path, new_path):
    if path == old_path:
        return new_path
    prefix = old_path.rstrip("/") + "/"
    if path.startswith(prefix):
        return new_path.rstrip("/") + "/" + path[len(prefix) :]
    return None


def update_paths_after_move(old_path, new_path):
    with get_db() as conn:
        schedules = conn.execute(
            "SELECT id, playbook_path FROM schedules"
        ).fetchall()
        for row in schedules:
            remapped = remap_relative_path(row["playbook_path"], old_path, new_path)
            if remapped is None:
                continue
            conn.execute(
                "UPDATE schedules SET playbook_path = ?, updated_at = ? WHERE id = ?",
                (remapped, now_iso(), row["id"]),
            )

        runs = conn.execute(
            "SELECT id, playbook_path, playbook_name FROM runs"
        ).fetchall()
        for row in runs:
            remapped = remap_relative_path(row["playbook_path"], old_path, new_path)
            if remapped is None:
                continue
            playbook_name = (
                Path(remapped).name
                if row["playbook_path"] == old_path
                else row["playbook_name"]
            )
            conn.execute(
                "UPDATE runs SET playbook_path = ?, playbook_name = ? WHERE id = ?",
                (remapped, playbook_name, row["id"]),
            )
    reload_schedules()


def remove_schedules_under(relative_path):
    prefix = relative_path.rstrip("/") + "/"
    with get_db() as conn:
        rows = conn.execute("SELECT id, playbook_path FROM schedules").fetchall()
        for row in rows:
            if row["playbook_path"] == relative_path or row["playbook_path"].startswith(
                prefix
            ):
                conn.execute("DELETE FROM schedules WHERE id = ?", (row["id"],))
    reload_schedules()


def build_trigger(interval_type, time_of_day=None, day_of_week=None):
    if interval_type == "hourly":
        return CronTrigger(minute=0, timezone=SCHEDULER_TIMEZONE)
    if interval_type in {"2h", "4h", "6h"}:
        step = int(interval_type[:-1])
        return CronTrigger(hour=f"*/{step}", minute=0, timezone=SCHEDULER_TIMEZONE)
    if interval_type == "daily":
        match = TIME_RE.match(time_of_day or "")
        if not match:
            raise ValueError("Daglig skemalægning kræver et gyldigt tidspunkt (HH:MM).")
        return CronTrigger(
            hour=int(match.group(1)),
            minute=int(match.group(2)),
            timezone=SCHEDULER_TIMEZONE,
        )
    if interval_type == "weekly":
        match = TIME_RE.match(time_of_day or "")
        if not match:
            raise ValueError("Ugentlig skemalægning kræver et gyldigt tidspunkt (HH:MM).")
        if day_of_week not in VALID_DAYS:
            raise ValueError("Ugentlig skemalægning kræver en gyldig ugedag.")
        return CronTrigger(
            day_of_week=day_of_week,
            hour=int(match.group(1)),
            minute=int(match.group(2)),
            timezone=SCHEDULER_TIMEZONE,
        )
    raise ValueError("Ukendt skemalægningstype.")


def reload_schedules():
    if not scheduler.running:
        return
    scheduler.remove_all_jobs()
    with get_db() as conn:
        rows = conn.execute("SELECT * FROM schedules ORDER BY id").fetchall()
    for row in rows:
        if not row["enabled"] or row["interval_type"] == "manual":
            continue
        try:
            resolve_playbook(row["playbook_path"])
            trigger = build_trigger(
                row["interval_type"], row["time_of_day"], row["day_of_week"]
            )
            scheduler.add_job(
                scheduled_run,
                trigger=trigger,
                args=[row["playbook_path"]],
                id=f"schedule:{row['id']}",
                replace_existing=True,
                coalesce=True,
                max_instances=1,
                misfire_grace_time=300,
            )
        except ValueError:
            log.warning(
                "Springer skemalægning %s over; playbook findes ikke: %s",
                row["id"],
                row["playbook_path"],
            )
        except Exception:
            log.exception("Kunne ikke indlæse skemalægning %s", row["id"])


scheduler = BackgroundScheduler(daemon=True, timezone=SCHEDULER_TIMEZONE)
_scheduler_lock = threading.Lock()
_scheduler_started = False


def start_scheduler():
    global _scheduler_started
    with _scheduler_lock:
        if _scheduler_started:
            return
        if not scheduler.running:
            scheduler.start()
        _scheduler_started = True
        reload_schedules()
        log.info("APScheduler startet.")


def scheduled_run(relative_path):
    try:
        run_id = manager.start_run(relative_path, trigger="schedule")
        log.info("Skemalagt kørsel %s startet for %s", run_id, relative_path)
    except AlreadyRunningError:
        log.warning("Springer skemalagt kørsel over; %s kører allerede.", relative_path)
    except Exception:
        log.exception("Skemalagt kørsel fejlede for %s", relative_path)


class AlreadyRunningError(Exception):
    pass


class RunState:
    def __init__(self, run_id, relative_path, trigger, started_at, command):
        self.run_id = run_id
        self.relative_path = relative_path
        self.trigger = trigger
        self.started_at = started_at
        self.started_monotonic = time.monotonic()
        self.proc = None
        self.reader_threads = []
        self.lines = []
        self.output_bytes = 0
        self.truncated = False
        self.status = "running"
        self.exit_code = None
        self.finished_at = None
        self.duration = None
        self.stop_requested = False
        self.finished = threading.Event()
        self.lock = threading.Lock()
        self.log_lock = threading.Lock()
        self.log_path = LOG_DIR / f"run_{run_id}.log"
        self.log_handle = self.log_path.open("w", encoding="utf-8", buffering=1)
        self.log_handle.write(
            f"=== ZL-Ansible Dashboard run #{run_id} ===\n"
            f"Playbook: {relative_path}\n"
            f"Trigger: {trigger}\n"
            f"Start: {started_at}\n"
            f"Kommando: {' '.join(command)}\n"
            "=== Output ===\n"
        )

    def append(self, stream, raw_line):
        line = raw_line.rstrip("\r\n")
        with self.lock:
            if self.output_bytes >= MAX_OUTPUT_BYTES:
                if not self.truncated:
                    self.truncated = True
                    self.lines.append(
                        {
                            "stream": "system",
                            "line": "[dashboard] Outputtet er afkortet efter 5 MB.",
                        }
                    )
                return
            self.lines.append({"stream": stream, "line": line})
            self.output_bytes += len(line.encode("utf-8", "replace")) + 1
        with self.log_lock:
            try:
                prefix = "[stderr] " if stream == "stderr" else ""
                self.log_handle.write(prefix + line + "\n")
            except Exception:
                pass

    def snapshot(self, offset):
        with self.lock:
            return {
                "lines": self.lines[offset:],
                "total": len(self.lines),
                "finished": self.finished.is_set(),
                "status": self.status,
                "exit_code": self.exit_code,
                "started_at": self.started_at,
                "finished_at": self.finished_at,
                "duration_seconds": self.duration,
            }

    def close_log(self, status, exit_code, finished_at, duration):
        with self.log_lock:
            try:
                self.log_handle.write(
                    "\n=== Afsluttet ===\n"
                    f"Status: {status}\n"
                    f"Exit code: {exit_code}\n"
                    f"Slut: {finished_at}\n"
                    f"Varighed: {duration} sekunder\n"
                )
                self.log_handle.close()
            except Exception:
                pass


class RunManager:
    def __init__(self):
        self.lock = threading.RLock()
        self.active = {}
        self.runs = {}

    def get_active_run_id(self, relative_path):
        with self.lock:
            state = self.active.get(relative_path)
            if state and not state.finished.is_set():
                return state.run_id
        return None

    def has_active_under(self, relative_path):
        prefix = relative_path.rstrip("/") + "/"
        with self.lock:
            return any(
                path == relative_path or path.startswith(prefix)
                for path in self.active
            )

    def get_state(self, run_id):
        with self.lock:
            return self.runs.get(run_id)

    def start_run(self, relative_path, trigger="manual"):
        path = resolve_playbook(relative_path)
        relative_path = relative_path_for(path)
        binary = shutil.which("ansible-playbook")
        if not binary:
            raise RuntimeError("ansible-playbook blev ikke fundet på systemet.")

        with self.lock:
            if relative_path in self.active:
                raise AlreadyRunningError(
                    "Denne playbook kører allerede. Vent til den er færdig."
                )

            started_at = now_iso()
            with get_db() as conn:
                cursor = conn.execute(
                    """
                    INSERT INTO runs
                        (playbook_path, playbook_name, trigger_type, status, started_at)
                    VALUES (?, ?, ?, 'running', ?)
                    """,
                    (relative_path, path.name, trigger, started_at),
                )
                run_id = cursor.lastrowid

            command = [binary, str(path)]
            state = RunState(run_id, relative_path, trigger, started_at, command)
            env = os.environ.copy()
            env.update(
                {
                    "ANSIBLE_FORCE_COLOR": "0",
                    "ANSIBLE_NOCOLOR": "1",
                    "PYTHONUNBUFFERED": "1",
                }
            )

            try:
                state.proc = subprocess.Popen(
                    command,
                    cwd=str(ANSIBLE_ROOT),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    start_new_session=True,
                    env=env,
                )
            except Exception as exc:
                state.append("system", f"[dashboard] Kunne ikke starte playbook: {exc}")
                finished_at = now_iso()
                state.status = "failed"
                state.finished_at = finished_at
                state.duration = 0
                with get_db() as conn:
                    conn.execute(
                        """
                        UPDATE runs
                           SET status = 'failed', finished_at = ?, duration_seconds = 0,
                               output = ?
                         WHERE id = ?
                        """,
                        (
                            finished_at,
                            f"[dashboard] Kunne ikke starte playbook: {exc}",
                            run_id,
                        ),
                    )
                state.close_log("failed", None, finished_at, 0)
                state.finished.set()
                raise RuntimeError(f"Kunne ikke starte playbook: {exc}") from exc

            self.active[relative_path] = state
            self.runs[run_id] = state

        for stream, name in ((state.proc.stdout, "stdout"), (state.proc.stderr, "stderr")):
            thread = threading.Thread(
                target=self._read_stream,
                args=(state, stream, name),
                daemon=True,
            )
            state.reader_threads.append(thread)
            thread.start()

        threading.Thread(
            target=self._monitor,
            args=(state, relative_path, run_id),
            daemon=True,
        ).start()

        return run_id

    def _read_stream(self, state, stream, name):
        try:
            for raw_line in iter(stream.readline, ""):
                state.append(name, raw_line)
        except Exception as exc:
            state.append("system", f"[dashboard] Læsefejl ({name}): {exc}")
        finally:
            try:
                stream.close()
            except Exception:
                pass

    def _signal_process(self, proc, sig):
        try:
            os.killpg(os.getpgid(proc.pid), sig)
        except ProcessLookupError:
            pass
        except Exception:
            try:
                proc.send_signal(sig)
            except Exception:
                pass

    def _monitor(self, state, relative_path, run_id):
        exit_code = None
        status = "failed"
        try:
            exit_code = state.proc.wait()

            for thread in state.reader_threads:
                thread.join(timeout=5)

            if state.stop_requested and exit_code != 0:
                status = "stopped"
            elif exit_code == 0:
                status = "success"
            else:
                status = "failed"
        except Exception as exc:
            log.exception("Fejl under overvågning af run %s", run_id)
            state.append("system", f"[dashboard] Intern fejl: {exc}")
            status = "failed"

        finished_at = now_iso()
        duration = round(max(0.0, time.monotonic() - state.started_monotonic), 1)
        with state.lock:
            state.status = status
            state.exit_code = exit_code
            state.finished_at = finished_at
            state.duration = duration
            output = "\n".join(
                ("[stderr] " + item["line"] if item["stream"] == "stderr" else item["line"])
                for item in state.lines
            )

        try:
            with get_db() as conn:
                conn.execute(
                    """
                    UPDATE runs
                       SET status = ?, finished_at = ?, duration_seconds = ?,
                           exit_code = ?, output = ?
                     WHERE id = ?
                    """,
                    (status, finished_at, duration, exit_code, output, run_id),
                )
        except Exception:
            log.exception("Kunne ikke gemme run %s i databasen.", run_id)

        state.close_log(status, exit_code, finished_at, duration)
        with state.lock:
            state.finished.set()
        with self.lock:
            self.active.pop(relative_path, None)
            self.runs.pop(run_id, None)

    def stop_run(self, run_id):
        with self.lock:
            state = self.runs.get(run_id)
        if not state or state.finished.is_set() or not state.proc:
            return False
        with state.lock:
            state.stop_requested = True
        self._signal_process(state.proc, signal.SIGTERM)

        def force_kill():
            time.sleep(5)
            if state.proc.poll() is None:
                self._signal_process(state.proc, signal.SIGKILL)

        threading.Thread(target=force_kill, daemon=True).start()
        return True


manager = RunManager()
init_db()
mark_stale_runs()


def sse_event(payload):
    return "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"


def run_done_payload(run_id, status, exit_code, started_at, finished_at, duration):
    return {
        "type": "done",
        "run_id": run_id,
        "status": status,
        "exit_code": exit_code,
        "started_at": started_at,
        "finished_at": finished_at,
        "duration_seconds": duration,
    }


PUBLIC_ENDPOINTS = {"login", "static", "favicon"}


@app.before_request
def require_auth():
    if request.endpoint in PUBLIC_ENDPOINTS:
        return None
    if not session.get("authenticated"):
        if request.path.startswith(("/api/", "/ws/")):
            return jsonify({"error": "Ikke logget ind."}), 401
        next_url = request.full_path if request.query_string else request.path
        return redirect(url_for("login", next=next_url))
    if request.method in {"POST", "PUT", "PATCH", "DELETE"} and not valid_csrf_token():
        return jsonify({"error": "CSRF-token mangler eller er ugyldig."}), 403
    return None


@app.before_request
def ensure_scheduler_running():
    start_scheduler()


@app.after_request
def add_security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    return response


@app.route("/login", methods=["GET", "POST"])
def login():
    next_url = safe_next_url(request.args.get("next") or request.form.get("next"))
    if request.method == "GET":
        if session.get("authenticated"):
            return redirect(next_url or url_for("index"))
        return render_template(
            "login.html",
            csrf_token=csrf_token(),
            error=None,
            next_url=next_url or "",
        )

    if not valid_csrf_token():
        return (
            render_template(
                "login.html",
                csrf_token=csrf_token(),
                error="Sessionen er udløbet. Prøv igen.",
                next_url=next_url or "",
            ),
            400,
        )

    ip_address = request.remote_addr or "ukendt"
    if login_rate_limited(ip_address):
        return (
            render_template(
                "login.html",
                csrf_token=csrf_token(),
                error="For mange login-forsøg. Vent fem minutter og prøv igen.",
                next_url=next_url or "",
            ),
            429,
        )

    username = request.form.get("username", "").strip()
    password = request.form.get("password", "")
    if credentials_match(username, password):
        session.clear()
        session["authenticated"] = True
        session["user"] = DASHBOARD_USERNAME
        session["csrf_token"] = secrets.token_urlsafe(32)
        session.permanent = False
        clear_failed_logins(ip_address)
        log.info("Login fra %s som %s", ip_address, username)
        return redirect(next_url or url_for("index"))

    record_failed_login(ip_address)
    log.warning("Mislykket login fra %s", ip_address)
    return (
        render_template(
            "login.html",
            csrf_token=csrf_token(),
            error="Forkert brugernavn eller adgangskode.",
            next_url=next_url or "",
        ),
        401,
    )


@app.post("/logout")
def logout():
    username = session.get("user")
    session.clear()
    log.info("Logout for %s", username)
    return redirect(url_for("login"))


@app.get("/")
def index():
    return render_template(
        "index.html",
        csrf_token=csrf_token(),
        username=session.get("user", DASHBOARD_USERNAME),
    )


@app.get("/favicon.ico")
def favicon():
    return app.send_static_file("favicon.svg")


@app.get("/api/health")
def api_health():
    return jsonify(
        {
            "status": "ok",
            "ansible_root": str(ANSIBLE_ROOT),
            "ansible_root_exists": ANSIBLE_ROOT.is_dir(),
            "ansible_playbook": shutil.which("ansible-playbook"),
            "ansible_vault": shutil.which("ansible-vault"),
            "group_vars_root": str(GROUP_VARS_PATH),
            "group_vars_root_exists": GROUP_VARS_PATH.is_dir(),
            "scheduler_running": scheduler.running,
            "time": now_iso(),
        }
    )


@app.get("/api/inventory")
def api_inventory():
    try:
        content, file_stat = inventory_snapshot()
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify(
        {
            "path": str(INVENTORY_PATH),
            "content": content,
            "mtime_ns": str(file_stat.st_mtime_ns),
            "writable": os.access(INVENTORY_PATH, os.W_OK),
            "read_at": now_iso(),
        }
    )


@app.put("/api/inventory")
def api_save_inventory():
    payload = request.get_json(silent=True) or {}
    try:
        mtime_ns = save_inventory_content(
            payload.get("content"), payload.get("expected_mtime_ns")
        )
    except InventoryConflictError as exc:
        return jsonify({"error": str(exc), "code": "conflict"}), 409
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    log.info("Hosts-filen %s blev gemt.", INVENTORY_PATH)
    return jsonify(
        {
            "path": str(INVENTORY_PATH),
            "mtime_ns": mtime_ns,
            "saved_at": now_iso(),
        }
    )


@app.get("/api/group-vars")
def api_group_vars():
    try:
        return jsonify(group_vars_snapshot())
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.post("/api/group-vars")
def api_create_group_vars():
    ip_address = request.remote_addr or "ukendt"
    payload = request.get_json(silent=True) or {}
    try:
        name = validate_group_name(payload.get("name"))
        root = group_vars_root()
        directory = root / name
        if directory.exists() or directory.is_symlink():
            raise GroupVarsConflictError(f"Gruppen findes allerede: {name}")
        with vault_password_context(payload) as (password_file, _source):
            encrypted = vault_encrypt_content("---\n", password_file)
        root.mkdir(parents=True, exist_ok=True, mode=0o755)
        try:
            directory.mkdir(mode=0o755)
        except FileExistsError as exc:
            raise GroupVarsConflictError(f"Gruppen findes allerede: {name}") from exc
        try:
            vars_mtime = write_group_file(directory / "vars.yml", "---\n", 0o644)
            vault_mtime = write_group_file(
                directory / "vault.yml", encrypted, 0o600
            )
        except Exception:
            for filename in ("vars.yml", "vault.yml"):
                try:
                    (directory / filename).unlink()
                except OSError:
                    pass
            try:
                directory.rmdir()
            except OSError:
                pass
            raise
    except VaultPasswordError as exc:
        return jsonify({"error": str(exc), "code": exc.code}), 400
    except GroupVarsConflictError as exc:
        return jsonify({"error": str(exc), "code": "conflict"}), 409
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    clear_vault_attempts(ip_address)
    log.info("Group vars oprettet for %s", name)
    return (
        jsonify(
            {
                "status": "created",
                "group": name,
                "path": str(directory),
                "vars_mtime_ns": vars_mtime,
                "vault_mtime_ns": vault_mtime,
                "created_at": now_iso(),
            }
        ),
        201,
    )


@app.delete("/api/group-vars/<group>")
def api_delete_group_vars(group):
    payload = request.get_json(silent=True) or {}
    try:
        name = delete_group_directory(group, payload.get("confirm_name"))
    except GroupVarsNotFoundError as exc:
        return jsonify({"error": str(exc), "code": "group_not_found"}), 404
    except GroupVarsConflictError as exc:
        return jsonify({"error": str(exc), "code": "conflict"}), 409
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    log.info("Group vars slettet for %s", name)
    return jsonify(
        {
            "status": "deleted",
            "group": name,
            "deleted_at": now_iso(),
        }
    )


@app.get("/api/group-vars/<group>/vars")
def api_group_vars_vars(group):
    try:
        path = group_file_path(group, "vars.yml")
        if not path.is_file():
            return jsonify(
                {
                    "group": path.parent.name,
                    "path": str(path),
                    "exists": False,
                    "content": "---\n",
                    "mtime_ns": None,
                }
            )
        content, file_stat = read_group_text(path)
    except GroupVarsNotFoundError as exc:
        return jsonify({"error": str(exc), "code": "group_not_found"}), 404
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify(
        {
            "group": path.parent.name,
            "path": str(path),
            "exists": True,
            "content": content,
            "mtime_ns": str(file_stat.st_mtime_ns),
        }
    )


@app.put("/api/group-vars/<group>/vars")
def api_save_group_vars(group):
    payload = request.get_json(silent=True) or {}
    try:
        path = group_file_path(group, "vars.yml")
        mtime_ns = write_group_file(
            path,
            payload.get("content"),
            0o644,
            payload.get("expected_mtime_ns"),
        )
    except GroupVarsNotFoundError as exc:
        return jsonify({"error": str(exc), "code": "group_not_found"}), 404
    except GroupVarsConflictError as exc:
        return jsonify({"error": str(exc), "code": "conflict"}), 409
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    log.info("vars.yml gemt for %s", group)
    return jsonify(
        {
            "status": "saved",
            "group": group,
            "path": str(path),
            "mtime_ns": mtime_ns,
            "saved_at": now_iso(),
        }
    )


@app.post("/api/group-vars/<group>/vault/unlock")
def api_unlock_group_vault(group):
    ip_address = request.remote_addr or "ukendt"
    if vault_rate_limited(ip_address):
        return (
            jsonify(
                {
                    "error": "For mange vault-forsøg. Vent fem minutter og prøv igen.",
                    "code": "rate_limited",
                }
            ),
            429,
        )
    payload = request.get_json(silent=True) or {}
    try:
        path = group_file_path(group, "vault.yml", must_exist=True)
        with vault_password_context(payload) as (password_file, source):
            content = vault_view_content(path, password_file)
        mtime_ns = str(path.stat().st_mtime_ns)
    except VaultPasswordError as exc:
        if exc.code == "invalid_vault_password":
            record_vault_attempt(ip_address)
        return jsonify({"error": str(exc), "code": exc.code}), 400
    except GroupVarsNotFoundError as exc:
        return jsonify({"error": str(exc), "code": "vault_missing"}), 404
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    clear_vault_attempts(ip_address)
    return jsonify(
        {
            "group": path.parent.name,
            "path": str(path),
            "content": content,
            "mtime_ns": mtime_ns,
            "password_source": source,
        }
    )


@app.put("/api/group-vars/<group>/vault")
def api_save_group_vault(group):
    ip_address = request.remote_addr or "ukendt"
    if vault_rate_limited(ip_address):
        return (
            jsonify(
                {
                    "error": "For mange vault-forsøg. Vent fem minutter og prøv igen.",
                    "code": "rate_limited",
                }
            ),
            429,
        )
    payload = request.get_json(silent=True) or {}
    try:
        path = group_file_path(group, "vault.yml")
        content = payload.get("content")
        validate_content(content)
        expected_mtime_ns = payload.get("expected_mtime_ns")
        if path.is_file():
            current_stat = path.stat()
            expected = str(expected_mtime_ns or "").strip()
            if not expected.isdigit():
                raise ValueError("mtime_ns mangler eller er ugyldig.")
            if str(current_stat.st_mtime_ns) != expected:
                raise GroupVarsConflictError(
                    "Filen er ændret af en anden siden den blev åbnet. Genindlæs og prøv igen."
                )
            with vault_password_context(payload) as (password_file, source):
                if vault_file_encrypted(path):
                    vault_view_content(path, password_file)
                encrypted = vault_encrypt_content(content, password_file)
        else:
            if expected_mtime_ns not in (None, "", 0, "0"):
                raise GroupVarsConflictError(
                    "Filen findes ikke længere. Genindlæs og prøv igen."
                )
            with vault_password_context(payload) as (password_file, source):
                encrypted = vault_encrypt_content(content, password_file)
        mtime_ns = write_group_file(path, encrypted, 0o600, expected_mtime_ns)
    except VaultPasswordError as exc:
        if exc.code == "invalid_vault_password":
            record_vault_attempt(ip_address)
        return jsonify({"error": str(exc), "code": exc.code}), 400
    except GroupVarsNotFoundError as exc:
        return jsonify({"error": str(exc), "code": "group_not_found"}), 404
    except GroupVarsConflictError as exc:
        return jsonify({"error": str(exc), "code": "conflict"}), 409
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    clear_vault_attempts(ip_address)
    log.info("vault.yml gemt for %s", group)
    return jsonify(
        {
            "status": "saved",
            "group": path.parent.name,
            "path": str(path),
            "mtime_ns": mtime_ns,
            "password_source": source,
            "encrypted": True,
            "saved_at": now_iso(),
        }
    )


@app.get("/api/ssh/key")
def api_ssh_key():
    try:
        public_keys = read_public_keys()
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify(
        {
            "path": str(SSH_PUBLIC_KEY_PATH),
            "public_key": "\n".join(public_keys),
            "fingerprint": public_key_fingerprint(public_keys[0]),
            "key_type": paramiko.PublicBlob.from_string(public_keys[0]).key_type,
        }
    )


@app.post("/api/ssh/install-key")
def api_install_ssh_key():
    ip_address = request.remote_addr or "ukendt"
    if ssh_key_rate_limited(ip_address):
        return (
            jsonify(
                {
                    "error": "For mange forsøg. Vent fem minutter og prøv igen.",
                    "code": "rate_limited",
                }
            ),
            429,
        )
    record_ssh_key_attempt(ip_address)
    payload = request.get_json(silent=True) or {}
    try:
        host, port, username = validate_ssh_target(
            payload.get("host"), payload.get("port", 22), payload.get("username")
        )
        password = payload.get("password")
        if not isinstance(password, str) or not password:
            raise ValueError("Adgangskode mangler.")
        if len(password) > 1024:
            raise ValueError("Adgangskoden er for lang.")
        trust_host = payload.get("trust_host") is True
        result = install_public_keys(
            host, port, username, password, trust_host
        )
    except UnknownHostKeyError as exc:
        return (
            jsonify(
                {
                    "error": "Serverens host key er ukendt. Godkend fingerprintet for at fortsætte.",
                    "code": "unknown_host_key",
                    "fingerprint": exc.fingerprint,
                    "key_type": exc.key_type,
                }
            ),
            409,
        )
    except HostKeyMismatchError as exc:
        return (
            jsonify(
                {
                    "error": "Serverens host key stemmer ikke med known_hosts. Installationen er stoppet.",
                    "code": "host_key_mismatch",
                    "fingerprint": exc.fingerprint,
                }
            ),
            409,
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    clear_ssh_key_attempts(ip_address)
    log.info(
        "SSH-nøgle installeret på %s@%s:%s (%s ny, %s fandtes allerede).",
        username,
        host,
        port,
        result["added"],
        result["already_present"],
    )
    return jsonify(
        {
            "status": "ok",
            "host": host,
            "port": port,
            "username": username,
            "added": result["added"],
            "already_present": result["already_present"],
            "authorized_keys_path": result["path"],
            "key_fingerprint": result["key_fingerprint"],
            "host_fingerprint": result["host_fingerprint"],
        }
    )


@app.get("/api/shell/info")
def api_shell_info():
    error = None
    try:
        shell = local_shell_binary()
    except ValueError as exc:
        shell = None
        error = str(exc)
    try:
        user = getpass.getuser()
    except Exception:
        user = os.environ.get("USER", "ukendt")
    return jsonify(
        {
            "enabled": SHELL_ENABLED,
            "cwd": str(local_shell_cwd()),
            "user": user,
            "shell": shell,
            "error": error,
        }
    )


@app.get("/api/inventory/hosts")
def api_inventory_hosts():
    try:
        hosts = inventory_hosts()
    except ValueError as exc:
        return jsonify({"hosts": [], "error": str(exc)}), 400
    return jsonify(
        {
            "hosts": hosts,
            "inventory_path": str(INVENTORY_PATH),
        }
    )


@app.get("/api/ping/config")
def api_ping_config():
    error = None
    if not PING_ENABLED:
        error = "Ping er deaktiveret i .env."
    else:
        try:
            ping_binary()
        except ValueError as exc:
            error = str(exc)
    return jsonify(
        {
            "enabled": PING_ENABLED,
            "error": error,
            "interval_seconds": PING_INTERVAL_SECONDS,
            "timeout_seconds": PING_TIMEOUT_SECONDS,
            "max_sessions": PING_MAX_SESSIONS,
        }
    )


@app.get("/api/ping/subnets")
def api_ping_subnets():
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM ping_subnets ORDER BY name COLLATE NOCASE"
        ).fetchall()
    return jsonify({"subnets": [ping_subnet_dict(row) for row in rows]})


@app.post("/api/ping/subnets")
def api_create_ping_subnet():
    data = request.get_json(silent=True) or {}
    name = str(data.get("name", "")).strip()
    if not PING_SUBNET_NAME_RE.match(name):
        return jsonify({"error": "Navnet må kun indeholde bogstaver, tal, mellemrum, punktum, bindestreg og underscore."}), 400
    try:
        cidr = normalize_ping_subnet(data.get("subnet", data.get("cidr")))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    timestamp = now_iso()
    try:
        with get_db() as conn:
            cursor = conn.execute(
                "INSERT INTO ping_subnets (name, cidr, created_at) VALUES (?, ?, ?)",
                (name, cidr, timestamp),
            )
            row = conn.execute(
                "SELECT * FROM ping_subnets WHERE id = ?", (cursor.lastrowid,)
            ).fetchone()
    except sqlite3.IntegrityError:
        return jsonify({"error": "Navnet eller subnettet findes allerede."}), 409
    return jsonify(ping_subnet_dict(row)), 201


@app.delete("/api/ping/subnets/<int:subnet_id>")
def api_delete_ping_subnet(subnet_id):
    with get_db() as conn:
        row = conn.execute(
            "SELECT id FROM ping_subnets WHERE id = ?", (subnet_id,)
        ).fetchone()
        if not row:
            return jsonify({"error": "Subnettet findes ikke."}), 404
        conn.execute("DELETE FROM ping_subnets WHERE id = ?", (subnet_id,))
    return jsonify({"status": "deleted"})


@app.get("/api/tree")
def api_tree():
    return jsonify(
        {
            "root": str(ANSIBLE_ROOT),
            "root_exists": ANSIBLE_ROOT.is_dir(),
            "children": scan_tree(),
            "scanned_at": now_iso(),
        }
    )


@app.get("/api/playbook")
def api_playbook():
    try:
        path = resolve_playbook(request.args.get("path", ""))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    relative_path = relative_path_for(path)
    stat = path.stat()
    latest = latest_run_for(relative_path)
    return jsonify(
        {
            "playbook": {
                "name": path.name,
                "folder": (
                    "" if str(Path(relative_path).parent) == "." else str(Path(relative_path).parent)
                ),
                "relative_path": relative_path,
                "absolute_path": str(path),
                "modified_at": datetime.fromtimestamp(stat.st_mtime)
                .astimezone()
                .isoformat(timespec="seconds"),
            },
            "latest_run": run_to_dict(latest),
            "running_run_id": manager.get_active_run_id(relative_path),
            "schedule": schedule_for_path(relative_path),
        }
    )


@app.get("/api/playbook/yaml")
def api_playbook_yaml():
    try:
        path = resolve_playbook(request.args.get("path", ""))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    if path.stat().st_size > MAX_YAML_BYTES:
        return jsonify({"error": "YAML-filen er større end 1 MB."}), 413
    content = path.read_text(encoding="utf-8", errors="replace")
    return jsonify(
        {
            "path": relative_path_for(path),
            "content": content,
            "mtime": path.stat().st_mtime,
            "mtime_ns": str(path.stat().st_mtime_ns),
        }
    )


def validate_content(content):
    if not isinstance(content, str):
        raise ValueError("Indholdet skal være tekst.")
    if len(content.encode("utf-8")) > MAX_YAML_BYTES:
        raise ValueError("Filen er større end 1 MB.")


def atomic_write_text(path, content):
    validate_content(content)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", dir=str(path.parent)
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        mode = path.stat().st_mode & 0o777 if path.exists() else 0o644
        os.chmod(temporary_name, mode)
        os.replace(temporary_name, path)
    except Exception:
        try:
            os.unlink(temporary_name)
        except OSError:
            pass
        raise


@app.post("/api/fs/folder")
def api_create_folder():
    data = request.get_json(silent=True) or {}
    try:
        parent = checked_path(
            data.get("parent", ""), must_exist=True, must_be_dir=True
        )
        name = validate_name(data.get("name", ""))
        target = parent / name
        if target.exists() or target.is_symlink():
            return jsonify({"error": "Der findes allerede en fil eller mappe med navnet."}), 409
        target.mkdir(mode=0o755)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except FileExistsError:
        return jsonify({"error": "Der findes allerede en fil eller mappe med navnet."}), 409
    except OSError:
        log.exception("Kunne ikke oprette mappe")
        return jsonify({"error": "Mappen kunne ikke oprettes."}), 500

    relative_path = relative_path_for(target)
    log.info("Oprettede mappe %s", relative_path)
    return (
        jsonify({"status": "created", "type": "dir", "path": relative_path}),
        201,
    )


@app.post("/api/fs/playbook")
def api_create_playbook():
    data = request.get_json(silent=True) or {}
    try:
        parent = checked_path(
            data.get("parent", ""), must_exist=True, must_be_dir=True
        )
        name = validate_name(data.get("name", ""), playbook=True)
        content = data.get("content", DEFAULT_PLAYBOOK_CONTENT)
        if not isinstance(content, str):
            raise ValueError("Indholdet skal være tekst.")
        if not content.strip():
            content = DEFAULT_PLAYBOOK_CONTENT
        validate_content(content)
        target = parent / name
        if target.exists() or target.is_symlink():
            return jsonify({"error": "Der findes allerede en fil med navnet."}), 409
        with target.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
        os.chmod(target, 0o644)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except FileExistsError:
        return jsonify({"error": "Der findes allerede en fil med navnet."}), 409
    except OSError:
        log.exception("Kunne ikke oprette playbook")
        return jsonify({"error": "Playbooken kunne ikke oprettes."}), 500

    relative_path = relative_path_for(target)
    log.info("Oprettede playbook %s", relative_path)
    return (
        jsonify(
            {
                "status": "created",
                "type": "playbook",
                "path": relative_path,
                "mtime": target.stat().st_mtime,
            }
        ),
        201,
    )


@app.put("/api/playbook/content")
def api_save_playbook_content():
    data = request.get_json(silent=True) or {}
    try:
        path = resolve_playbook(data.get("path", ""))
        content = data.get("content", "")
        validate_content(content)
        expected_mtime_ns = data.get("expected_mtime_ns")
        if expected_mtime_ns is not None:
            if str(path.stat().st_mtime_ns) != str(expected_mtime_ns):
                return (
                    jsonify(
                        {
                            "error": "Filen er ændret siden den blev åbnet. Genindlæs og prøv igen."
                        }
                    ),
                    409,
                )
        atomic_write_text(path, content)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except OSError:
        log.exception("Kunne ikke gemme playbook")
        return jsonify({"error": "Playbooken kunne ikke gemmes."}), 500

    relative_path = relative_path_for(path)
    log.info("Gemte playbook %s", relative_path)
    return jsonify(
        {
            "status": "saved",
            "path": relative_path,
            "mtime": path.stat().st_mtime,
            "mtime_ns": str(path.stat().st_mtime_ns),
        }
    )


@app.post("/api/fs/rename")
def api_rename_item():
    data = request.get_json(silent=True) or {}
    try:
        source = checked_path(data.get("path", ""), must_exist=True)
        reject_root_path(source)
        relative_path = relative_path_for(source)
        if manager.has_active_under(relative_path):
            return jsonify({"error": "Elementet har en aktiv kørsel."}), 409
        is_directory = source.is_dir()
        new_name = validate_name(
            data.get("new_name", ""), playbook=not is_directory
        )
        target = source.parent / new_name
        if target == source:
            return jsonify({"status": "unchanged", "path": relative_path})
        if target.exists() or target.is_symlink():
            return jsonify({"error": "Der findes allerede en fil eller mappe med navnet."}), 409
        source.rename(target)
        new_relative_path = relative_path_for(target)
        update_paths_after_move(relative_path, new_relative_path)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except OSError:
        log.exception("Kunne ikke omdøbe element")
        return jsonify({"error": "Elementet kunne ikke omdøbes."}), 500

    log.info("Omdøbte %s til %s", relative_path, new_relative_path)
    return jsonify(
        {
            "status": "renamed",
            "type": "dir" if is_directory else "playbook",
            "old_path": relative_path,
            "path": new_relative_path,
        }
    )


@app.post("/api/fs/move")
def api_move_item():
    data = request.get_json(silent=True) or {}
    try:
        source = checked_path(data.get("path", ""), must_exist=True)
        reject_root_path(source)
        relative_path = relative_path_for(source)
        if manager.has_active_under(relative_path):
            return jsonify({"error": "Elementet har en aktiv kørsel."}), 409
        new_parent = checked_path(
            data.get("parent", ""), must_exist=True, must_be_dir=True
        )
        if source.is_dir():
            try:
                new_parent.relative_to(source)
            except ValueError:
                pass
            else:
                raise ValueError("En mappe kan ikke flyttes ind i sig selv.")
        target = new_parent / source.name
        if target == source:
            return jsonify({"status": "unchanged", "path": relative_path})
        if target.exists() or target.is_symlink():
            return jsonify({"error": "Der findes allerede en fil eller mappe i målmappen."}), 409
        source.rename(target)
        new_relative_path = relative_path_for(target)
        update_paths_after_move(relative_path, new_relative_path)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except OSError:
        log.exception("Kunne ikke flytte element")
        return jsonify({"error": "Elementet kunne ikke flyttes."}), 500

    log.info("Flyttede %s til %s", relative_path, new_relative_path)
    return jsonify(
        {
            "status": "moved",
            "old_path": relative_path,
            "path": new_relative_path,
        }
    )


@app.post("/api/fs/delete")
def api_delete_item():
    data = request.get_json(silent=True) or {}
    try:
        source = checked_path(data.get("path", ""), must_exist=True)
        reject_root_path(source)
        relative_path = relative_path_for(source)
        if manager.has_active_under(relative_path):
            return jsonify({"error": "Elementet har en aktiv kørsel."}), 409
        if source.is_dir():
            if not bool(data.get("recursive")):
                return jsonify({"error": "Mappen kræver rekursiv sletning."}), 400
            if data.get("confirm_name") != source.name:
                return jsonify({"error": "Mappenavnet skal bekræftes."}), 400
            shutil.rmtree(source)
            item_type = "dir"
        else:
            source.unlink()
            item_type = "playbook"
        remove_schedules_under(relative_path)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except OSError:
        log.exception("Kunne ikke slette element")
        return jsonify({"error": "Elementet kunne ikke slettes."}), 500

    log.info("Slettede %s %s", item_type, relative_path)
    return jsonify(
        {"status": "deleted", "type": item_type, "path": relative_path}
    )


@app.post("/api/run")
def api_run():
    data = request.get_json(silent=True) or {}
    try:
        run_id = manager.start_run(data.get("path", ""), trigger="manual")
    except AlreadyRunningError as exc:
        return jsonify({"error": str(exc)}), 409
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except RuntimeError as exc:
        return jsonify({"error": str(exc)}), 500

    return jsonify({"run_id": run_id, "status": "running", "started_at": now_iso()}), 202


@app.get("/api/runs/<int:run_id>")
def api_run_detail(run_id):
    with get_db() as conn:
        row = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
    if not row:
        return jsonify({"error": "Kørslen findes ikke."}), 404
    return jsonify(run_to_dict(row, include_output=True))


@app.post("/api/runs/<int:run_id>/stop")
def api_stop_run(run_id):
    if manager.stop_run(run_id):
        return jsonify({"status": "stopping"})
    return jsonify({"error": "Kørslen kører ikke længere."}), 409


@app.get("/api/runs/<int:run_id>/stream")
def api_stream_run(run_id):
    offset = max(0, request.args.get("offset", 0, type=int) or 0)

    def generate():
        state = manager.get_state(run_id)
        if state is not None:
            snapshot = state.snapshot(offset)
            yield sse_event(
                {
                    "type": "meta",
                    "run_id": run_id,
                    "status": snapshot["status"],
                    "started_at": snapshot["started_at"],
                    "finished_at": snapshot["finished_at"],
                    "duration_seconds": snapshot["duration_seconds"],
                    "exit_code": snapshot["exit_code"],
                }
            )
            current_offset = offset
            last_ping = time.monotonic()
            while True:
                snapshot = state.snapshot(current_offset)
                for item in snapshot["lines"]:
                    yield sse_event(
                        {
                            "type": "line",
                            "stream": item["stream"],
                            "line": item["line"],
                        }
                    )
                current_offset += len(snapshot["lines"])
                if snapshot["finished"]:
                    yield sse_event(
                        run_done_payload(
                            run_id,
                            snapshot["status"],
                            snapshot["exit_code"],
                            snapshot["started_at"],
                            snapshot["finished_at"],
                            snapshot["duration_seconds"],
                        )
                    )
                    break
                if time.monotonic() - last_ping > 15:
                    yield ": ping\n\n"
                    last_ping = time.monotonic()
                time.sleep(0.25)
            return

        with get_db() as conn:
            row = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        if not row:
            yield sse_event({"type": "error", "message": "Kørslen findes ikke."})
            return

        yield sse_event(
            {
                "type": "meta",
                "run_id": run_id,
                "status": row["status"],
                "started_at": row["started_at"],
                "finished_at": row["finished_at"],
                "duration_seconds": row["duration_seconds"],
                "exit_code": row["exit_code"],
            }
        )
        for line in (row["output"] or "").splitlines()[offset:]:
            yield sse_event({"type": "line", "stream": "stdout", "line": line})
        yield sse_event(
            run_done_payload(
                run_id,
                row["status"],
                row["exit_code"],
                row["started_at"],
                row["finished_at"],
                row["duration_seconds"],
            )
        )

    return Response(
        generate(),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@app.get("/api/history")
def api_history():
    limit = request.args.get("limit", 100, type=int) or 100
    limit = min(max(limit, 1), 200)
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT id, playbook_path, playbook_name, trigger_type, status,
                   started_at, finished_at, duration_seconds, exit_code
              FROM runs
             ORDER BY id DESC
             LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return jsonify([run_to_dict(row) for row in rows])


@app.get("/api/schedules")
def api_schedules():
    with get_db() as conn:
        rows = conn.execute("SELECT * FROM schedules ORDER BY id").fetchall()
    return jsonify([schedule_to_dict(row) for row in rows])


@app.post("/api/schedules")
def api_save_schedule():
    data = request.get_json(silent=True) or {}
    try:
        path = resolve_playbook(data.get("path", ""))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    relative_path = relative_path_for(path)
    interval_type = data.get("interval_type", "manual")
    if interval_type not in VALID_INTERVALS:
        return jsonify({"error": "Ugyldig skemalægningstype."}), 400

    enabled = bool(data.get("enabled", interval_type != "manual"))
    if interval_type == "manual":
        enabled = False

    time_of_day = data.get("time_of_day") or None
    day_of_week = data.get("day_of_week") or None
    if interval_type in {"daily", "weekly"} and not TIME_RE.match(time_of_day or ""):
        return jsonify({"error": "Tidspunktet skal være i formatet HH:MM."}), 400
    if interval_type == "weekly" and day_of_week not in VALID_DAYS:
        return jsonify({"error": "Vælg en gyldig ugedag."}), 400
    if interval_type not in {"daily", "weekly"}:
        time_of_day = None
    if interval_type != "weekly":
        day_of_week = None

    timestamp = now_iso()
    with get_db() as conn:
        existing = conn.execute(
            "SELECT id FROM schedules WHERE playbook_path = ?", (relative_path,)
        ).fetchone()
        if existing:
            conn.execute(
                """
                UPDATE schedules
                   SET interval_type = ?, time_of_day = ?, day_of_week = ?,
                       enabled = ?, updated_at = ?
                 WHERE id = ?
                """,
                (
                    interval_type,
                    time_of_day,
                    day_of_week,
                    int(enabled),
                    timestamp,
                    existing["id"],
                ),
            )
            schedule_id = existing["id"]
        else:
            cursor = conn.execute(
                """
                INSERT INTO schedules
                    (playbook_path, interval_type, time_of_day, day_of_week,
                     enabled, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    relative_path,
                    interval_type,
                    time_of_day,
                    day_of_week,
                    int(enabled),
                    timestamp,
                    timestamp,
                ),
            )
            schedule_id = cursor.lastrowid

    reload_schedules()
    return jsonify(schedule_for_path(relative_path) or {"id": schedule_id})


@app.delete("/api/schedules/<int:schedule_id>")
def api_delete_schedule(schedule_id):
    with get_db() as conn:
        row = conn.execute(
            "SELECT id FROM schedules WHERE id = ?", (schedule_id,)
        ).fetchone()
        if not row:
            return jsonify({"error": "Skemalægningen findes ikke."}), 404
        conn.execute("DELETE FROM schedules WHERE id = ?", (schedule_id,))
    reload_schedules()
    return jsonify({"status": "deleted"})


@sock.route("/ws/shell")
def shell_websocket(ws):
    def fail(message):
        try:
            ws.send("\r\n[fejl] " + message + "\r\n")
        except Exception:
            pass
        try:
            ws.close()
        except Exception:
            pass

    if not SHELL_ENABLED:
        fail("Shell er deaktiveret. Sæt SHELL_ENABLED=true i .env.")
        return
    if not session.get("authenticated"):
        fail("Ikke logget ind.")
        return
    supplied_token = request.args.get("csrf_token", "")
    expected_token = session.get("csrf_token", "")
    if (
        not supplied_token
        or not expected_token
        or not hmac.compare_digest(supplied_token, expected_token)
    ):
        fail("CSRF-token mangler eller er ugyldig.")
        return
    origin = request.headers.get("Origin")
    if origin and urlsplit(origin).netloc != request.host:
        fail("WebSocket-origin blev afvist.")
        return

    cols = validate_shell_size(request.args.get("cols"), 120, 20, 500)
    rows = validate_shell_size(request.args.get("rows"), 30, 5, 200)
    try:
        proc, master_fd = start_shell_session(cols, rows)
    except Exception as exc:
        log.warning("Lokal shell kunne ikke starte: %s", exc)
        fail(f"Kunne ikke starte lokal shell: {exc}")
        return

    log.info(
        "Lokal shell åbnet af %s",
        request.remote_addr or "ukendt",
    )
    try:
        while True:
            if proc.poll() is not None:
                while True:
                    try:
                        data = os.read(master_fd, 65536)
                    except (BlockingIOError, OSError):
                        break
                    if not data:
                        break
                    ws.send(data.decode("utf-8", "replace"))
                break

            readable, _, _ = select.select([master_fd], [], [], 0.05)
            if readable:
                try:
                    data = os.read(master_fd, 65536)
                except BlockingIOError:
                    data = b""
                except OSError:
                    break
                if data:
                    ws.send(data.decode("utf-8", "replace"))

            message = ws.receive(timeout=0.01)
            if message is None:
                continue
            if isinstance(message, bytes):
                message = message.decode("utf-8", "replace")
            try:
                payload = json.loads(message)
            except (TypeError, json.JSONDecodeError):
                continue
            if not isinstance(payload, dict):
                continue
            message_type = payload.get("type")
            if message_type == "close":
                break
            if message_type == "input":
                text = payload.get("data", "")
                if isinstance(text, str) and text:
                    try:
                        os.write(master_fd, text.encode("utf-8"))
                    except OSError:
                        break
            elif message_type == "resize":
                cols = validate_shell_size(payload.get("cols"), cols, 20, 500)
                rows = validate_shell_size(payload.get("rows"), rows, 5, 200)
                try:
                    fcntl.ioctl(
                        master_fd,
                        termios.TIOCSWINSZ,
                        struct.pack("HHHH", rows, cols, 0, 0),
                    )
                except OSError:
                    pass
    except ConnectionClosed:
        pass
    except Exception:
        log.exception("Fejl i lokal shell")
    finally:
        close_shell_session(proc, master_fd)
        log.info("Lokal shell lukket")


@sock.route("/ws/ping")
def ping_websocket(ws):
    def fail(message):
        try:
            ws.send(json.dumps({"type": "error", "message": message}))
        except Exception:
            pass
        try:
            ws.close()
        except Exception:
            pass

    if not PING_ENABLED:
        fail("Ping er deaktiveret. Sæt PING_ENABLED=true i .env.")
        return
    if not session.get("authenticated"):
        fail("Ikke logget ind.")
        return
    supplied_token = request.args.get("csrf_token", "")
    expected_token = session.get("csrf_token", "")
    if (
        not supplied_token
        or not expected_token
        or not hmac.compare_digest(supplied_token, expected_token)
    ):
        fail("CSRF-token mangler eller er ugyldig.")
        return
    origin = request.headers.get("Origin")
    if origin and urlsplit(origin).netloc != request.host:
        fail("WebSocket-origin blev afvist.")
        return

    subnet_cidr = None
    subnet_id = request.args.get("subnet_id", "").strip()
    if subnet_id:
        if not subnet_id.isdigit():
            fail("Ugyldigt subnet.")
            return
        with get_db() as conn:
            row = conn.execute(
                "SELECT cidr FROM ping_subnets WHERE id = ?", (int(subnet_id),)
            ).fetchone()
        if not row:
            fail("Subnettet findes ikke.")
            return
        subnet_cidr = row["cidr"]

    try:
        target = ping_target_from_input(subnet_cidr, request.args.get("host", ""))
        binary = ping_binary()
    except ValueError as exc:
        fail(str(exc))
        return

    client_key = request.remote_addr or "ukendt"
    try:
        register_ping_session(client_key)
    except ValueError as exc:
        fail(str(exc))
        return

    command = [
        binary,
        "-n",
        "-i",
        str(PING_INTERVAL_SECONDS),
        "-W",
        str(PING_TIMEOUT_SECONDS),
        target,
    ]
    try:
        proc = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            close_fds=True,
            bufsize=0,
            start_new_session=True,
        )
        os.set_blocking(proc.stdout.fileno(), False)
    except Exception as exc:
        unregister_ping_session(client_key)
        log.warning("Ping kunne ikke startes til %s: %s", target, exc)
        fail(f"Kunne ikke starte ping: {exc}")
        return

    stats = {"received": 0, "last_ms": None, "avg_ms": 0.0}
    buffer = ""
    reason = "closed"

    def send_event(event_type, **payload):
        try:
            ws.send(json.dumps({"type": event_type, **payload}))
        except Exception:
            pass

    def flush_buffer(force=False):
        nonlocal buffer
        while "\n" in buffer:
            line, buffer = buffer.split("\n", 1)
            line = line.rstrip("\r")
            if not line:
                continue
            parsed = parse_ping_reply(line, stats)
            send_event("output", line=line)
            if parsed:
                send_event("stats", **stats)
        if force and buffer.strip():
            line = buffer.strip()
            buffer = ""
            parsed = parse_ping_reply(line, stats)
            send_event("output", line=line)
            if parsed:
                send_event("stats", **stats)

    send_event("started", target=target, command=" ".join(command))
    log.info("Ping startet til %s af %s", target, client_key)
    try:
        while True:
            if proc.poll() is not None:
                while True:
                    try:
                        data = os.read(proc.stdout.fileno(), 65536)
                    except (BlockingIOError, OSError):
                        break
                    if not data:
                        break
                    buffer += data.decode("utf-8", "replace")
                flush_buffer(force=True)
                reason = "exited"
                break

            readable, _, _ = select.select([proc.stdout.fileno()], [], [], 0.05)
            if readable:
                try:
                    data = os.read(proc.stdout.fileno(), 65536)
                except BlockingIOError:
                    data = b""
                except OSError:
                    break
                if data:
                    buffer += data.decode("utf-8", "replace")
                    flush_buffer()

            message = ws.receive(timeout=0.01)
            if message is None:
                continue
            if isinstance(message, bytes):
                message = message.decode("utf-8", "replace")
            try:
                payload = json.loads(message)
            except (TypeError, json.JSONDecodeError):
                continue
            if not isinstance(payload, dict):
                continue
            if payload.get("type") in {"stop", "close"}:
                reason = "user"
                break
    except ConnectionClosed:
        reason = "closed"
    except Exception:
        reason = "error"
        log.exception("Fejl i ping til %s", target)
    finally:
        terminate_ping_process(proc)
        if proc.stdout:
            try:
                proc.stdout.close()
            except Exception:
                pass
        unregister_ping_session(client_key)
        send_event("stopped", reason=reason, **stats)
        try:
            ws.close()
        except Exception:
            pass
        log.info("Ping lukket til %s af %s", target, client_key)


@app.errorhandler(Exception)
def handle_exception(exc):
    if isinstance(exc, HTTPException):
        return exc
    log.exception("Ubehandlet fejl")
    return jsonify({"error": "Intern serverfejl."}), 500


if __name__ == "__main__":
    start_scheduler()
    log.info("Starter ZL-Ansible Dashboard på http://%s:%s", HOST, PORT)
    if DASHBOARD_PASSWORD:
        log.info("Session-login aktiveret for brugeren %s", DASHBOARD_USERNAME)
    app.run(host=HOST, port=PORT, debug=False, threaded=True, use_reloader=False)

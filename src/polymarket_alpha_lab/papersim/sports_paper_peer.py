"""Identify the already adopted sports cluster via its registered systemd unit and its kernel peer."""

from dataclasses import dataclass
from datetime import datetime
import json
import os
from pathlib import Path
import socket
import stat
import struct
import subprocess

from .sports_paper_portfolio_store import StoreError


DATABASE_UNIT = "pal-football-notify-pg.service"
BASELINE_RECEIPT = Path(__file__).resolve().parents[3] / "docs/paper-sim/design/fx-50/2026-11-29-production-baseline.json"


def _require(value):
    if not value:
        raise StoreError("sports_database_identity_mismatch")


def _registered_postmaster_pid():
    # The systemd user manager is located by the kernel's effective uid, independently of the caller's bus or PAL_*.
    manager = subprocess.run(
        ["/usr/bin/systemctl", "--user", "show", DATABASE_UNIT, "--property=ActiveState,MainPID"],
        env={"PATH": "/usr/bin:/bin", "LC_ALL": "C", "XDG_RUNTIME_DIR": f"/run/user/{os.geteuid()}"},
        stdin=subprocess.DEVNULL, capture_output=True, timeout=4, check=True, text=True,
    )
    fields = dict(line.split("=", 1) for line in manager.stdout.splitlines())
    _require(fields["ActiveState"] == "active" and fields["MainPID"].isdecimal() and int(fields["MainPID"]) > 1)
    return int(fields["MainPID"])


@dataclass(frozen=True, repr=False)
class Postmaster:
    pid: int
    uid: int
    data: Path
    socket_dir: Path
    port: str
    started: str
    data_identity: tuple[int, int]
    socket_identity: tuple[int, int]


def registered_postmaster():
    try:
        pid = _registered_postmaster_pid()
        uid = os.geteuid()
        proc = Path("/proc") / str(pid)
        _require(proc.stat().st_uid == uid and (proc / "exe").resolve(strict=True).name == "postgres")
        data = (proc / "cwd").resolve(strict=True)
        pid_file = data / "postmaster.pid"
        info = pid_file.lstat()
        _require(stat.S_ISREG(info.st_mode) and info.st_uid == uid and not info.st_mode & 0o022)
        with pid_file.open("r", encoding="utf-8") as stream:
            raw = stream.read(8193)
        _require(len(raw) <= 8192)
        lines = raw.splitlines()
        _require(len(lines) >= 5 and lines[0] == str(pid) and data.samefile(lines[1]))
        port = lines[3]
        _require(port.isascii() and port.isdecimal() and 0 < int(port) <= 65535)
        directory = Path(lines[4])
        _require(directory.is_absolute())
        unix_stat, data_stat = directory.lstat(), data.stat()
        _require(stat.S_ISDIR(unix_stat.st_mode) and unix_stat.st_uid == uid and not unix_stat.st_mode & 0o077)
        _require(stat.S_ISDIR(data_stat.st_mode) and data_stat.st_uid == uid and not data_stat.st_mode & 0o022)
        return Postmaster(pid, uid, data, directory, port, lines[2],
                          (data_stat.st_dev, data_stat.st_ino), (unix_stat.st_dev, unix_stat.st_ino))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        raise StoreError("sports_database_service_scope_unavailable") from None


def selected_database_role():
    # libpq must never consult ambient service definitions, password values or alternative transports.
    if any(name.startswith("PG") for name in os.environ):
        raise StoreError("sports_database_libpq_override_rejected")
    database = os.environ.get("PAL_PG_DATABASE", "")
    role = os.environ.get("PAL_PG_ROLE", "")
    if not database or not role or "\0" in database + role:
        raise StoreError("sports_database_binding_missing")
    return database, role


def _kernel_peer(connection):
    with socket.socket(fileno=os.dup(connection.fileno())) as sock:
        _require(sock.family == socket.AF_UNIX)
        length = struct.calcsize("3i")
        pid, uid, _gid = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, length))
        return pid, uid


def verify(connection, peer, database, role):
    _require(_kernel_peer(connection) == (peer.pid, peer.uid))
    _require(registered_postmaster() == peer)
    state = connection.execute("""
        SELECT current_database() AS database, current_user AS role, session_user = current_user AS unchanged_role,
               inet_server_addr() IS NULL AND inet_client_addr() IS NULL AS unix_peer,
               current_setting('listen_addresses') AS listeners, current_setting('data_directory') AS data,
               current_setting('unix_socket_directories') AS socket_dir, current_setting('port') AS port,
               EXISTS (SELECT FROM pg_namespace n JOIN pg_class c ON c.relnamespace = n.oid
                       WHERE n.nspname = 'football_notify_migrations' AND c.relname = 'history' AND c.relkind = 'r'
                         AND pg_get_userbyid(n.nspowner) = current_user AND pg_get_userbyid(c.relowner) = current_user)
                      AS adoption_role
    """).fetchone()
    _require(state == {"database": database, "role": role, "unchanged_role": True, "unix_peer": True,
                       "listeners": "", "data": str(peer.data), "socket_dir": str(peer.socket_dir),
                       "port": peer.port, "adoption_role": True})
    # The existing FX-50 application connection created this namespace/table and its one dated adoption record.
    # A different database on the same postmaster, or a different login role, must not be used.
    (baseline,) = json.loads(BASELINE_RECEIPT.read_bytes())["independent_after"]["history"]
    actual = connection.execute("""
        SELECT migration, sha256, structure_sha256, manifest_entry_sha256, recorded_at
        FROM football_notify_migrations.history WHERE migration = %s
    """, (baseline["migration"],)).fetchone()
    _require(actual is not None and actual == {**baseline, "recorded_at": datetime.fromisoformat(baseline["recorded_at"])})

"""Install or reverse the authenticated schema-only business delta without restarting units."""
from __future__ import annotations

import argparse
from datetime import UTC, datetime
import fcntl
from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
BASE_MODULE = "football_store.py"
MODULES = {
    BASE_MODULE, "football_admission.py", "football_forward.py", "football_learning.py",
    "sports_runtime.py", "sports_portfolio.py", "basketball_forward.py", "basketball_college_forward.py",
}
SERVICES = {
    "pal-football-notify-scan.service": ("football_daily.py", "scan"),
    "pal-football-notify-tick.service": ("football_daily.py", "tick"),
    **{f"pal-football-learning@{mode}.service": ("football_learning.py", mode)
       for mode in ("admission", "evidence", "study")},
    **{f"pal-sports-paper@{mode}.service": ("sports_runtime.py", mode)
       for mode in ("basketball-scan", "basketball-study", "settle")},
    **{f"pal-football-notify-worker@{kind}.service": ("football_daily.py", "worker", kind)
       for kind in ("urgent-1", "urgent-2", "routine-1", "routine-2", "routine-3")},
}
RUNNING = {"active", "activating", "deactivating", "reloading", "refreshing"}
MAX_SOURCE = 1024 * 1024


class TransitionError(Exception):
    """Only fixed diagnostics are emitted by the command."""


def require(condition, reason):
    if not condition:
        raise TransitionError(reason)


def checksum(data):
    return sha256(data).hexdigest()


def registered_release(commit, profile):
    require(re.fullmatch("[0-9a-f]{40}", commit), "release_commit_required")
    project = HERE.parents[3]

    def git(*args):
        result = subprocess.run(["/usr/bin/git", "--no-replace-objects", "-C", project, *args], capture_output=True)
        require(not result.returncode, "release_objects_unavailable")
        return result.stdout

    require(git("rev-parse", "HEAD").decode().strip() == commit, "release_checkout_mismatch")
    name = "operating-sha256.json" if profile == "operating" else "sha256.json"
    blobs = {}
    for file in (name, "ordinary-schema-guards.patch", "transition.py"):
        path = HERE / file
        data = git("cat-file", "blob", f"{commit}:{path.relative_to(project).as_posix()}")
        require(data == path.read_bytes(), "release_file_mismatch")
        blobs[file] = data
    manifest = json.loads(blobs[name])
    patch = blobs["ordinary-schema-guards.patch"]
    require(checksum(patch) == manifest["patch_sha256"] and set(manifest["files"]) == MODULES,
            "release_manifest_mismatch")
    for values in manifest["files"].values():
        require(set(values) == {"before", "after"} and all(re.fullmatch("[0-9a-f]{64}", d) for d in values.values()),
                "invalid_file_hashes")
    headers = list(re.finditer(rb"^--- a/docs/paper-sim/runtime/scripts/([a-z_]+\.py)\n", patch, re.M))
    hunks = {h.group(1).decode(): patch[h.start():(headers[i+1].start() if i+1 < len(headers) else len(patch))]
             for i, h in enumerate(headers)}
    require(len(headers) == len(MODULES) and set(hunks) == MODULES, "invalid_patch_members")
    return manifest["files"], hunks


def regular_bytes(path):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
    with os.fdopen(os.open(path, flags), "rb") as handle:
        meta = os.fstat(handle.fileno())
        require(stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1 and meta.st_size <= MAX_SOURCE,
                "source_is_not_a_single_bounded_regular_file")
        raw = handle.read(MAX_SOURCE + 1)
        require(len(raw) == meta.st_size, "source_changed_during_read")
    return raw, meta


def file_state(scripts, manifest):
    states = {}
    for name, hashes in manifest.items():
        digest = checksum(regular_bytes(scripts / name)[0])
        if digest == hashes["before"]:
            states[name] = "before"
        elif digest == hashes["after"]:
            states[name] = "after"
        else:
            raise TransitionError("unregistered_source_bytes")
    require(states[BASE_MODULE] == "after" or set(states.values()) == {"before"}, "unsafe_mixed_generation")
    return states


def service_state(scripts, check_commands):
    props = ["Id", "LoadState", "ActiveState", "InvocationID"]
    if check_commands:
        props.extend(["WorkingDirectory", "ExecStart", "ExecStartPre", "ExecStartPost", "ExecCondition"])
    result = subprocess.run(
        ["/usr/bin/systemctl", "--user", "show", "--all", "--no-pager", *[f"--property={p}" for p in props], *SERVICES],
        capture_output=True, text=True, timeout=15,
    )
    require(result.returncode == 0, "registered_service_metadata_unavailable")
    units = {}
    for block in result.stdout.strip().split("\n\n"):
        values = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        name = values.get("Id")
        require(name in SERVICES and values.get("LoadState") == "loaded", "registered_service_unavailable")
        if check_commands:
            match = re.search(r"argv\[\]=(.*?)\s;\s", values.get("ExecStart", ""))
            require(match is not None and Path(values["WorkingDirectory"]).samefile(scripts),
                    "unexpected_service_directory")
            args = shlex.split(match.group(1))
            entry, *modes = SERVICES[name]
            require(len(args) == 3+len(modes) and args[1] == "-B" and args[3:] == modes
                    and Path(args[2]).samefile(scripts / entry) and Path(args[0]).samefile(sys.executable)
                    and not any(values.get(k) for k in ("ExecStartPre", "ExecStartPost", "ExecCondition")),
                    "unexpected_service_entrypoint")
        current = values.get("InvocationID", "")
        if values.get("ActiveState") in RUNNING:
            require(re.fullmatch(r"[0-9a-f]{32}", current), "active_service_identity_unavailable")
            units[name] = current
        else:
            units[name] = None
    require(set(units) == set(SERVICES), "incomplete_service_inventory")
    return units


def process_start(proc):
    try:
        stat_data = (proc / "stat").read_text()
        fields = stat_data.rsplit(")", 1)[1].split()
        return None if fields[0] in {"Z", "X"} else fields[19]
    except (FileNotFoundError, ProcessLookupError):
        return None


def old_python_processes(scripts, operators):
    # Include same-directory Python even for a direct, non-systemd command.
    # Only workspace/inode, executable kind and birth tick are inspected. No argv or environment.
    result = {}
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit() or int(proc.name) in operators:
            continue
        try:
            if proc.stat().st_uid != os.geteuid():
                continue
            if not (proc / "comm").read_text().startswith(("python", "pypy", "pytest")):
                continue
            if not (proc / "cwd").samefile(scripts):
                continue
            if not Path(os.readlink(proc / "exe")).name.startswith("python"):
                continue
            birth = process_start(proc)
            if birth is not None:
                result[proc] = birth
        except (FileNotFoundError, ProcessLookupError):
            continue
        except PermissionError:
            # Other users' process paths are private. A registered managed operation is also covered by its unit.
            if proc.exists() and proc.stat().st_uid == os.geteuid():
                raise TransitionError("same_identity_process_not_inspectable") from None
    return result


def await_old_processes(scripts, operating, timeout):
    units = service_state(scripts, False) if operating else {}
    recorded = {name: token for name, token in units.items() if token}
    processes = old_python_processes(scripts, {os.getpid()})
    start = time.monotonic()
    while recorded or processes:
        current = service_state(scripts, False) if recorded else {}
        recorded = {k: v for k, v in recorded.items() if current.get(k) == v}
        processes = {p: birth for p, birth in processes.items() if process_start(p) == birth}
        if recorded or processes:
            require(time.monotonic() - start < timeout, "old_application_calls_still_running")
            time.sleep(min(0.5, max(0, timeout - (time.monotonic() - start))))


def check_cache(path):
    cache = Path(importlib.util.cache_from_source(str(path)))
    if not cache.exists():
        return None
    with os.fdopen(os.open(cache, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC), "rb") as handle:
        header = handle.read(16)
    require(len(header) == 16 and header[:4] == importlib.util.MAGIC_NUMBER, "unexpected_bytecode_cache")
    flags = int.from_bytes(header[4:8], "little")
    require(flags in (0, 3), "unchecked_bytecode_cache")
    if flags == 0:
        return tuple(int.from_bytes(header[i:i+4], "little") for i in (8, 12))
    return None


def calculate(path, source, desired, hunk):
    args = ["/usr/bin/patch", "--batch", "--fuzz=0", "--no-backup-if-mismatch", "--reject-file=-", "--silent", "--output=-"]
    args.append("--reverse" if desired == "before" else "--forward")
    result = subprocess.run([*args, path], input=hunk, capture_output=True, timeout=8)
    require(result.returncode == 0 and len(result.stdout) <= MAX_SOURCE and result.stdout != source,
            "exact_patch_did_not_apply")
    compile(result.stdout, str(path), "exec", dont_inherit=True)
    return result.stdout


def install_one(scripts, name, data, expected_current, dirfd):
    original = scripts / name
    before, meta = regular_bytes(original)
    require(checksum(before) == expected_current and meta.st_uid == os.geteuid(), "concurrent_or_unowned_source")
    cache = check_cache(original)
    temp = None
    try:
        fd, scratch = tempfile.mkstemp(prefix=".fx50-stage-", dir=scripts)
        temp = Path(scratch)
        with os.fdopen(fd, "wb") as staged:
            staged.write(data)
            staged.flush()
            if os.fstat(staged.fileno()).st_gid != meta.st_gid:
                os.fchown(staged.fileno(), -1, meta.st_gid)
            for key in os.listxattr(original, follow_symlinks=False):
                os.setxattr(staged.fileno(), key, os.getxattr(original, key, follow_symlinks=False))
            os.fchmod(staged.fileno(), stat.S_IMODE(meta.st_mode))
            if cache is not None and cache == (int(os.fstat(staged.fileno()).st_mtime), len(data)):
                safe_time = int(os.fstat(staged.fileno()).st_mtime) - 2
                os.utime(staged.fileno(), (safe_time, safe_time))
            os.fsync(staged.fileno())
            st = os.fstat(staged.fileno())
            require((st.st_uid, st.st_gid, stat.S_IMODE(st.st_mode)) ==
                    (meta.st_uid, meta.st_gid, stat.S_IMODE(meta.st_mode)), "file_metadata_mismatch")
        after, current = regular_bytes(original)
        require(checksum(after) == expected_current and current.st_ino == meta.st_ino, "concurrent_source_edit")
        os.replace(temp, original)
        os.fsync(dirfd)
        require(checksum(regular_bytes(original)[0]) == checksum(data), "written_bytes_differ")
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def transition(scripts, manifest, hunks, action, operating, timeout):
    require(scripts.is_absolute() and not scripts.is_symlink(), "invalid_runtime_directory")
    dirfd = os.open(scripts, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        try:
            fcntl.flock(dirfd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise TransitionError("another_transition_is_running") from None
        if operating:
            require(os.fstat(dirfd).st_uid == os.geteuid() and not (os.fstat(dirfd).st_mode & 0o022),
                    "unexpected_runtime_directory_owner_or_mode")
            service_state(scripts, True)
        states = file_state(scripts, manifest)
        for name in MODULES:
            check_cache(scripts / name)
        desired = "before" if action == "rollback" else "after"
        pending = {name for name in MODULES if states[name] != desired}
        candidates = {}
        for name in sorted(pending):
            path = scripts / name
            source, _ = regular_bytes(path)
            candidates[name] = calculate(path, source, desired, hunks[name])
            require(checksum(candidates[name]) == manifest[name][desired], "candidate_digest_mismatch")
        if action == "check" or not pending:
            return states

        def replace(name):
            if name in pending:
                install_one(scripts, name, candidates[name], manifest[name][states[name]], dirfd)

        callers = sorted(MODULES - {BASE_MODULE})
        if action == "install":
            replace(BASE_MODULE)
            if pending & set(callers):
                await_old_processes(scripts, operating, timeout)
            for name in callers:
                replace(name)
        else:
            for name in callers:
                replace(name)
            if BASE_MODULE in pending:
                await_old_processes(scripts, operating, timeout)
            replace(BASE_MODULE)
        states = file_state(scripts, manifest)
        require(set(states.values()) == {desired}, "incomplete_transition")
        return states
    finally:
        os.close(dirfd)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("check", "install", "rollback"))
    parser.add_argument("--scripts", required=True, type=Path)
    parser.add_argument("--release-commit", required=True)
    parser.add_argument("--profile", required=True, choices=("operating", "public"))
    parser.add_argument("--wait-seconds", type=float, default=180)
    args = parser.parse_args()
    require(0 <= args.wait_seconds <= 3600, "invalid_drain_time")
    manifest, hunks = registered_release(args.release_commit, args.profile)
    states = transition(args.scripts, manifest, hunks, args.action, args.profile == "operating", args.wait_seconds)
    print(json.dumps({"action": args.action, "before": list(states.values()).count("before"),
                      "after": list(states.values()).count("after"), "release": args.release_commit,
                      "observed_utc": datetime.now(UTC).isoformat()}, sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except TransitionError as exc:
        print(json.dumps({"status": "stopped", "reason": str(exc)}), file=sys.stderr)
        sys.exit(1)
    except (OSError, subprocess.SubprocessError, SyntaxError, KeyError, ValueError) as exc:
        print(json.dumps({"status": "stopped", "reason": "transition_io_or_input_error",
                          "error_type": type(exc).__name__}), file=sys.stderr)
        sys.exit(1)

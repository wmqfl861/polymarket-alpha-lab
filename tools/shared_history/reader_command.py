"""Run the history read API over the center's pre-registered trusted command transport."""
import base64
import gzip
from hashlib import sha256
import json
import os
from pathlib import Path
import shlex
import stat
import subprocess
import sys

from tools.shared_history.read_gateway import read_request


SETTINGS = Path.home() / ".config/pm-sports-history"
ROLES = {"alpha": "pm_history_alpha_read", "shared": "pm_history_public_read", "peer": "pm_history_peer_read"}


def private_file(path):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC
    with os.fdopen(os.open(path, flags), "rb") as file:
        st = os.fstat(file.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != 0o600:
            raise ValueError("archive binding must be an owner-only regular file")
        return file.read()


def route(fingerprint):
    proc = subprocess.run(["hc", "machine", "ls", "--json"], capture_output=True, timeout=15)
    if proc.returncode:
        raise ConnectionError("registered route directory unavailable")
    matches = [node for node in json.loads(proc.stdout)["machines"]
               if node.get("state") == "connected" and sha256(node["name"].encode()).hexdigest() == fingerprint]
    if len(matches) != 1:
        raise ConnectionError("registered archive route unavailable")
    command = shlex.split(matches[0]["target"])
    if command[0] != "/usr/bin/ssh" or command[-1].startswith("-") or "@" not in command[-1]:
        raise ConnectionError("expected the registered archive SSH route")
    return command


def query(scope, statement):
    settings = json.loads(private_file(SETTINGS / "center.json"))
    secret = private_file(Path(settings["bindings"]) / (scope + ".binding")).decode().strip()
    client = Path(__file__).with_name("psql-stdio.cjs")
    tag = sha256(client.read_bytes()).hexdigest()[:20]
    remote = 'node "D:/Projects/polymarket/shared-sports-pilot/history-tools/psql-' + tag + '.cjs"'
    packet = {"login": ROLES[scope], "binding": secret, "sql": base64.b64encode(statement.encode()).decode()}
    result = subprocess.run(route(settings["route_fingerprint"]) + [remote],
                            input=gzip.compress(json.dumps(packet).encode(), compresslevel=2, mtime=0),
                            capture_output=True, timeout=200)
    if result.returncode:
        raise ConnectionError("archive query failed")
    return gzip.decompress(result.stdout)


def main(scope):
    if scope not in ROLES:
        raise ValueError("unknown installed scope")
    request = json.load(sys.stdin)
    response = read_request(request, scope, lambda statement: query(scope, statement))
    json.dump(response, sys.stdout, ensure_ascii=False)


if __name__ == "__main__":
    try:
        main(sys.argv[1])
    except (OSError, ValueError, KeyError, TypeError, LookupError, subprocess.SubprocessError) as exc:
        print(f"History read failed ({type(exc).__name__})", file=sys.stderr)
        sys.exit(1)

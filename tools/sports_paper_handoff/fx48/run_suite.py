"""Restore hash-locked sports tests into a temporary directory and run them offline."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import shutil
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory

import pytest


HERE = Path(__file__).resolve().parent
FORMATTER_SCRIPT_SHA256 = "bdc32a7270ccad518b733be1034ea7eed6519ed4769743ec39ecae8f4cc24943"


def offline_process(event, arguments):
    if event == "socket.connect" and arguments[0].family != socket.AF_UNIX:
        raise RuntimeError("outside_network_in_offline_suite")
    if event == "subprocess.Popen":
        executable, argv = Path(arguments[0]), arguments[1]
        if executable.name in {"pg_config", "pg_ctl", "initdb"}:
            return
        if (executable.name == "python" and len(argv) == 4 and argv[1:3] == ["-B", "-c"]
                and sha256(argv[3].encode()).hexdigest() == FORMATTER_SCRIPT_SHA256):
            return
        raise RuntimeError("unexpected_process_in_offline_suite")


class RuntimeIsolation:
    @pytest.fixture(autouse=True)
    def block_external_calls(self, monkeypatch):
        import football_store
        import local_weixin_delivery
        import weixin_delivery

        def unexpected(*args, **kwargs):
            raise AssertionError("runtime_database_or_personal_delivery_called")

        monkeypatch.setattr(football_store, "connect", unexpected)
        monkeypatch.setattr(local_weixin_delivery, "_call", unexpected)
        monkeypatch.setattr(weixin_delivery, "core_json", unexpected)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--original-tests", type=Path, required=True)
    parser.add_argument("--runtime-scripts", type=Path, required=True)
    parser.add_argument("--original-runtime-path", type=Path, required=True,
                        help="absolute script directory spelled in the original test files")
    parser.add_argument("--release", choices=["2026-11-27", "2026-11-28-deployed"], required=True)
    args = parser.parse_args()
    runtime = args.runtime_scripts.resolve(strict=True)
    manifest = json.loads((HERE / "test-files.json").read_text())
    deployed = args.release == "2026-11-28-deployed"
    expected_key = "deployed_sha256" if deployed else "corrected_sha256"
    with TemporaryDirectory(prefix="fx48-suite-") as directory:
        work = Path(directory)
        for item in manifest:
            original = args.original_tests / item["path"]
            if sha256(original.read_bytes()).hexdigest() != item["original_sha256"]:
                raise SystemExit(f"original test digest mismatch for {original.name}")
            shutil.copyfile(original, work / original.name)
        patches = ["runtime-tests.patch"]
        if deployed:
            patches.append("deployed-coverage.patch")
        for patch in patches:
            subprocess.run(["git", "apply", "--unidiff-zero", str(HERE / patch)], cwd=work, check=True)
        source_location = str(args.original_runtime_path)
        for item in manifest:
            test = work / item["path"]
            original = test.read_bytes()
            if sha256(original).hexdigest() != item[expected_key]:
                raise SystemExit(f"restored test digest mismatch for {test.name}")
            # Some original tests embed the runtime path used at collection.
            test.write_bytes(original.replace(source_location.encode(), str(runtime).encode()))
        sys.path[:0] = [str(work), str(runtime)]
        sys.addaudithook(offline_process)
        return pytest.main(["-q", "-rs", "--tb=no", "-p", "no:cacheprovider", str(work)],
                           plugins=[RuntimeIsolation()])


if __name__ == "__main__":
    raise SystemExit(main())

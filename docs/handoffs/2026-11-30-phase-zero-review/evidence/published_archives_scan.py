#!/usr/bin/env python3
"""Scan the archives of original public responses added in the reviewed range.

The range adds two .zip files and several .json.gz files that carry original HTTP
bodies.  A line-based scan of the diff cannot see inside them, so this program reads
every member (decompressing .gz members) straight from git objects and counts
  * header or credential words (set-cookie, authorization, forwarding headers,
    password, secret, api key), and
  * strings shaped like public IPv4 addresses.
Only counts are printed.  Nothing is written and nothing is extracted to disk.

Usage: python3 -I published_archives_scan.py <repo_dir> <commit>
"""
from __future__ import annotations

import gzip
import io
import ipaddress
import re
import subprocess
import sys
import zipfile

WORDS = re.compile(rb"(?i)set-cookie|authorization|x-forwarded-for|cf-connecting-ip|remote_addr|"
                   rb"client_ip|x-real-ip|password|secret|api[_-]?key")
ADDRESS = re.compile(rb"(?<![\d.])(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})(?![\d.])")
FILES = (
    "docs/paper-sim/research/market-windows-20261128/cup-club-identities/originals.zip",
    "docs/paper-sim/research/market-windows-20261128/uzbek-club-identities/originals.zip",
    "docs/paper-sim/research/phase-zero-20261128/forward-20261129/increment-1517-originals.json.gz",
    "docs/paper-sim/research/market-windows-20261128/epl-nba-windows-20261129/historical-forward-comparison/epl-forward-heldout-20261129.json.gz",
    "docs/paper-sim/research/market-windows-20261128/epl-nba-windows-20261129/historical-forward-comparison/epl-forward-sample-20261128.json.gz",
    "docs/paper-sim/research/market-windows-20261128/epl-nba-windows-20261129/arsenal-city-missing-levels.json.gz",
    "docs/paper-sim/research/phase-zero-20261128/closing-odds.json.gz",
)


def counts(data: bytes) -> tuple[int, int]:
    addresses = 0
    for match in ADDRESS.finditer(data):
        octets = [int(x) for x in match.groups()]
        if all(x <= 255 for x in octets) and ipaddress.ip_address(".".join(map(str, octets))).is_global:
            addresses += 1
    return len(WORDS.findall(data)), addresses


def main(repo: str, commit: str) -> None:
    print(f"commit={commit}")
    for path in FILES:
        blob = subprocess.run(["git", "-C", repo, "show", f"{commit}:{path}"], capture_output=True, check=True).stdout
        if path.endswith(".zip"):
            archive = zipfile.ZipFile(io.BytesIO(blob))
            members, size, words, addresses = 0, 0, 0, 0
            for info in archive.infolist():
                data = archive.read(info)
                if info.filename.endswith(".gz"):
                    data = gzip.decompress(data)
                members += 1
                size += len(data)
                w, a = counts(data)
                words += w
                addresses += a
        else:
            data = gzip.decompress(blob)
            members, size = 1, len(data)
            words, addresses = counts(data)
        print(f"{path}: members {members}, uncompressed bytes {size}, "
              f"header or credential words {words}, public IPv4-like strings {addresses}")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    main(sys.argv[1], sys.argv[2])

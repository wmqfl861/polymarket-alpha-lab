#!/usr/bin/env python3
"""Scan the compressed files added in the reviewed range.

A line-based scan of the diff cannot see inside .gz and .zip files, so this
program reads every such file added between two commits straight from git
objects (decompressing members) and counts
  * header or credential words (set-cookie, authorization, forwarding headers,
    password, secret, api key),
  * strings shaped like public IPv4 addresses, and
  * strings shaped like e-mail addresses.
Only counts are printed. Nothing is written and nothing is extracted to disk.

Usage: python3 -I published_archives_scan.py <repo_dir> <base_commit> <head_commit>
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
EMAIL = re.compile(rb"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")


def counts(data: bytes) -> tuple[int, int, int]:
    addresses = 0
    for match in ADDRESS.finditer(data):
        octets = [int(x) for x in match.groups()]
        if all(x <= 255 for x in octets) and ipaddress.ip_address(".".join(map(str, octets))).is_global:
            addresses += 1
    return len(WORDS.findall(data)), addresses, len(EMAIL.findall(data))


def main(repo: str, base: str, head: str) -> None:
    names = subprocess.run(["git", "-C", repo, "diff", "--name-only", "--diff-filter=A", base, head],
                           capture_output=True, check=True, text=True).stdout.split("\n")
    files = [n for n in names if n.endswith((".gz", ".zip"))]
    print(f"base={base} head={head} compressed files added: {len(files)}")
    for path in files:
        blob = subprocess.run(["git", "-C", repo, "show", f"{head}:{path}"], capture_output=True, check=True).stdout
        members, size, words, addresses, emails = 0, 0, 0, 0, 0
        if path.endswith(".zip"):
            archive = zipfile.ZipFile(io.BytesIO(blob))
            parts = []
            for info in archive.infolist():
                data = archive.read(info)
                parts.append(gzip.decompress(data) if info.filename.endswith(".gz") else data)
        else:
            parts = [gzip.decompress(blob)]
        for data in parts:
            members += 1
            size += len(data)
            w, a, e = counts(data)
            words += w
            addresses += a
            emails += e
        print(f"{path}: members {members}, uncompressed bytes {size}, header or credential words {words}, "
              f"public IPv4-like strings {addresses}, e-mail-like strings {emails}")


if __name__ == "__main__":
    if len(sys.argv) != 4:
        raise SystemExit(__doc__)
    main(*sys.argv[1:])

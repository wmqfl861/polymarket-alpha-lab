#!/usr/bin/env python3
"""Whole-repository inventory and boundary scans at one commit. Read-only; reads git objects only.

Usage: python3 -I project_inventory.py <repo_dir> <base_commit> <head_commit>

Prints counts and file paths. It never prints a matched line, an address, or a value:
for network hosts it prints the host name of public https URLs found in program files
(no paths, no query strings), and hosts that are bare IP addresses are counted, not shown.
"""
import re
import subprocess
import sys
from collections import Counter, defaultdict

repo, base, head = sys.argv[1:4]


def git(*args):
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, check=True).stdout


names = git("ls-tree", "-r", "--name-only", head).decode().splitlines()
sizes = {}
for line in git("ls-tree", "-r", "-l", head).decode().splitlines():
    meta, path = line.split("\t", 1)
    sizes[path] = int(meta.split()[3]) if meta.split()[3] != "-" else 0

# one cat-file --batch pass over the program files we want to read
wanted = [p for p in names if p.endswith(".py") and not p.startswith("docs/handoffs/")]
proc = subprocess.run(["git", "-C", repo, "cat-file", "--batch"], input="".join(f"{head}:{p}\n" for p in wanted).encode(),
                      capture_output=True, check=True).stdout
texts, pos = {}, 0
for path in wanted:
    end = proc.index(b"\n", pos)
    size = int(proc[pos:end].split()[2])
    texts[path] = proc[end + 1:end + 1 + size].decode("utf-8", "replace")
    pos = end + 1 + size + 1


def lines(path):
    return texts[path].count("\n") if path in texts else 0


def area(path):
    if path.startswith("src/polymarket_alpha_lab/papersim/"):
        rest = path[len("src/polymarket_alpha_lab/papersim/"):]
        return "papersim/" + (rest.split("/")[0] + "/" if "/" in rest else "(top level)")
    if path.startswith("src/polymarket_alpha_lab/project_postgres/"):
        return "project_postgres/"
    if path.startswith("src/polymarket_alpha_lab/"):
        return "first-generation and V1 package (everything else under src/)"
    for prefix in ("tests/", "tools/", "scripts/", "deploy/", "docs/handoffs/", "docs/paper-sim/research/", "docs/paper-sim/design/",
                   "docs/paper-sim/", "docs/", ".github/", "migrations/", "sql/"):
        if path.startswith(prefix):
            return prefix
    return "(repository root)" if "/" not in path else path.split("/")[0] + "/"


print(f"== 1. tracked files at {head[:12]}: {len(names)}; bytes {sum(sizes.values())}")
group = defaultdict(lambda: [0, 0, 0, 0])
for p in names:
    g = group[area(p)]
    g[0] += 1
    g[1] += sizes[p]
    if p.endswith(".py"):
        g[2] += 1
        g[3] += lines(p)
print("  area | files | bytes | python files | python lines")
for key in sorted(group, key=lambda k: (-group[k][3], k)):
    f, b, pf, pl = group[key]
    print(f"  {key} | {f} | {b} | {pf} | {pl}")

print("\n== 2. the strategy line: largest program files under papersim/ (python lines)")
paper = sorted(((lines(p), p) for p in texts if p.startswith("src/polymarket_alpha_lab/papersim/")), reverse=True)
for count, p in paper[:28]:
    print(f"  {count:6d}  {p[len('src/polymarket_alpha_lab/'):]}")

print("\n== 3. tests: files and test functions by the area their name points to")
buckets = Counter()
functions = Counter()
for p in texts:
    if p.startswith("tests/") and p.rsplit("/", 1)[-1].startswith("test_"):
        stem = p.rsplit("/", 1)[-1][5:]
        key = ("papersim" if stem.startswith("papersim") else "research (V1)" if stem.startswith("research") else
               "tools and studies" if stem.startswith(("sports", "euro", "epl", "football", "basketball", "historical", "news", "scottish", "d1"))
               else "other")
        buckets[key] += 1
        functions[key] += len(re.findall(r"^\s*(?:async\s+)?def test_", texts[p], flags=re.M))
for key in sorted(buckets):
    print(f"  {key}: {buckets[key]} files, {functions[key]} test functions")
print(f"  all: {sum(buckets.values())} files, {sum(functions.values())} test functions")

print("\n== 4. files that the standing prohibitions freeze: changed between base and head?")
changed = set(git("diff", "--name-only", base, head).decode().splitlines())
frozen = ["AGENTS.md", "pyproject.toml", "uv.lock",
          "src/polymarket_alpha_lab/papersim/gates.py", "src/polymarket_alpha_lab/papersim/fees.py",
          "src/polymarket_alpha_lab/papersim/risk_policy.py", "src/polymarket_alpha_lab/papersim/pipeline.py",
          "src/polymarket_alpha_lab/papersim/soccer_model.py", "src/polymarket_alpha_lab/papersim/xg.py",
          "src/polymarket_alpha_lab/papersim/nba_model.py", "src/polymarket_alpha_lab/papersim/crypto_model.py",
          "src/polymarket_alpha_lab/papersim/intl_model.py", "src/polymarket_alpha_lab/papersim/euro_soccer_model.py",
          "src/polymarket_alpha_lab/papersim/sports_paper_pricing.py", "src/polymarket_alpha_lab/papersim/sports_paper_portfolio.py",
          "src/polymarket_alpha_lab/papersim/ledger.py", "src/polymarket_alpha_lab/papersim/evaluation.py"]
for p in frozen:
    print(f"  {p}: {'CHANGED' if p in changed else 'unchanged'}" + ("" if p in sizes else " (not present)"))
for prefix in ("deploy/", "src/polymarket_alpha_lab/papersim/optimize/", ".github/", "migrations/"):
    hit = sorted(p for p in changed if p.startswith(prefix))
    print(f"  {prefix}: {len(hit)} changed file(s)" + (": " + ", ".join(hit) if hit else ""))
v1 = sorted(p for p in changed if p.startswith("src/polymarket_alpha_lab/") and not p.startswith(("src/polymarket_alpha_lab/papersim/", "src/polymarket_alpha_lab/project_postgres/")))
print(f"  first-generation and V1 package: {len(v1)} changed file(s)")
deleted = git("diff", "--name-status", "--diff-filter=D", base, head).decode().split()
print(f"  files deleted in the range: {len(deleted) // 2}; files changed in the range: {len(changed)}")
touched_docs = sorted(p for p in changed if p.startswith("docs/paper-sim/research/") and p in set(git('ls-tree', '-r', '--name-only', base).decode().splitlines()))
print(f"  research files that already existed at base and were modified: {len(touched_docs)}" + (": " + ", ".join(touched_docs) if touched_docs else ""))

print("\n== 5. boundary scans over program files (src/, tools/, scripts/; tests and documents excluded)")
program = {p: t for p, t in texts.items() if p.startswith(("src/", "tools/", "scripts/"))}
strategy = {p: t for p, t in program.items() if p.startswith(("src/polymarket_alpha_lab/papersim/", "src/polymarket_alpha_lab/project_postgres/", "tools/", "scripts/"))}
patterns = {
    "signing or wallet libraries (eth_account, web3, py_clob_client, eip712, sign_typed)": r"\b(eth_account|web3|py_clob_client|eip712|sign_typed_data|signTypedData)\b",
    "private-key words (private_key, privateKey, mnemonic, seed phrase)": r"(?i)\b(private_?key|mnemonic|seed[_ ]phrase)\b",
    "order-placement words (post_order, place_order, create_order, submit_order, cancel_order)": r"(?i)\b(post_order|place_order|create_order|submit_order|cancel_order)s?\b",
    "HTTP methods other than GET (.post(, .put(, .delete(, .patch(, method='POST')": r"(\.(post|put|delete|patch)\(|method\s*=\s*[\"'](POST|PUT|DELETE|PATCH)[\"'])",
    "urllib requests that carry a body (data=)": r"urlopen\([^)]*data\s*=|Request\([^)]*data\s*=",
}
for label, pattern in patterns.items():
    rx = re.compile(pattern)
    for scope_name, scope in (("strategy line, tools and scripts", strategy), ("first-generation and V1 package", {p: t for p, t in program.items() if p not in strategy})):
        hits = Counter()
        for p, t in scope.items():
            n = len(rx.findall(t))
            if n:
                hits[p] = n
        top = ", ".join(f"{p.replace('src/polymarket_alpha_lab/', '')} ({n})" for p, n in hits.most_common(6))
        print(f"  {label} | {scope_name}: {sum(hits.values())} matches in {len(hits)} files" + (f" | most: {top}" if hits and scope is strategy else ""))

print("\n== 6. public https hosts named in the strategy line, tools and scripts (host names only)")
hosts = Counter()
bare_ip = 0
for p, t in strategy.items():
    for h in set(re.findall(r"https://([A-Za-z0-9.-]+)", t)):
        if re.fullmatch(r"[0-9.]+", h):
            bare_ip += 1
        else:
            hosts[h.lower().rstrip(".")] += 1
for h, n in hosts.most_common():
    print(f"  {h}: named in {n} file(s)")
print(f"  hosts that are bare IP addresses: {bare_ip} file occurrence(s)")

print("\n== 7. files in the strategy line, tools and scripts that start another program (subprocess) and name a language-model client (codex / claude / openai / anthropic)")
rx = re.compile(r"(?i)\b(codex|claude|openai|anthropic)\b")
starts = re.compile(r"^(import subprocess|from subprocess)|create_subprocess|Popen\(", re.M)
for p, t in sorted(strategy.items()):
    if starts.search(t):
        print(f"  {p.replace('src/polymarket_alpha_lab/', '')}: starts subprocesses; client words: {len(rx.findall(t))}")
print("  (a count of 0 means the file starts other programs, such as git or systemctl, and names no model client)")

print("\n== 8. commits and identities in the range")
log = git("log", "--format=%H%x09%an%x09%ae%x09%cn%x09%ce%x09%P", f"{base}..{head}").decode().splitlines()
domains, authors, merges = Counter(), Counter(), 0
for row in log:
    h, an, ae, cn, ce, parents = row.split("\t")
    domains[ae.rsplit("@", 1)[-1]] += 1
    domains[ce.rsplit("@", 1)[-1]] += 0
    authors[an] += 1
    merges += len(parents.split()) > 1
print(f"  commits: {len(log)}; merges: {merges}; author names: {dict(authors)}; author e-mail domains: {dict(domains)}")

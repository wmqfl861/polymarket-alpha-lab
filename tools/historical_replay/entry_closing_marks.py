"""Measure OPT-20 using frozen ledger rows, locally archived books and read-only study tables."""

import argparse
from collections import Counter, defaultdict
from contextlib import closing
import csv
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from functools import lru_cache
import gzip
from hashlib import file_digest, sha256
import json
import mmap
from pathlib import Path
import re

from polymarket_alpha_lab.papersim import operating_sports_capture
from polymarket_alpha_lab.papersim.football_evidence.collect import RULE
from polymarket_alpha_lab.papersim.sports_focus_archive import Originals
from polymarket_alpha_lab.papersim.store_psycopg import connect_managed, connect_sports_paper_peer
from polymarket_alpha_lab.papersim.strategy_diagnostics import kickoff_week, week_mean

ROOT = Path(__file__).resolve().parents[2]
LEDGER = ROOT / "docs/paper-sim/ledger-snapshots/2026-11-12"
END = datetime.fromisoformat("2026-12-01T11:37:00+00:00")

# The ledger has text IDs for these single games. Require the exact archived Gamma
# slug before binding the alias to its CLOB outcomes, market and fixture start.
ALIASES = {
    "CRY-NOT-O25-20261011": ("5064600", "epl-cry-not-2026-10-11-total-2pt5"),
    "BOU-SUN-SPREAD-M15": ("5314534", "epl-bou-sun-2026-10-18-spread-home-1pt5"),
    "IPS-FOR-O25-OCT23": ("5480977", "epl-ips-not-2026-10-23-total-2pt5"),
    "SUN-LEE-O25-OCT25": ("5596147", "epl-sun-lee-2026-10-25-total-2pt5"),
    "VAL-VIL-O25-OCT24": ("5540140", "lal-val-vil-2026-10-24-total-2pt5"),
}


def clock(value):
    if isinstance(value, datetime):
        stamp = value
    elif isinstance(value, str) and re.fullmatch(r"\d{13}", value):
        stamp = datetime.fromtimestamp(int(value) / 1000, UTC)
    else:
        try:
            stamp = datetime.fromisoformat(str(value))
        except ValueError:
            return None
    return stamp.astimezone(UTC) if stamp.tzinfo is not None else None


def utc(value):
    return value.isoformat() if value is not None else None


def canonical(record):
    return json.dumps(record, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str).encode()


@lru_cache(maxsize=None)
def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def number(x):
    try:
        value = Decimal(str(x))
        return value if value.is_finite() else None
    except (ValueError, InvalidOperation):
        return None


def as_list(obj):
    if isinstance(obj, str) and obj.startswith("["):
        obj = json.loads(obj)
    return obj if isinstance(obj, list) else []


def ladder(levels, side):
    values = []
    for level in levels or []:
        if isinstance(level, dict):
            price, size = level.get("price", level.get("p")), level.get("size", level.get("s"))
        elif isinstance(level, (tuple, list)) and len(level) == 2:
            price, size = level
        else:
            continue
        price, size = number(price), number(size)
        if price is not None and size is not None and size > 0:
            values.append(price)
    return (max if side == "bid" else min)(values, default=None)


def edges(book):
    if isinstance(book.get("bids"), list) and isinstance(book.get("asks"), list):
        return ladder(book["bids"], "bid"), ladder(book["asks"], "ask")
    for bid_key, ask_key in (("top_bids", "top_asks"), ("bids_top10", "asks_top10")):
        if bid_key in book and ask_key in book:
            return ladder(book[bid_key], "bid"), ladder(book[ask_key], "ask")
    if (number(book.get("depth_2c")) or 0) > 0 and (number(book.get("exit_bid_depth_2c")) or 0) > 0:
        return number(book.get("book_best_bid")), number(book.get("book_best_ask"))
    result = []
    for side in ("bid", "ask"):
        walk = book.get(side, book.get(side + "_walk"))
        if isinstance(walk, dict) and (number(walk.get("depth_near2c")) or 0) > 0:
            result.append(number(walk.get("best")))
        elif (number(book.get(side + "_depth_shares")) or 0) > 0:
            result.append(number(book.get("best_" + side)))
        else:
            result.append(None)
    return tuple(result)


def raw_files(root):
    groups = (list(root.glob("round[0-9]*")) + [root/"soccer", root/"nba", root/"intl"])
    files = set()
    for group in groups:
        if not group.is_dir():
            continue
        for pattern in ("*.json", "*.json.gz"):
            files.update(group.glob(pattern))
            files.update((group / "raw").rglob(pattern))
    return sorted((p for p in files if p.is_file() and p.stat().st_size), key=lambda x: (x.stat().st_size, x))


def document(path):
    if path.suffix == ".gz":
        with gzip.open(path, "rb") as stream:
            return json.load(stream)
    return json.loads(path.read_bytes())


def walk(obj):
    if isinstance(obj, list):
        for item in obj:
            yield from walk(item)
    elif isinstance(obj, dict):
        yield obj
        for v in obj.values():
            if isinstance(v, (dict, list)):
                yield from walk(v)


def gamma_objects(path, pattern, ids):
    """Decode only a matching market from large Gamma discovery responses (one reached 879 MiB)."""
    decoder = json.JSONDecoder()
    with path.open("rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as contents:
        for match in pattern.finditer(contents):
            # An exchange market starts with id or $schema then id, before question.
            start = contents.rfind(b"{", max(0, match.start()-500), match.start()+1)
            if start < 0:
                continue
            for size in (8192, 65536, 262144):
                try:
                    obj, _ = decoder.raw_decode(contents[start:start+size].decode("utf-8", "ignore"))
                except ValueError:
                    continue
                if isinstance(obj, dict) and str(obj.get("id")) in ids:
                    yield obj
                break


def find_contracts(root, files, entries):
    wanted = {r["market_id"] for r in entries if r["market_id"].isdigit()}
    pattern = re.compile(rb'"id"\s*:\s*"?(' + b"|".join(s.encode() for s in sorted(wanted)) + rb')"?\s*,')
    by_market = defaultdict(dict)
    for path in files:
        if path.suffix == ".gz":
            objects = walk(document(path))
        else:
            objects = gamma_objects(path, pattern, wanted)
        for row in objects:
            market = str(row.get("id"))
            if market not in wanted or not (row.get("question") or row.get("q")) or not row.get("slug"):
                continue
            condition = row.get("conditionId")
            tokens, labels = as_list(row.get("clobTokenIds") or row.get("tokens")), as_list(row.get("outcomes"))
            if condition is not None and not re.fullmatch("0x[0-9a-fA-F]{64}", str(condition)):
                continue
            if not (len(tokens) == len(labels) == 2 and len(set(tokens)) == 2
                    and all(isinstance(t,str) and t.isdigit() for t in tokens)):
                continue
            info = (condition, tuple(zip(labels, map(str, tokens))), row["slug"], utc(clock(row.get("gameStartTime"))))
            # First receipt in smallest file for each independently observed binding.
            by_market[market].setdefault(info, path)
    for e in entries:
        contracts = by_market[e["market_id"]]
        if e["ledger_market_id"] in ALIASES:
            slug = ALIASES[e["ledger_market_id"]][1]
            contracts = {k: p for k, p in contracts.items() if k[2] == slug}
        unique = {(k[1], k[2]) for k in contracts}
        conditions = {k[0] for k in contracts if k[0]}
        starts = {k[3] for k in contracts if k[3]}
        if e.get("status"):
            continue
        if len(unique) != 1 or len(conditions) > 1:
            e["status"] = "missing_or_conflicting_contract_identity"
            continue
        pairs, slug = unique.pop()
        condition = next(iter(conditions), None)
        labels = {label.lower(): str(token) for label, token in pairs}
        if {"over", "under"} == set(labels):
            # Old decisions sometimes say YES for a purchase of the Under token.
            words = set(re.findall(r"\b(over|under)\b", e["question"].lower()))
            side = next(iter(words)) if len(words) == 1 else None
        elif e["ledger_market_id"] == "BOU-SUN-SPREAD-M15":
            side = next((l for l in labels if "bournemouth" in l), None)
        else:
            side = e["side"].lower()
        source = next((p for k, p in contracts.items() if k[3] in starts and k[0] == condition),
                      next((p for k, p in contracts.items() if k[3] in starts), next(iter(contracts.values()))))
        e.update(condition_id=condition, slug=slug, contract_labels=dict(pairs), token=labels.get(side),
                 outcome=side, identity_source=str(source.relative_to(root)), identity_sha256=digest(source))
        if len(starts) != 1:
            e["status"] = "missing_kickoff" if not starts else "conflicting_kickoff"
            e["kickoff_candidates"] = sorted(starts)
        else:
            e["kickoff"] = starts.pop()
            if not e["token"]:
                e["status"] = "missing_bought_direction"


def retain(e, *, bid, ask, source_at=None, received=None, lower=None, upper=None, source, key, sha, extra=None):
    """Require the exchange time, or a proven acquisition interval wholly within the holding window."""
    bid, ask = number(bid), number(ask)
    if bid is None or ask is None or not 0 < bid < ask < 1:
        return
    opened, kickoff = clock(e["opened_at"]), clock(e.get("kickoff"))
    exchange, receipt = clock(source_at), clock(received)
    lo, hi = (exchange, exchange) if exchange else (clock(lower), clock(upper))
    if not lo or not hi or not kickoff or hi < lo:
        return
    if receipt and (receipt < hi or receipt >= kickoff or receipt > END):
        return
    if not opened < lo <= hi < kickoff or hi > END:
        return
    e["_marks"].append({"from":utc(lo), "to":utc(hi), "exchange_at":utc(exchange), "received_at":utc(receipt),
                        "bid":str(bid), "ask":str(ask), "source":source, "source_key":key,
                        "source_sha256":sha, **(extra or {})})


# These schemes in the archived collector code used different clock conventions. Early
# boards write the result time and log the start. Later boards embed the start and their
# separate, downstream candidate reports supply the finish.
SCAN_LOGS = {
    "round28/raw/scan_full.json":"scan_full_28.log",
    "round32/raw/soccer_scan.json":"scan32.log", "round33/raw/soccer_scan.json":"scan33_soccer.log",
    "round34/raw/soccer_scan.json":"scan34_soccer.log", "round35/raw/soccer_scan.json":"scan35_soccer.log",
    "round36/raw/soccer_scan.json":"scan36_soccer.log", "round37/raw/soccer_scan.json":"scan37_soccer.log",
    "round38/raw/bund_ligue_scan.json":"scan38.log", "round38/raw/epl_champ_scan.json":"scan38_epl_champ.log",
    "round38/raw/seriea_laliga_scan.json":"scan38_seriea_laliga.log",
}
SCAN_REPORTS = {
    "round40/raw/scan.json":"round40/candidates.json", "round41/raw/scan.json":"round41/candidates.json",
    "round43/raw/euro_day_scan.json":"round43/euro_day_candidates.json",
    "round43/raw/euro_night_scan.json":"round43/euro_night_candidates.json",
}


def scan_bounds(root, path, obj):
    rel = str(path.relative_to(root))
    if rel in SCAN_LOGS:
        evidence = path.parent/SCAN_LOGS[rel]
        with evidence.open() as stream:
            first = stream.readline().strip().removeprefix("UTC now: ")
        lo, hi = first, obj["generated_utc"]
    elif rel in SCAN_REPORTS:
        evidence = root/SCAN_REPORTS[rel]
        lo, hi = obj["generated_utc"], document(evidence)["generated_utc"]
    else:
        return None
    if not clock(lo) or not clock(hi) or clock(lo) > clock(hi):
        raise ValueError("Invalid archive scan clock interval: " + rel)
    return lo, hi, {"time_receipt":{"key":str(evidence.relative_to(root)), "sha256":digest(evidence)}}


def board_outcome(row):
    side = str(row.get("side", "")).lower()
    if row.get("kind") == "ml":
        if side in ("home", "away", "draw"):
            return "yes"
        if side in ("home_no", "away_no", "draw_no"):
            return "no"
    return side


def archive_books(root, files, entries):
    by_token = defaultdict(list)
    by_market = defaultdict(list)
    for e in entries:
        if e.get("token") and not e.get("status"):
            by_token[e["token"]].append(e)
            by_market[e["market_id"]].append(e)

    def add(e, book, file, key, *, start=None, end=None, extra=None):
        bid, ask = edges(book)
        source_at = book.get("timestamp") or book.get("ts")
        retain(e, bid=bid, ask=ask, source_at=source_at, lower=start, upper=end, source="prototype_archive",
               key=str(file.relative_to(root))+"#"+key, sha=digest(file), extra=extra)

    # Source exchange clock survives in raw CLOB books and several shortened forms.
    # The source-specific bounded forms below also work when the legacy collector omitted that clock.
    books_marker = re.compile(rb'"(?:asset_id|book|books|side_book|other_book|tok0|clob|ts|book_best_bid)"\s*:')
    for path in files:
        if path.suffix != ".gz":
            with path.open("rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as raw:
                if not books_marker.search(raw):
                    continue
        obj = document(path)
        rel = str(path.relative_to(root))
        bounds = scan_bounds(root, path, obj)
        for row in walk(obj):
            tok = row.get("asset_id") or row.get("token")
            for e in by_token.get(tok, ()) if isinstance(tok, str) else ():
                if ("market" not in row or e["condition_id"] is None or row["market"] == e["condition_id"]):
                    add(e, row, path, e["token"])
                if isinstance(row.get("book"), dict):
                    add(e, row["book"], path, e["token"])
            for token_field, book_field in (("tok","side_book"), ("other","other_book")):
                tok = row.get(token_field)
                if isinstance(tok, str) and tok in by_token and isinstance(row.get(book_field), dict):
                    for e in by_token[tok]:
                        add(e, row[book_field], path, tok)
            market = str(row.get("market_id") or row.get("id") or "")
            for e in by_market.get(market, ()):
                if bounds and "book_best_bid" in row and board_outcome(row) == e["outcome"]:
                    kickoff = row.get("kickoff_utc")
                    if not kickoff or clock(kickoff) == clock(e["kickoff"]):
                        add(e, row, path, market+"/"+e["outcome"], start=bounds[0], end=bounds[1], extra=bounds[2])
                books = row.get("books")
                tokens = as_list(row.get("tokens") or row.get("clobTokenIds"))
                if isinstance(books, dict) and e["token"] in tokens:
                    index = tokens.index(e["token"])
                    book = books.get(f"tok{index}")
                    if isinstance(book, dict):
                        add(e, book, path, market+"/"+str(index))
                # Several held checks retained the per-token request order, price and depth
                # plus start and completion clocks in the same report or its accompanying receipt.
                if not isinstance(books, list) or len(books) != 2 or not all(isinstance(b, dict) for b in books):
                    continue
                labels = [str(l).lower() for l in as_list(row.get("outcomes"))]
                if e["outcome"] not in labels or not row.get("fetched_utc"):
                    continue
                i = labels.index(e["outcome"])
                book = books[i]
                token_matches = (len(tokens) == 2 and tokens[i] == e["token"] and
                                 book.get("token") in (e["token"], e["token"][:16]+"..."))
                if not token_matches and book.get("token_idx") != i:
                    continue
                end = obj.get("generated_utc") if isinstance(obj, dict) else None
                extra = {}
                if bounds:
                    end, extra = bounds[1], bounds[2]
                if rel == "round39/raw/held_fresh.json":
                    receipt = root/"round39/big5_recheck.json"
                    report = document(receipt)
                    if rel not in report["raw_files"]:
                        raise ValueError("Missing held-book completion receipt")
                    end = report["executed_utc"]
                    extra["time_receipt"] = {"key":str(receipt.relative_to(root)), "sha256":digest(receipt)}
                add(e, book, path, market+"/"+str(i), start=row["fetched_utc"], end=end, extra=extra)
        if rel == "round28/raw/held_books_28.json":
            receipt = root/"round28/candidates.json"
            report = document(receipt)
            if report["held_verification_t5h"]["checked_utc"] != obj["checked_utc"]:
                raise ValueError("Held verification completion is not bound to this collection")
            for key, value in obj["positions"].items():
                decision, market = key.split("_")
                for e in by_market.get(market, ()):
                    if e["entry_key"] == decision and e["outcome"] in ("over","yes"):
                        add(e, value["clob"], path, key, start=obj["checked_utc"], end=report["generated_utc"],
                            extra={"time_receipt":{"key":str(receipt.relative_to(root)), "sha256":digest(receipt)}})
    return len(files), sum(p.stat().st_size for p in files)


def read_prototype(root):
    with (LEDGER/"resolutions.csv").open() as stream:
        corrections = {r["market_id"] for r in csv.DictReader(stream) if r["evidence"].startswith("RECORDING ERROR:")}
    with (LEDGER/"decisions.csv").open() as stream:
        rows = list(csv.DictReader(stream))
    entries = []
    for row in rows:
        mid = row["market_id"]
        market_id = ALIASES.get(mid, (mid,))[0]
        e = {"entry_key":row["id"], "ledger_market_id":mid, "market_id":market_id, "side":row["side"],
             "question":row["question"], "opened_at":utc(clock(row["ts"])), "entry_price":row["price"],
             "entry_source_sha256":digest(LEDGER/"decisions.csv"), "_marks":[]}
        if mid in corrections:
            e["status"] = "ledger_records_wrong_event_or_contract"
        elif row["team"] not in ("sports_soccer", "sports_other") or mid == "2771335":
            e["status"] = "no_single_game_kickoff"
        entries.append(e)
    if len({r["entry_key"] for r in entries}) != len(entries):
        raise ValueError("Duplicate prototype entry primary key")
    files = raw_files(root)
    find_contracts(root, files, entries)
    count, size = archive_books(root, files, entries)
    return entries, {"files":count,"bytes":size, "decisions_sha256":digest(LEDGER/"decisions.csv"),
                     "resolutions_sha256":digest(LEDGER/"resolutions.csv")}


def operating_marks(conn, position, entry, *, load_runtime_books=True):
    key_fields = ("fixture_key", "fixture_revision", "market_id", "outcome", "kickoff")
    params = tuple(position[k] for k in key_fields)
    contract = conn.execute("""
        SELECT fixture_id, team_ids, league, side, condition_id, token_id, rule
        FROM football_notify.football_forward_contract
        WHERE (fixture_key, fixture_revision, market_id, outcome, kickoff) = (%s,%s,%s,%s,%s)
        """, params).fetchone()
    if not contract or (contract["token_id"], contract["condition_id"]) != (entry["token"], entry["condition_id"]):
        raise ValueError("Operating entry not bound to its original fixture and contract")
    if position["sport"] != "football" or contract["rule"] != RULE:
        raise ValueError("Unexpected sport or contract rule in fixed ledger range")
    entry.update(fixture_id=contract["fixture_id"], team_ids=contract["team_ids"], league=contract["league"])
    for table, selection in (
        ("football_forward_close", "observed_at AS quote_at, evidence->>'received_at' AS received, price, price_basis"),
        ("football_forward_observation", "book_observed_at AS quote_at, evidence->>'book_received_at' AS received,"
         " market_price AS price, market_price_basis AS price_basis"),
    ):
        rows = conn.execute(
            f"SELECT bid_price, ask_price, model_version, evidence, observed_at, {selection} "
            f"FROM football_notify.{table} "
            "WHERE (fixture_key, fixture_revision, market_id, outcome, kickoff) = (%s,%s,%s,%s,%s) "
            "AND observed_at <= %s ORDER BY observed_at, model_version", (*params, END)).fetchall()
        for raw in rows:
            evidence = raw["evidence"]
            if (evidence.get("token_id"), evidence.get("condition_id")) != (entry["token"], entry["condition_id"]):
                continue
            if table == "football_forward_observation" and not (
                evidence.get("fixture_id") == contract["fixture_id"] and evidence.get("rule") == RULE
                and evidence.get("book_has_two_sides") and evidence.get("direct_contract_verified")
            ):
                continue
            if table == "football_forward_close":
                if (raw["price_basis"] != "clob_midpoint" or
                    abs((raw["bid_price"] + raw["ask_price"])/2 - raw["price"]) > 1e-12):
                    raise ValueError("Closing book contradicts its registered midpoint")
            if raw["quote_at"] and clock(raw["received"]) and raw["quote_at"] <= position["opened_at"] < clock(raw["received"]):
                entry["delayed_pre_entry_captures"] += 1
            if not clock(raw["received"]):
                continue
            original = {k:position[k] for k in key_fields} | dict(raw)
            retain(entry, bid=raw["bid_price"], ask=raw["ask_price"], source_at=raw["quote_at"],
                   received=raw["received"], source=table, key=raw["model_version"]+"/"+utc(raw["observed_at"]),
                   sha=sha256(canonical(original)).hexdigest(), extra={"digest_type":"canonical_joined_row"})

    if not load_runtime_books:
        return
    count = 0
    for row in conn.execute("""
        SELECT response_sha256, raw_body, first_received_at FROM football_notify.paper_book_response
        WHERE first_received_at > %s AND first_received_at < %s AND first_received_at <= %s
        ORDER BY first_received_at, response_sha256
        """, (position["opened_at"],position["kickoff"],END)):
        raw = bytes(row["raw_body"])
        if sha256(raw).hexdigest() != row["response_sha256"]:
            raise ValueError("Operating original body digest mismatch")
        count += 1
        runtime_mark(entry, raw, row["first_received_at"], row["response_sha256"])
    entry["operating_raw_batches_checked"] = count


def runtime_mark(entry, raw, received_at, digest):
    if entry["token"].encode() in raw:
        raw_batch(entry, json.loads(raw), received_at, "paper_book_response", digest)


def raw_batch(entry, obj, received, source, body_sha, receipt_sha=None):
    books = obj if isinstance(obj, list) else [obj]
    matches = [b for b in books if isinstance(b, dict) and b.get("asset_id") == entry["token"]]
    if len(matches) != 1 or matches[0].get("market") != entry["condition_id"]:
        return
    book = matches[0]
    bid, ask = edges(book)
    extra = {"digest_type":"response_bytes"}
    if receipt_sha:
        extra["receipt_sha256"] = receipt_sha
    retain(entry, bid=bid, ask=ask, source_at=book.get("timestamp"), received=received,
           source=source, key=entry["token"], sha=body_sha, extra=extra)


def study_marks(conn, entries, originals=None):
    originals = originals or Originals(conn)
    for entry in entries:
        refs = originals.references(
            "fetched_at > %s AND fetched_at < %s AND fetched_at <= %s AND "
            "convert_from(content,'UTF8')::jsonb #> '{request,body}' @> %s::jsonb",
            (clock(entry["opened_at"]),clock(entry["kickoff"]),END,json.dumps([{"token_id":entry["token"]}]))
        )
        checked = 0
        for ref, receipt in refs:
            request = receipt["request"]
            if request["method"] != "POST" or request["url"] != operating_sports_capture.pm.CLOB_BASE_URL+"/books":
                continue
            checked += 1
            ids = [item["token_id"] for item in request["body"]]
            if len(set(ids)) != len(ids) or entry["token"] not in ids:
                raise ValueError("Ambiguous research book request")
            _, body = originals.response(ref)
            raw_batch(entry, body, ref["received_at"], "study_book_response",
                      ref["sha256"], ref["receipt_sha256"])
        entry["study_bound_batches_checked"] = checked


def read_operating(study, *, runtime_books=None, study_originals=Originals):
    entries = []
    with connect_sports_paper_peer(read_only=True) as conn, conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        rows = conn.execute("""
            SELECT restart_key, sport, fixture_key, fixture_revision, market_id, outcome, kickoff,
                   opened_at, price, condition_id, token_id FROM football_notify.sports_portfolio_position
            WHERE opened_at <= %s ORDER BY opened_at, market_id, fixture_key
            """, (END,)).fetchall()
        for p in rows:
            primary = [p[k] for k in ("restart_key","sport","fixture_key")]
            e = {"entry_key_sha256":sha256(canonical(primary)).hexdigest(), "market_id":p["market_id"],
                 "condition_id":p["condition_id"], "token":p["token_id"], "outcome":p["outcome"],
                 "opened_at":utc(p["opened_at"]), "kickoff":utc(p["kickoff"]), "entry_price":str(p["price"]),
                 "fixture_revision":p["fixture_revision"], "entry_source_sha256":sha256(canonical(dict(p))).hexdigest(),
                 "delayed_pre_entry_captures":0, "_marks":[]}
            operating_marks(conn, p, e, load_runtime_books=runtime_books is None)
            entries.append(e)
    if runtime_books is not None:
        runtime_books.fill(entries, END, runtime_mark)
    if len({e["entry_key_sha256"] for e in entries}) != len(entries):
        raise ValueError("Duplicate operating entry primary key")
    with closing(connect_managed(study)) as conn:
        conn.read_only = True
        with conn.transaction():
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            study_marks(conn, entries, study_originals(conn))
    return entries


def summarize(rows):
    items = []
    for e in rows:
        marks = e.pop("_marks")
        unique = {canonical(x):x for x in marks}.values()
        e["verified_post_entry_observations"] = len(unique)
        if not unique:
            e.setdefault("status", "no_verified_later_two_sided_quote")
            continue
        frontier = max(clock(x["from"]) for x in unique)
        last = [x for x in unique if clock(x["to"]) >= frontier]
        prices = {(Decimal(x["bid"]),Decimal(x["ask"])) for x in last}
        if len(prices) != 1:
            e["status"] = "latest_clock_tie_or_overlap_with_different_prices"
            e["conflicting_last_quotes"] = sorted(last,key=canonical)
            continue
        # Prefer a wire-body reference over its derived observation at an identical timestamp.
        ranked = sorted(last, key=lambda x: (clock(x["from"]), x.get("digest_type") == "response_bytes",
                                             bool(x.get("exchange_at")), x["source"], x["source_key"]))
        bid, ask = prices.pop()
        midpoint = (bid+ask)/2
        clv = midpoint - Decimal(e["entry_price"])
        e.update(status="measured", last_quote=ranked[-1], midpoint=str(midpoint), signed_clv_per_share=str(clv))
        items.append((kickoff_week(e["kickoff"]),float(clv)))
    blocks = [w for w,_ in items]
    coverage = len(items) / len(rows) if rows else None
    return {"entries":len(rows), "covered":len(items), "coverage":coverage,
            "assessment":"可评估" if coverage is not None and coverage >= 0.8 else "无法评估",
            "status_counts":dict(sorted(Counter(r["status"] for r in rows).items())),
            "signed_clv_per_share":week_mean(items,blocks)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prototype-archive", required=True, type=Path)
    parser.add_argument("--study", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--runtime-books", choices=("origin", "center"), default="origin")
    parser.add_argument("--study-books", choices=("origin", "center"), default="origin")
    args = parser.parse_args()
    from tools.historical_replay.book_history_inputs import RuntimeBooks, StudyPolymarketOriginals

    frozen, inventory = read_prototype(args.prototype_archive)
    operating = read_operating(args.study, runtime_books=RuntimeBooks() if args.runtime_books == "center" else None,
                               study_originals=StudyPolymarketOriginals if args.study_books == "center" else Originals)
    summary = {"as_of_utc":utc(END), "registration":"afb28e2c0a09836a8b812bd7feb34bbe6b20d018",
               "frozen_prototype":summarize(frozen), "cny_small_stake":summarize(operating),
               "prototype_source_inventory":inventory, "unit":"closing midpoint minus booked purchase price per share"}
    rows = canonical({"frozen_prototype":frozen,"cny_small_stake":operating})+b"\n"
    output = args.output/"entry-closing-rows.json.gz"
    compressed = gzip.compress(rows,mtime=0)
    summary["rows_file"] = output.name
    summary["rows_file_sha256"] = sha256(compressed).hexdigest()
    output.write_bytes(compressed)
    (args.output/"entry-closing-summary.json").write_text(json.dumps(summary,ensure_ascii=False,indent=2)+"\n")


if __name__ == "__main__":
    main()

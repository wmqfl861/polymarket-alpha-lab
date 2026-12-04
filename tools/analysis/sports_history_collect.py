"""Collect one registered CLOB trace per settled token, recording originals before decoding."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import HTTPSConnection, RemoteDisconnected
from pathlib import Path
import sys
from threading import Event, Lock
from urllib.parse import urlsplit

from tools.analysis import polymarket_public_history as http
from tools.analysis import sports_history_contracts as contracts
from tools.analysis import sports_history_inventory as inventory


class PriceConnection:
    """Reuse one TLS connection for the registered public price endpoint."""

    def __init__(self, stopped, dispatch):
        self.stopped = stopped
        self.dispatch = dispatch
        self.connection = HTTPSConnection(urlsplit(http.PRICES).hostname, timeout=15)

    def stop(self):
        with self.dispatch:
            self.stopped.set()

    def open(self, request, timeout):
        url = urlsplit(request.full_url)
        if (url.scheme, url.netloc, url.path, request.method) != (
            "https",
            self.connection.host,
            "/prices-history",
            "GET",
        ):
            raise ValueError("Unexpected historical price endpoint")
        with self.dispatch:
            if self.stopped.is_set():
                raise InterruptedError("Collection stopped")
            self.connection.request(
                "GET", url.path + "?" + url.query, headers=dict(request.header_items())
            )
        response = self.connection.getresponse()
        response.url = request.full_url
        return response

    def close(self):
        self.connection.close()


def capture_prices(root):
    with closing(inventory.connect_managed(root)) as connection:
        reader = inventory.ArchivedReader(connection, collect=False)
        if inventory.endpoint(http.PRICES) in reader.rejected:
            previous = reader.rejected[inventory.endpoint(http.PRICES)]
            raise http.Rejected(
                previous["status"], {"receipt_sha256": previous["receipt_sha256"]}
            )
        rows, _, pages, _ = contracts.catalog(reader)
        pending = sorted(
            {contracts.price_url(row) for row in rows} - set(reader.receipts)
        )
    print(
        f"archived_catalog_pages={len(pages)} eligible_tokens={len(rows)} pending_traces={len(pending)}",
        flush=True,
    )
    jobs = iter(pending)
    lock = Lock()
    dispatch = Lock()
    stopped = Event()
    completed = 0

    def consume():
        nonlocal completed
        with (
            closing(inventory.connect_managed(root)) as connection,
            closing(PriceConnection(stopped, dispatch)) as opener,
        ):
            while not stopped.is_set():
                with lock:
                    url = next(jobs, None)
                if url is None:
                    break
                started = http._utc_now()
                try:
                    http.fetch_and_archive(connection, url, opener=opener, on_stop=opener.stop)
                except (
                    TimeoutError,
                    RemoteDisconnected,
                    ConnectionResetError,
                    BrokenPipeError,
                ) as error:
                    if stopped.is_set():
                        return
                    opener.connection.close()
                    http.archive_transport_gap(
                        connection, url, started, type(error).__name__
                    )
                    continue
                except InterruptedError:
                    if stopped.is_set():
                        return
                    raise
                except Exception:
                    opener.stop()
                    raise
                with lock:
                    completed += 1
                    if completed % 1000 == 0:
                        print(f"new_archived_traces={completed}", flush=True)

    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [pool.submit(consume) for _ in range(6)]
        errors = [
            future.exception() for future in futures if future.exception() is not None
        ]
    if errors:
        raise next((err for err in errors if isinstance(err, http.Rejected)), errors[0])
    return completed


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study-root", type=Path, required=True)
    try:
        count = capture_prices(parser.parse_args().study_root)
    except http.Rejected as exc:
        print(
            f"stopped_http={exc.status} receipt={exc.evidence['receipt_sha256']}",
            flush=True,
        )
        sys.exit(2)
    print(f"completed_traces={count}", flush=True)

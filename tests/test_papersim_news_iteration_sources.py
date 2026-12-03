"""Captured club feed shapes and the real registered transport's refusal behavior."""

from collections import Counter
from datetime import UTC, datetime, timedelta
from email.message import Message
from hashlib import sha256
from io import BytesIO
from urllib.error import HTTPError
from xml.sax.saxutils import escape

import pytest

from polymarket_alpha_lab.papersim import euro_soccer_store as transport
from polymarket_alpha_lab.papersim import news_iteration_sources as sources
from polymarket_alpha_lab.papersim.news_iteration import make_packet

AT = datetime(2026, 11, 30, 5, tzinfo=UTC)
DUNDEE, HEARTS = sources.FEEDS["dundee-fc"][0], sources.FEEDS["hearts-fc"][0]


def archived(raw, received=AT):
    return transport.ArchivedResponse(
        None, received, sha256(raw).hexdigest(), raw, sha256(received.isoformat().encode() + raw).hexdigest()
    )


def test_keyword_audit_counts_only_whole_body_matches_in_the_actual_excerpt():
    body = "injury " + "x" * 360 + " fitness"
    feed = archived(rss(rss_item(body=body)))
    [original] = sources.articles("dundee-fc", feed, all_versions=True)
    [audit] = sources.articles("dundee-fc", feed, all_versions=True, diagnostics=True)
    assert audit["id"] == original["id"] and audit["quote"] == original["quote"]
    assert (audit["body_keyword_hits"], audit["hits_in_excerpt"], audit["hits_outside_excerpt"]) == (2, 1, 1)
    assert "body_keyword_hits" not in original


def rss_item(title="First team training", published="Sat, 28 Nov 2026 22:45:42 +0000", body=None):
    if body is None:
        body = "<p>The manager confirmed the senior defender was ruled out.</p>"
    return (
        "<item><title>" + escape(title) + "</title><link>https://dundeefc.co.uk/news/update/</link>"
        '<guid isPermaLink="false">https://dundeefc.co.uk/?p=7</guid>'
        "<pubDate>" + published + "</pubDate><description>Tickets</description>"
        "<content:encoded><![CDATA[" + body + "]]></content:encoded></item>"
    )


def rss(*items):
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">'
        "<channel><title>Dundee Football Club</title>" + "".join(items) + "</channel></rss>"
    ).encode()


def atom_entry(
    title="Club update",
    published="2026-11-29T20:26:49+00:00",
    updated="2026-11-29T20:26:58+00:00",
    html="<p>The captain resumed <strong>training</strong>.</p>",
):
    return (
        "<entry><id>tag:shopify.com,2005:Article/100</id><title>" + escape(title) + "</title>"
        "<published>" + published + "</published><updated>" + updated + "</updated>"
        '<link rel="alternate" type="text/html" href="https://www.heartsfc.co.uk/blogs/news/team-update"/>'
        '<content type="html">' + escape(html) + "</content></entry>"
    )


def atom(*entries):
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<feed xmlns="http://www.w3.org/2005/Atom"><title>Heart of Midlothian</title>'
        + "".join(entries)
        + "</feed>"
    ).encode()


@pytest.mark.parametrize(
    ("name", "raw", "needle"),
    [
        (
            "dundee-fc",
            rss(rss_item(), rss_item(title="Ticket availability", body="<p>Three tickets are left.</p>")),
            "ruled out",
        ),
        (
            "hearts-fc",
            atom(atom_entry(), atom_entry(title="Injury news", html="<p>Store opening times only.</p>")),
            "training",
        ),
    ],
)
def test_structured_full_body_and_receipt_produce_only_material_background(name, raw, needle):
    response = archived(raw)
    [article] = sources.articles(name, response)
    assert article["scope"] == "club_background" and article["source"] == name
    assert article["id"].startswith("club/" + name + "/")
    assert needle in article["quote"] and "<" not in article["quote"] and len(article["quote"]) <= 360
    assert article["raw_sha256"] == response.sha256 and article["receipt_sha256"] == response.receipt_sha256
    assert datetime.fromisoformat(article["version_received_utc"]) == AT


@pytest.mark.parametrize(
    ("published", "updated"),
    [
        ("2026-12-01T00:00:00+00:00", "2026-12-01T00:01:00+00:00"),
        ("2026-11-29T20:26:49+00:00", "2026-12-01T00:00:00+00:00"),
        ("2026-11-29T20:26:49", "2026-11-29T20:26:58+00:00"),
        ("2026-11-29T20:26:49+00:00", "2026-11-29T20:26:58"),
        ("2026-11-29T20:26:49+00:00", "2026-11-29T20:26:48+00:00"),
    ],
)
def test_source_version_cannot_use_future_naive_or_reversed_editorial_times(published, updated):
    assert (
        sources.articles("hearts-fc", archived(atom(atom_entry(published=published, updated=updated)))) == []
    )


def test_rss_timezone_is_required_and_alternate_timezone_is_canonicalized():
    raw = rss(
        rss_item(published="Sat, 28 Nov 2026 22:45:42 -0000"),
        rss_item(published="Sat, 28 Nov 2026 17:45:42 -0500"),
    )
    [entry] = sources.articles("dundee-fc", archived(raw))
    assert datetime.fromisoformat(entry["published_utc"]) == datetime(2026, 11, 28, 22, 45, 42, tzinfo=UTC)


def test_duplicate_entries_do_not_starve_the_three_distinct_slots_and_date_changes_are_versioned():
    repeated = rss_item()
    also = rss_item(title="Assistant coach", published="Fri, 27 Nov 2026 19:00:37 +0000")
    third = rss_item(title="Academy captain", published="Thu, 26 Nov 2026 12:20:00 +0000")
    raw = rss(repeated, repeated, repeated, also, third)
    first = sources.articles("dundee-fc", archived(raw))
    assert len({e["id"] for e in first}) == 3
    later = sources.articles("dundee-fc", archived(raw, AT + timedelta(days=1)))
    assert [e["id"] for e in first] == [e["id"] for e in later]
    assert first[0]["receipt_sha256"] != later[0]["receipt_sha256"]
    initial = sources.articles("hearts-fc", archived(atom(atom_entry())))[0]
    republished = sources.articles("hearts-fc", archived(atom(atom_entry(published="2026-11-29T20:25:00Z"))))[
        0
    ]
    edited = sources.articles("hearts-fc", archived(atom(atom_entry(updated="2026-11-29T20:29:00Z"))))[0]
    changed_text = sources.articles(
        "hearts-fc", archived(atom(atom_entry(html="<p>The captain missed training.</p>")))
    )[0]
    assert len({entry["id"] for entry in (initial, republished, edited, changed_text)}) == 4


def test_background_enters_analyst_packet_only_after_its_raw_version_was_received():
    response = archived(atom(atom_entry()), AT + timedelta(seconds=3))
    entry = sources.articles("hearts-fc", response)[0]
    feed = {"source": "hearts-fc", "status": "archived", "items": [entry]}
    nba = {"status": "source_unavailable", "coverage": {}, "model_comparison": None, "evidence": []}
    report = {
        "as_of_utc": AT.isoformat(),
        "metrics": {},
        "counts": {},
        "expert_weights": {},
        "predictions": [],
    }
    before = make_packet(report, nba, [feed], {}, available_at=AT)
    after = make_packet(report, nba, [feed], {}, available_at=response.received_at)
    assert entry["id"] not in {e["id"] for e in before["evidence"]}
    assert entry["id"] in {e["id"] for e in after["evidence"]}
    assert before["input_fingerprint"] != after["input_fingerprint"]
    later = archived(response.raw, AT + timedelta(days=1))
    recaptured = feed | {"items": sources.articles("hearts-fc", later)}
    repeated = make_packet(report, nba, [recaptured], {}, available_at=later.received_at)
    assert repeated["input_fingerprint"] == after["input_fingerprint"]


def test_public_contact_prose_is_not_included_in_analyst_evidence():
    notice = rss_item(body="<p>For training ticket availability, email tickets@example.invalid.</p>")
    assert sources.articles("dundee-fc", archived(rss(notice))) == []


class HTTPResponse(BytesIO):
    def __init__(self, body, url, media):
        super().__init__(body)
        self.url = url
        self.status = 200
        self.headers = Message()
        self.headers["Content-Type"] = media + "; charset=UTF-8"
        self.headers["Content-Length"] = str(len(body))

    def geturl(self):
        return self.url


class Opener:
    def __init__(self, failure):
        self.failure = failure
        self.calls = Counter()

    def open(self, request, timeout):
        url = request.full_url
        self.calls[url] += 1
        if url == DUNDEE and self.failure:
            raise HTTPError(url, self.failure, "fixture public HTTP code", Message(), BytesIO(b""))
        if url == DUNDEE:
            return HTTPResponse(rss(rss_item()), url, "application/rss+xml")
        assert url == HEARTS
        return HTTPResponse(atom(atom_entry()), url, "application/atom+xml")


class MemorySlots:
    """Immutable latest/save behavior with the real HTTP boundary and no network."""

    def __init__(self):
        self.slots = {}
        self.clock = AT

    def fetch(self, url, *, max_age):
        assert max_age == timedelta(minutes=5)
        body = transport._download(sources.ClubFeedStore.validate_request(url, None))
        return archived(body, self.clock)

    def save(self, key, document):
        return self.slots.setdefault(key, document)

    def latest(self, key):
        return self.slots.get(key)


@pytest.mark.parametrize("code", [401, 403, 429])
def test_real_wrapped_http_refusal_pauses_only_the_refused_club_without_retry(monkeypatch, code):
    net = Opener(code)
    monkeypatch.setattr(transport, "build_opener", lambda *_: net)
    store = MemorySlots()
    first = sources.club_evidence(store, AT)
    assert first[0]["http_status"] == code and first[0]["items"] == []
    assert first[1]["status"] == "archived" and len(first[1]["items"]) == 1
    same = sources.club_evidence(store, AT + timedelta(minutes=15))
    assert same == first and net.calls == {DUNDEE: 1, HEARTS: 1}
    store.clock += timedelta(days=1)
    next_day = sources.club_evidence(store, store.clock)
    assert next_day[0]["status"] == "paused_after_http_refusal"
    assert next_day[1]["status"] == "archived" and net.calls == {DUNDEE: 1, HEARTS: 2}


def test_temporary_server_failure_does_not_disable_future_daily_collection(monkeypatch):
    net = Opener(503)
    monkeypatch.setattr(transport, "build_opener", lambda *_: net)
    store = MemorySlots()
    first = sources.club_evidence(store, AT)
    assert first[0]["status"] == "source_unavailable" and first[1]["status"] == "archived"
    net.failure = None
    store.clock += timedelta(days=1)
    next_day = sources.club_evidence(store, store.clock)
    assert all(s["status"] == "archived" and len(s["items"]) == 1 for s in next_day)
    assert net.calls == {DUNDEE: 2, HEARTS: 2}


def test_club_recovery_uses_the_retained_refusal_and_keeps_each_daily_slot(monkeypatch):
    net, store = Opener(429), MemorySlots()
    monkeypatch.setattr(transport, "build_opener", lambda *_: net)
    sources.club_evidence(store, AT)
    old = dict(store.slots)
    key = sources.PREFIX + "source-pauses/dundee-fc"
    first = transport.source_status(store, key)
    transport.recover_source(store, key, first["pause_sha256"], "owner approved one further request")
    assert sources.club_evidence(store, AT)[0] == old[sources.PREFIX + "feeds/dundee-fc/" + AT.date().isoformat()]
    store.clock += timedelta(days=1)
    assert sources.club_evidence(store, store.clock)[0]["http_status"] == 429
    second = transport.source_status(store, key)
    assert first["pause_sha256"] != second["pause_sha256"]
    with pytest.raises(ValueError, match="calendar_pause_reference_mismatch"):
        transport.recover_source(store, key, first["pause_sha256"], "older approval")
    assert net.calls == {DUNDEE: 2, HEARTS: 2} and all(store.slots[k] == v for k, v in old.items())


def test_registered_reader_accepts_only_two_exact_read_requests():
    request = sources.ClubFeedStore.validate_request(DUNDEE, None)
    assert request["method"] == "GET" and request["response_media_type"] == "application/rss+xml"
    assert (
        sources.ClubFeedStore.validate_request(HEARTS, None)["response_media_type"] == "application/atom+xml"
    )
    with pytest.raises(ValueError):
        sources.ClubFeedStore.validate_request(DUNDEE + "?page=2", None)
    with pytest.raises(ValueError):
        sources.ClubFeedStore.validate_request(HEARTS, {"anything": "here"})

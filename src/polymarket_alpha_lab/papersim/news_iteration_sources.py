"""Retain and read the two registered free club news feeds for the research analyst."""

from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from hashlib import sha256
from html.parser import HTMLParser
import re
from urllib.error import HTTPError
from xml.etree import ElementTree

from .euro_soccer_store import StudyStore


PREFIX = "news-model-iteration/v1/"
FEEDS = {
    "dundee-fc": ("https://dundeefc.co.uk/feed/", "application/rss+xml"),
    "hearts-fc": ("https://www.heartsfc.co.uk/blogs/news.atom", "application/atom+xml"),
}
ATOM = "{http://www.w3.org/2005/Atom}"
CONTENT = "{http://purl.org/rss/1.0/modules/content/}encoded"
PERSONNEL = re.compile(
    r"\b(injur\w*|suspend\w*|ruled out|team news|availability|fitness|"
    r"recover\w*|doubtful|training|line[ -]?up|rotation)\b", re.I
)
CONTACT = re.compile(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}")


class ClubFeedStore(StudyStore):
    @staticmethod
    def validate_request(url, body):
        for source, media_type in FEEDS.values():
            if url == source and body is None:
                return {"method": "GET", "url": url, "body": None, "response_media_type": media_type}
        raise ValueError("unregistered_club_feed")


class _Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, value):
        self.parts.append(value)


def _time(value):
    if not value:
        return None
    try:
        at = datetime.fromisoformat(value)
    except ValueError:
        try:
            at = parsedate_to_datetime(value)
        except (TypeError, ValueError, OverflowError):
            return None
    return at.astimezone(UTC) if at.tzinfo is not None else None


def articles(source, response):
    """Expose a bounded excerpt from the archived version; no link in the feed is followed."""
    if b"<!DOCTYPE" in response.raw.upper() or b"<!ENTITY" in response.raw.upper():
        raise ValueError("club_feed_unsupported_xml")
    root = ElementTree.fromstring(response.raw)
    if root.tag == "rss":
        rows = [(i.findtext("title"), i.findtext("pubDate"), i.findtext(ATOM + "updated"),
                 i.findtext(CONTENT)) for i in root.findall("./channel/item")]
    elif root.tag == ATOM + "feed":
        rows = [(i.findtext(ATOM + "title"), i.findtext(ATOM + "published"), i.findtext(ATOM + "updated"),
                 i.findtext(ATOM + "content")) for i in root.findall(ATOM + "entry")]
    else:
        raise ValueError("club_feed_unsupported_xml")
    retained = {}
    for title, published, updated, body in rows:
        timestamp = _time(published)
        modified = _time(updated)
        if not title or not body or not timestamp or (updated and not modified):
            continue
        if timestamp > response.received_at or (modified and not timestamp <= modified <= response.received_at):
            continue
        reader = _Text()
        reader.feed(body)
        text = " ".join(" ".join(reader.parts).split())
        match = PERSONNEL.search(text)
        if match is None:
            continue
        start = max(0, match.start() - 100)
        excerpt = text[start : start + 360]
        if CONTACT.search(excerpt) or CONTACT.search(title):
            continue
        version = "\n".join((source, timestamp.isoformat(), modified.isoformat() if modified else "", title, body))
        content_id = sha256(version.encode()).hexdigest()
        retained[content_id] = {
            "id": "club/" + source + "/" + content_id, "source": source, "scope": "club_background",
            "title": title[:150], "quote": excerpt, "published_utc": timestamp.isoformat(),
            "updated_utc": modified.isoformat() if modified else None,
            "version_received_utc": response.received_at.isoformat(),
            "raw_sha256": response.sha256, "receipt_sha256": response.receipt_sha256,
        }
    return sorted(retained.values(), key=lambda r: (r["updated_utc"] or r["published_utc"], r["id"]),
                  reverse=True)[:3]


def club_evidence(store, as_of):
    """One fetch per club per UTC collection day. The analyst cutoff is taken after this returns."""
    result = []
    for name, (url, _) in FEEDS.items():
        key = PREFIX + "feeds/" + name + "/" + as_of.date().isoformat()
        stop = PREFIX + "source-pauses/" + name
        saved = store.latest(key)
        if saved is None:
            paused = store.latest(stop)
            if paused:
                saved = {"source": name, "status": "paused_after_http_refusal", "items": []}
            else:
                try:
                    fetched = store.fetch(url, max_age=timedelta(minutes=5))
                    saved = {"source": name, "status": "archived", "items": articles(name, fetched),
                             "received_utc": fetched.received_at.isoformat(),
                             "raw_sha256": fetched.sha256, "receipt_sha256": fetched.receipt_sha256}
                except (OSError, ValueError, ElementTree.ParseError) as exc:
                    http_status = getattr(exc.__context__, "code", None)
                    if isinstance(exc, HTTPError):
                        http_status = exc.code
                    if http_status in (401, 403, 429):
                        store.save(stop, {"source": name, "status": "paused_after_http_refusal",
                                          "http_status": http_status, "at_utc": as_of.isoformat()})
                    saved = {"source": name, "status": "source_unavailable", "items": [],
                             "http_status": http_status if isinstance(http_status, int) else None}
            saved = store.save(key, saved)
        result.append(saved)
    return result

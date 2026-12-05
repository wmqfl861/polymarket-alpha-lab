"""Resolve the parent and supplementary market events already registered for a fixture."""
from .basketball_study.public_data import numeric_id, rows


def with_registered_root(fixture):
    root_id = fixture.get("root_event_id")
    if root_id in (None, ""):
        return fixture
    root, base = numeric_id(root_id), fixture.get("base_slug")
    if not root or root == "0" or not isinstance(base, str) or not base:
        raise ValueError("invalid registered root event identity")
    events = rows(fixture.get("events"))
    matched = [ref for ref in events if numeric_id(ref.get("id")) == root or ref.get("slug") == base]
    if any(numeric_id(ref.get("id")) != root or ref.get("slug") != base for ref in matched):
        raise ValueError("conflicting registered root event identity")
    if matched:
        return fixture
    return dict(fixture, events=[{"id": root, "slug": base}, *events])


def basketball_market_references(fixture):
    """Return the parent first; an add-on alone cannot establish the status of the game."""
    info = with_registered_root(fixture)
    base = info.get("base_slug")
    if not isinstance(base, str) or not base:
        return ()
    slugs = (base, base + "-more-markets")
    refs = {}
    for ref in rows(info.get("events")):
        slug = ref.get("slug")
        if slug not in slugs:
            continue
        event_id = numeric_id(ref.get("id"))
        if not event_id or event_id == "0" or refs.setdefault(slug, event_id) != event_id:
            raise ValueError("ambiguous registered basketball market event")
    if base not in refs:
        return ()
    if len(set(refs.values())) != len(refs):
        raise ValueError("conflicting registered basketball market event aliases")
    return tuple({"id": refs[slug], "slug": slug} for slug in slugs if slug in refs)

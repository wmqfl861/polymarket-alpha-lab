"""Published aliases for verified Gamma and FotMob men's football club identities."""
from datetime import datetime
from typing import NamedTuple


class Club(NamedTuple):
    gamma_name: str
    provider_id: str
    fotmob_id: str
    published_alias: str
    directory_sha256: str


# Reproduce these rows from the versioned public originals in the cup-club-identities evidence directory.
REGISTERED_AT = datetime.fromisoformat("2026-11-29T03:33:42.209223+00:00")
CLUBS = {
    ("ucl", "147347"): Club("AS Roma", "550", "8686", "Roma",
                            "d002f4d00f2568d8d2b4d414860ce1f6c5bf3ff91a682a19391997a1a2d5437c"),
    ("ucl", "147507"): Club("Lille OSC", "899", "8639", "Lille",
                            "cdaed6b2d2e1f2055a497bca189d479f5c70c75d05eba1f6eae80400a6942ed7"),
    ("ucl", "147576"): Club("Racing Club de Lens", "2368", "8588", "Lens",
                            "a4f13b7a92a9c9f7d2195180f7065fea9f618ec5e777433cfe5441c5d1a55da5"),
    ("uel", "147691"): Club("Sport Lisboa e Benfica", "608", "9772", "Benfica",
                            "6c6445b108a44e66d5846eee93fd91c910410d97b7ceb48f33bbb26c0b4de8cf"),
    ("uel", "147874"): Club("SK Puntigamer Sturm Graz", "840", "10014", "Sturm Graz",
                            "1c202a177353a3f2473f1bb56c813b3f2115f318cb25a22bd474aeb178547338"),
}


# Each Uzbek identity is corroborated by separate historical fixtures against distinct known opponents.
# Recompute the source manifest digest and fixtures with uzbek-club-identities/verify.py.
UZBEK_REGISTERED_AT = datetime.fromisoformat("2026-11-29T12:25:06.972496+00:00")
UZBEK_EVIDENCE = "6b76de9a6498ba93cb57a728b4b3aecfd9e28877ac797b6ee65f9042db412546"
UZBEK_CLUBS = {
    ("uzb1", "3284177"): Club("Navbahor", "40263", "102155", "Navbahor Namangan", UZBEK_EVIDENCE),
    ("uzb1", "3284183"): Club("PFC Sogdiana", "48614", "115129", "Sogdiana", UZBEK_EVIDENCE),
    ("uzb1", "3285097"): Club("AGMK FC", "40268", "115128", "AGMK", UZBEK_EVIDENCE),
    ("uzb1", "3285239"): Club("PFC Nasaf", "34017", "102153", "Nasaf Qarshi", UZBEK_EVIDENCE),
}
REGISTRATION_TIMES = {"ucl": REGISTERED_AT, "uel": REGISTERED_AT, "uzb1": UZBEK_REGISTERED_AT}


def _positive_id(value):
    if type(value) not in (int, str):
        return None
    text = str(value)
    return text if text.isascii() and text.isdecimal() and len(text) <= 19 and text[0] != "0" else None


def registered_sides(info):
    ids = [_positive_id(info.get(side + "_id")) for side in ("home", "away")]
    if None in ids or ids[0] == ids[1] or not info.get("home") or not info.get("away") or info["home"] == info["away"]:
        return {}
    clubs = UZBEK_CLUBS if info["league"] == "uzb1" else CLUBS
    by_side = {}
    for side in ("home", "away"):
        club = clubs.get((info["league"], _positive_id(info.get(side + "_id"))))
        if club is not None and club.gamma_name == info[side]:
            by_side[side] = club
    return by_side


def ordered_event_teams(event, info):
    """The original pregame Gamma event must supply both real IDs, their order and distinct provider IDs."""
    rows = event.get("teams")
    if not isinstance(rows, list) or len(rows) != 2 or any(not isinstance(row, dict) for row in rows):
        return False
    teams = {row.get("ordering"): row for row in rows}
    if set(teams) != {"home", "away"}:
        return False
    provider_ids = set()
    for side, row in teams.items():
        local_id = _positive_id(info.get(side + "_id"))
        provider = _positive_id(row.get("providerId"))
        if (local_id is None or provider is None or row.get("league") != info["league"]
                or row.get("name") != info[side] or _positive_id(row.get("id")) != local_id):
            return False
        proof = info["club_identity_evidence"].get(side)
        if proof is not None and provider != proof["provider_id"]:
            return False
        provider_ids.add(provider)
    return len(provider_ids) == 2

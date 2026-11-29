"""Published football evidence field normalization and team names."""
from datetime import timedelta
import re
import unicodedata

from ..basketball_study.public_data import clean_label, document_digest, number, numeric_id, record, rows, stamp, utc_iso


BOOK_AGE = timedelta(minutes=5)


_DROP_NAME_PARTS = frozenset({"fc", "cf", "afc", "ac", "bc", "us", "sc", "sv", "fsv", "rc", "ca",
                              "fk", "sk", "sco", "1909", "1901", "1", "de", "del", "di", "and"})


_NAME_ALIASES = {
    "az": "az alkmaar", "feyenoord rotterdam": "feyenoord", "psv": "psv eindhoven",
    "nec": "nec nijmegen", "sc cambuur leeuwarden": "cambuur", "cambuur leeuwarden": "cambuur",
    "telstar 1963": "telstar", "fort sittard": "fortuna sittard", "ajax amsterdam": "ajax",
    "brighton hove albion": "brighton", "wolverhampton wanderers": "wolverhampton", "wolves": "wolverhampton",
    "hull city": "hull", "coventry city": "coventry", "ipswich town": "ipswich", "leeds united": "leeds",
    "tottenham hotspur": "tottenham", "man utd": "manchester united", "man city": "manchester city",
    "newcastle united": "newcastle", "west ham united": "west ham", "nottingham forest": "nottingham forest",
    "deportivo alaves": "alaves", "deportivo coruna": "deportivo la coruna", "deportivo a coruna": "deportivo la coruna",
    "real oviedo": "oviedo", "real sociedad futbol": "real sociedad", "club atletico madrid": "atletico madrid",
    "real racing club": "racing santander", "athletic bilbao": "athletic club", "athletic club bilbao": "athletic club",
    "real betis balompie": "real betis",
    "bayern munchen": "bayern munich", "bayer 04 leverkusen": "bayer leverkusen", "rb leipzig": "rasenballsport leipzig",
    "borussia monchengladbach": "borussia m gladbach", "gladbach": "borussia m gladbach", "koln": "cologne",
    "hamburger": "hamburger", "hamburg": "hamburger", "tsg 1899 hoffenheim": "hoffenheim",
    "paderborn 07": "paderborn", "07 elversberg": "elversberg",
    "internazionale milano": "inter", "inter milan": "inter", "internazionale": "inter", "milan": "milan",
    "udinese calcio": "udinese", "sassuolo calcio": "sassuolo", "genoa cfc": "genoa", "frosinone calcio": "frosinone",
    "parma calcio 1913": "parma", "hellas verona": "verona", "stade rennais": "rennes", "stade rennais fc": "rennes",
    "olympique marseille": "marseille", "olympique lyonnais": "lyon", "paris saint germain": "psg",
    "paris sg": "psg", "stade brestois 29": "brest", "stade brestois": "brest", "ogc nice": "nice",
    "angers sco": "angers", "as monaco": "monaco", "losc lille": "lille", "stade reims": "reims",
    "es troyes": "troyes",
    "willem ii tilburg": "willem ii",
}


def team_key(value):
    normalized = unicodedata.normalize("NFKD", clean_label(value)).lower()
    ascii_name = "".join(letter for letter in normalized if not unicodedata.combining(letter))
    words = re.findall(r"[a-z0-9]+", ascii_name)
    name = " ".join(word for word in words if word not in _DROP_NAME_PARTS)
    return _NAME_ALIASES.get(name, name)

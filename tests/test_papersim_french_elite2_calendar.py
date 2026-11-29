from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
from types import SimpleNamespace

import pytest

from polymarket_alpha_lab.papersim import french_elite2_calendar as calendar


MONDAY = date(2026, 11, 30)
LEAGUE = "https://basket.staderochelais.com/les-equipes/elite-2/calendrier-elite-2"
CAPTURED = datetime(2026, 11, 29, tzinfo=UTC)
WEEKDAYS = "Lundi Mardi Mercredi Jeudi Vendredi Samedi Dimanche".split()
MONTHS = "janvier février mars avril mai juin juillet août septembre octobre novembre décembre".split()


def _robin():
    teams = ["C" + chr(65 + n) for n in range(20)]
    rounds = []
    for _ in range(19):
        rounds.append(list(zip(teams[:10], reversed(teams[10:]), strict=True)))
        teams = [teams[0], teams[-1], *teams[1:-1]]
    return rounds + [[(away, home) for home, away in games] for games in rounds]


def _option(n):
    return f"{n}{'re' if n == 1 else 'e'}"


def _row(day, home, away, clock="20:00", status="à venir", *, same_day=False):
    long_date = "=" if same_day else f"{WEEKDAYS[day.weekday()]} {day.day} {MONTHS[day.month-1]} {day.year}"
    cells = [long_date, day.strftime("%d.%m"), "Club " + home, home, "", clock, "", "Club " + away, away, status]
    # Mirror the upstream closing tag on the two date cells.
    return "<tr>" + "".join(f"<td>{value}</{'th' if i < 2 else 'td'}>" for i, value in enumerate(cells)) + "</tr>"


class RoundCalendars:
    def __init__(self):
        self.as_at = CAPTURED
        self.rounds = {}
        self.cached = {}
        self.downloaded = []
        for number, pairs in enumerate(_robin(), 1):
            rows = []
            for index, (home, away) in enumerate(pairs):
                day = date(2026, 9, 1) if number < 12 else date(2027, 4, 30)
                if number in (12, 13, 14):
                    day = date(2026, 12, {12: 4, 13: 8, 14: 11}[number])
                if number == 12 and index == 0:
                    rows.append(_row(date(2026, 11, 3), home, away, "83 - <strong>101</strong>", "Terminé"))
                elif number == 14 and index == 9:
                    rows.append(_row(date(2026, 12, 15), home, away))
                else:
                    rows.append(_row(day, home, away, same_day=index > 1))
            self.rounds[number] = self._html(number, rows)

    @staticmethod
    def _html(number, rows):
        options = "".join(f'<option value="?j={_option(i)}-journee"{" selected" if i == number else ""}>'
                          f'{_option(i)} journée</option>' for i in range(1, 39))
        headers = "".join(f"<th>{s}</th>" for s in ("Date", "Domicile", "Dom.", "Score", "Extérieur", "Ext.", "Statut"))
        return (f'<link rel="canonical" href="{LEAGUE}"><h1>Calendrier Élite 2</h1>'
                '<script>var DrupalAngularConfig={timezone:"Europe\\/Paris"}</script>'
                f'<select class="form-control">{options}</select><table class="leaderboard"><thead><tr>{headers}</tr>'
                f'</thead><tbody>{"".join(rows)}</tbody></table>')

    def fetch(self, url, *, max_age):
        assert calendar.is_calendar_url(url)
        number = 12 if url == LEAGUE else int(url.split("?j=")[1].split("-")[0].rstrip("re"))
        if url not in self.cached or self.as_at >= self.cached[url].received_at + max_age:
            raw = self.rounds[number].encode()
            self.downloaded.append((url, max_age))
            self.cached[url] = SimpleNamespace(raw=raw, sha256=sha256(raw).hexdigest(), received_at=self.as_at,
                                               receipt_sha256=sha256((url + self.as_at.isoformat()).encode()).hexdigest())
        return self.cached[url]


def test_complete_field_moved_fixtures_stable_identity_and_cache_across_ticks():
    site = RoundCalendars()
    week_before, evidence = calendar.read(site, MONDAY - timedelta(weeks=1))
    assert not week_before and len(evidence) == len({r.receipt_sha256 for r in evidence}) == 38
    site.as_at += timedelta(minutes=1)
    games, evidence = calendar.read(site, MONDAY)
    assert len(games) == 9 and len(evidence) == 38
    assert {item["tip"] for item, _ in games} == {datetime(2026, 12, 4, 19, tzinfo=UTC)}
    for game, raw in games:
        assert raw is site.cached[LEAGUE]
        home, away = game["home_names"][1], game["away_names"][1]
        assert (game["id"], game["home_id"], game["away_id"]) == (
            f"bkfr2/2026-2027/{home}-{away}", f"bkfr2/2026-2027/{home}", f"bkfr2/2026-2027/{away}")
        assert game["home_names"][0] == "Club " + home and game["away_names"][0] == "Club " + away
    assert len(calendar.read(site, MONDAY + timedelta(weeks=1))[0]) == 19
    assert len(site.downloaded) == len({url for url, _ in site.downloaded}) == 38
    site.as_at += timedelta(minutes=43)
    calendar.read(site, MONDAY)
    assert 38 < len(site.downloaded) <= 43


@pytest.mark.parametrize(("original", "bad"), [
    ("Europe\\/Paris", "Europe\\/London"), ("Calendrier Élite 2", "Calendrier Espoirs"),
    ("Domicile</th>", "Extérieur</th>"), ("?j=38e-journee", "?j=39e-journee"),
    ("?j=13e-journee\"", "?j=13e-journee\" selected"), ("Mardi 3 novembre", "Lundi 3 novembre"),
    ("03.11", "04.11"), ("novembre 2026", "novembre 2020"),
    ("<td>20:00", "<td>à définir"), ("<td>à venir", "<td>reporté"),
    ("<td>Club CA</td>", "<td>Club changed</td>"), ("<td>CA</td>", "<td>CA?!</td>"),
    ("<td>83 - <strong>101</strong>", "<td>20:00"),
])
def test_unverified_round_fails_closed(original, bad):
    site = RoundCalendars()
    template = site.rounds[12]
    assert original in template
    site.rounds[12] = template.replace(original, bad, 1)
    with pytest.raises(ValueError):
        calendar.read(site, MONDAY)


def test_missing_round_missing_fixture_and_duplicate_ordered_pair_fail_closed():
    site = RoundCalendars()
    del site.rounds[25]
    with pytest.raises(KeyError):
        calendar.read(site, MONDAY)
    site = RoundCalendars()
    site.rounds[17] = site.rounds[17].replace("<tr><td>", "<div><td>", 1)
    with pytest.raises(ValueError):
        calendar.read(site, MONDAY)
    site = RoundCalendars()
    site.rounds[16] = site.rounds[16].split("<tbody>")[0] + "<tbody>" + site.rounds[15].split("<tbody>")[1]
    with pytest.raises(ValueError, match="duplicate"):
        calendar.read(site, MONDAY)


def test_unknown_tip_on_following_local_monday_can_still_belong_to_sunday_utc():
    site = RoundCalendars()
    pair = _robin()[13][9]
    original = _row(date(2026, 12, 15), *pair)
    site.rounds[14] = site.rounds[14].replace(original, _row(date(2026, 12, 7), *pair, clock="00:30"))
    games, _ = calendar.read(site, MONDAY)
    assert games[-1][0]["tip"] == datetime(2026, 12, 6, 23, 30, tzinfo=UTC)
    site.cached.clear()
    site.rounds[14] = site.rounds[14].replace("00:30", "à définir")
    with pytest.raises(ValueError, match="no confirmed time"):
        calendar.read(site, MONDAY)


def test_week_outside_season_and_stale_upcoming_per_source_are_unknown():
    site = RoundCalendars()
    with pytest.raises(ValueError, match="span"):
        calendar.read(site, date(2026, 8, 10))
    site.as_at = datetime(2026, 12, 5, tzinfo=UTC)
    site.cached.clear()
    with pytest.raises(ValueError, match="precedes"):
        calendar.read(site, MONDAY)


def test_cold_refresh_time_budget_yields_gap_and_retains_already_downloaded_rounds(monkeypatch):
    clock = iter([0, 1, 36])
    monkeypatch.setattr(calendar, "monotonic", lambda: next(clock))
    site = RoundCalendars()
    with pytest.raises(ValueError, match="time limit"):
        calendar.read(site, MONDAY)
    assert len(site.downloaded) == len(site.cached) == 2


def test_registration_accepts_only_exact_source_paths_and_one_real_round():
    assert calendar.is_calendar_url(LEAGUE)
    assert all(calendar.is_calendar_url(f"{LEAGUE}/?j={_option(n)}-journee") for n in range(1, 39))
    for url in (LEAGUE + "/", LEAGUE + "?j=1re-journee", LEAGUE + "/?j=1e-journee",
                LEAGUE + "/?j=39e-journee", LEAGUE + "/?j=01re-journee", LEAGUE + "/?j=2e-journee&r=2",
                LEAGUE.replace("https:", "http:"), LEAGUE.replace(".com", ".com.example"), LEAGUE + "#table", None):
        assert not calendar.is_calendar_url(url)

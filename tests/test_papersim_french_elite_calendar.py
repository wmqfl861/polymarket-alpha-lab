from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest

from polymarket_alpha_lab.papersim import french_elite_calendar as calendar

WEEK = date(2026, 11, 30)
TITLES = tuple("ABCDEFGHIJKLMNOP")


def championship(teams=TITLES):
    """Construct a full ordered round robin, including a single isolated UTC-week game."""
    names = list(teams)
    first_half = []
    for _ in range(len(names) - 1):
        first_half.append(list(zip(names[:8], reversed(names[8:]), strict=True)))
        names = [names[0], names[-1], *names[1:-1]]
    rounds = [*first_half, *[[(a, h) for h, a in items] for items in first_half]]
    round_buttons = "".join(
        f'<button data-journee="{i}">J{i}</button>' for i in range(1, 31)
    )
    panels = []
    for number, pairs in enumerate(rounds, 1):
        rendered = []
        for idx, (home, away) in enumerate(pairs):
            ts, local = (
                ("2026-09-26T18:00:00Z", "sam 26 sept.")
                if number < 16
                else ("2027-04-24T18:00:00Z", "sam 24 avr.")
            )
            if number == 3 and idx == 0:
                ts, local = "2026-12-05T19:00:00Z", "sam 05 déc."
            rendered.append(
                f'<div class="v2-rencontre" data-debut="{ts}">'
                f'<div class="v2-rencontre-quand"><span class="v2-rencontre-live" hidden>en cours</span>'
                f"<span>{local}</span><i>20:00</i></div>"
                f'<div class="v2-rencontre-eq"><span class="v2-rencontre-nom">Équipe {home}</span></div>'
                '<div class="v2-rencontre-score"><em>vs</em></div>'
                f'<div class="v2-rencontre-eq est-droite"><span class="v2-rencontre-nom">Équipe {away}</span></div></div>'
            )
        panels.append(f'<div data-panneau-journee="{number}">{"".join(rendered)}</div>')
    standings = "".join(
        f'<li class="v2-cl-ligne"><span class="v2-cl-club"><b>Équipe {team}</b></span></li>'
        for team in teams
    )
    return (
        f'<title>Classement et résultats Betclic ÉLITE - Chorale Roanne</title><link rel="canonical" href="{calendar.CALENDAR_URL}">'
        f'<section data-panneau="classement"><ol>{standings}</ol></section>'
        f'<section data-panneau="calendrier">{round_buttons}{"".join(panels)}</section>'
    )


def read(body, week=WEEK):
    source = SimpleNamespace(raw=body.encode())

    def fetch(url, *, max_age):
        assert url == calendar.CALENDAR_URL
        assert max_age == timedelta(minutes=30)
        return source

    games, references = calendar.read(SimpleNamespace(fetch=fetch), week)
    assert references == [source]
    assert all(r is source for _, r in games)
    return [row for row, _ in games]


def test_source_identity_uses_ordered_names_and_survives_changed_tip_time():
    body = championship()
    (row,) = read(body)
    assert row["tip"] == datetime(2026, 12, 5, 19, tzinfo=UTC)
    assert row["home_names"] == ["Équipe A"]
    assert row["home_id"] != row["away_id"] and row["id"].startswith(
        "roanne-elite/2026/"
    )
    other_week = date(2026, 12, 7)
    revised = body.replace("2026-12-05T19:00:00Z", "2026-12-11T19:00:00Z").replace(
        "sam 05 déc.", "ven 11 déc."
    )
    assert read(revised) == [] and read(body, other_week) == []
    (after,) = read(revised, other_week)
    assert (row["id"], row["home_id"], row["away_id"]) == (
        after["id"],
        after["home_id"],
        after["away_id"],
    )
    assert after["tip"] == datetime(2026, 12, 11, 19, tzinfo=UTC)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("Betclic ÉLITE", "Élite 2"),
        (calendar.CALENDAR_URL, "https://www.chorale-roanne.com/"),
        ('data-panneau-journee="2"', 'data-panneau-journee="1"'),
        ('data-journee="3"', 'data-journee="4"'),
        ("2026-09-26T18:00:00Z", "2025-09-26T18:00:00Z"),
        ("sam 05 déc.", "dim 05 déc."),
        ("sam 05 déc.</span><i>20:00", "sam 05 déc.</span><i>21:00"),
        ('class="v2-rencontre-eq est-droite"', 'class="v2-rencontre-eq"'),
        ('class="v2-rencontre-nom">Équipe P', 'class="v2-rencontre-nom">Équipe F'),
    ],
)
def test_refuses_wrong_identity_incomplete_rounds_and_disagreeing_clocks(old, new):
    with pytest.raises(ValueError):
        read(championship().replace(old, new, 1))


def test_provisional_dates_return_unknown_only_for_overlapping_utc_week():
    body = championship()
    suspect = body.replace('data-debut="2026-12-05T19:00:00Z"', "").replace(
        "<span>sam 05 déc.</span><i>20:00</i>", "<span>Week-end</span><i>du 5 déc.</i>"
    )
    with pytest.raises(ValueError, match="provisional"):
        read(suspect)
    assert read(suspect, date(2026, 12, 7)) == []
    unknown = suspect.replace("du 5 déc.", "à déterminer")
    with pytest.raises(ValueError, match="undated"):
        read(unknown, date(2026, 12, 7))


def test_cancelled_and_postponed_match_keep_distinct_semantics():
    body = championship()
    target = body.index("2026-12-05T19:00:00Z")
    cancelled = body[:target] + body[target:].replace(
        "<em>vs</em>", "<em>Annulé</em>", 1
    )
    assert read(cancelled) == []
    cancelled_date = body.replace("sam 05 déc.", "Annulée")
    assert read(cancelled_date) == []
    conflicting = cancelled.replace(
        'data-debut="2026-12-05T19:00:00Z"',
        'data-debut="2026-12-05T19:00:00Z" data-fini="1" data-score="1"',
    )
    with pytest.raises(ValueError, match="conflicting"):
        read(conflicting)
    postponed = cancelled.replace("Annulé", "Reporté", 1)
    with pytest.raises(ValueError, match="postponed"):
        read(postponed)


def test_week_outside_official_season_and_undated_or_unbounded_teams_are_unknown():
    with pytest.raises(ValueError):
        read(championship(), date(2026, 8, 17))
    with pytest.raises(ValueError):
        read(championship(), date(2026, 12, 1))
    with pytest.raises(ValueError):
        read(championship().replace("<b>Équipe P</b>", "<b>Équipe A</b>"))

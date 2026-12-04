from datetime import UTC, datetime
from hashlib import sha256

import pytest

from tools.historical_replay import europe_basketball_candidates as compare
from tools.historical_replay import europe_candidate_sources as sources


def test_available_boundary_target_and_holdout_are_excluded_from_model_inputs():
    cutoff = datetime(2026, 10, 9, tzinfo=UTC)
    def final(key, ready):
        return {"id": key, "state": "final", "season_year": 2026, "kickoff": "2026-10-08T17:00:00Z",
                "available_at": ready}
    eligible = final("at-cutoff", "2026-10-09T00:00:00Z")
    partly_known = [eligible, final("target", "2026-10-09T00:00:00Z"),
                    final("after", "2026-10-09T00:00:00.000001Z")]
    known, basis = compare.known_at(compare.history_clock(partly_known), "target", cutoff)
    assert known == [eligible]
    assert basis["finals"] == 1 and basis["latest_available_at"].startswith("2026-10-09T00:00:00")
    with pytest.raises(ValueError, match="Unexpected season"):
        compare.history_clock([{**eligible, "season_year": 2025}])


def test_pairwise_losses_exclude_single_arm_rows_but_preserve_their_coverage():
    base = {"kickoff": "2026-11-01T18:00:00Z", "home_score": 90, "away_score": 80}
    old = {"home_win": .5, "total": 165, "margin": 8}
    candidate = {"home_win": .75, "total": 171, "margin": 10}
    sample = [{**base, "old": old, "candidate": candidate}, {**base, "old": old, "candidate": None},
              {**base, "old": None, "candidate": candidate}]
    result = compare.summarize(sample, lambda losses, days: None)
    assert (result["targets"], result["old_available"], result["candidate_available"], result["paired"]) == (3, 2, 2, 1)
    assert result["losses"]["home_brier"]["candidate_minus_old"] == pytest.approx(-.1875)
    assert result["losses"]["home_log_loss"]["candidate_minus_old"] == pytest.approx(-.4054651081081644)
    assert result["losses"]["total_mae"]["candidate_minus_old"] == -4
    assert result["losses"]["margin_mae"]["candidate_minus_old"] == -2
    assert result["losses"]["margin_mae"]["paired_week_ci95"] is None


def test_center_requests_only_registered_season_bodies_and_checks_receipts_before_read():
    import json
    original = json.loads(sources.checked_file(sources.ARCHIVE / "source_manifest.json",
                                               sources.basketball_official.SOURCE_MANIFEST))

    class Reader:
        corrupt = False

        def __init__(self):
            self.requests = []

        def manifest(self, dataset, version, digest):
            files = []
            for path in sources.SEASON_MEMBERS[dataset, version, digest]:
                receipt = original["files"][path.split("/")[-1]]
                files.append({"path": path, "sha256": receipt["sha256"], "bytes": receipt["bytes"]})
            if self.corrupt:
                files[0]["sha256"] = sha256(b"different").hexdigest()
            files.append({"path": "europe-basketball/U2025.json"})
            return {"files": files}

        def read(self, manifest, selected):
            self.requests.extend(item["path"] for item in selected)
            return {item["path"]: b"verified transport body" for item in selected}

    reader = Reader()
    bodies, _ = sources.season_inputs(reader)
    assert len(bodies) == len(reader.requests) == 16
    assert {"U2025.json", "VTB-api-2026.json"}.isdisjoint(bodies)
    reader = Reader()
    reader.corrupt = True
    with pytest.raises(ValueError, match="differs from the original"):
        sources.season_inputs(reader)
    assert reader.requests == []

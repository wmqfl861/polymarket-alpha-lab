"""Verify study declarations and registered assets against the published ordinary installation."""

from hashlib import sha256
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from tools.sports_paper_handoff.fx48.basketball_study.verify_native import declarations, restore_reference


HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3]
PACKAGE = REPO / "src/polymarket_alpha_lab/papersim"
NAMES = {
    "football_learning": "service",
    "football_research": "research",
    "football_domestic_study": "domestic",
    "football_forward": "forward_schema",
    "football_store": "store",
    "football_feed": "inputs",
    "football_model": "domestic_model",
    "football_daily": "calendar",
    "football_totals_calibration": "totals",
}


def verify(reference):
    mapping = json.loads((HERE / "source-map.json").read_bytes())
    assert set(mapping) == set(NAMES)
    pattern_for_import = r"^([ \t]+)import {} as (\w+)[ \t]*$"
    totals = {}
    for old, meta in mapping.items():
        source = reference / meta["source"]
        assert sha256(source.read_bytes()).hexdigest() == meta["published_source_sha256"]
        original = declarations(source)
        moved = REPO / meta["candidate"]
        assert sha256(moved.read_bytes()).hexdigest() == meta["candidate_sha256"]
        registered = set(meta["copied_declarations"])
        additional = {"preflight"} if old == "football_learning" else set()
        dest = declarations(moved)
        assert set(dest) == registered | additional
        for name in sorted(registered):
            expected = original[name]
            for prior, module in NAMES.items():
                expected = re.sub(
                    pattern_for_import.format(prior),
                    r"\1from . import " + module + r" as \2",
                    expected,
                    flags=re.M,
                )
                expected = re.sub(
                    r"^([ \t]+)from " + prior + " import ",
                    r"\1from ." + module + " import ",
                    expected,
                    flags=re.M,
                )
            assert dest[name] == expected, (old, name)
        for name, module in meta["reused_declarations"].items():
            use = PACKAGE / Path(*module.split(".")).with_suffix(".py")
            assert original[name] == declarations(use)[name], (old, module, name)
        totals[old] = {"copied": len(registered), "shared": len(meta["reused_declarations"])}
    return totals


if __name__ == "__main__":
    with TemporaryDirectory(prefix="football-study-source-") as tmp:
        result = verify(restore_reference(Path(tmp) / "reference"))
    print(json.dumps(result, indent=2, sort_keys=True))

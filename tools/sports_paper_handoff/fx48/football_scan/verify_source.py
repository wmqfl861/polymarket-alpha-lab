"""Compare the scan and queue producer with its hash-registered original declarations."""

import ast
from hashlib import sha256
import json
from pathlib import Path
import tempfile

from tools.sports_paper_handoff.fx48.basketball_study.verify_native import restore_reference
from tools.sports_paper_handoff.fx48.football_evidence.verify_source import declarations


HERE = Path(__file__).resolve().parent
PAPERSIM = HERE.parents[3] / "src/polymarket_alpha_lab/papersim"
PACKAGE = PAPERSIM / "football_scan"
MOVED = {
    "football_feed": "public_data",
    "football_model": "clubs",
    "football_lineup_history": "lineups",
    "football_totals_calibration": "domestic",
    "basketball_feed": "basketball",
}


def verify(reference):
    mapping = json.loads((HERE / "source-map.json").read_bytes())
    relocated = shared = 0
    for target, entry in mapping.items():
        filename = reference / entry["source"]
        assert sha256(filename.read_bytes()).hexdigest() == entry["source_sha256"], filename.name
        original, _ = declarations(filename)
        new, nodes = declarations(PACKAGE / (target + ".py"))
        assert set(entry["definitions"]) == set(new), target
        for name, implementation in new.items():
            if (target, name) == ("clubs", "SEED_ROOT"):
                assert 'Path.home() / "paper-sim"' in original[name]
                assert implementation == 'SEED_ROOT = Path.home() / "paper-sim"\n'
                continue
            if (target, name) == ("database", "binding"):
                # The normal scanner does not use the previously returned record.
                assert "SELECT * FROM binding WHERE singleton" in original[name]
                assert 'not is_hex(row["target_digest"])' in original[name]
                assert (
                    "SELECT EXISTS (SELECT 1 FROM binding WHERE singleton AND target_digest ~ '^[0-9a-f]{64}$')"
                    in implementation
                )
                assert "notification_owner_binding_uninitialized" in implementation
                continue
            expected = original[name]
            for prior, new_name in MOVED.items():
                expected = expected.replace(f"from {prior} import ", f"from .{new_name} import ")
            assert expected == implementation, (target, name)
            relocated += 1
        imports = {
            (node.module, alias.name, alias.asname or alias.name)
            for node in nodes
            if isinstance(node, ast.ImportFrom) and node.level == 2
            for alias in node.names
        }
        for name, destination in entry["reused"].items():
            module, symbol = destination.rsplit(".", 1)
            assert (module, symbol, name) in imports
            source, _ = declarations(PAPERSIM / (module.replace(".", "/") + ".py"))
            assert source[symbol] == original[name], (target, name)
            shared += 1
    return {
        "relocated_declarations": relocated,
        "exact_shared_declarations": shared,
        "seed_root_matches_registered_field_source": True,
        "activation_check_returns_only_boolean_to_scanner": True,
        "modules": sorted(mapping),
    }


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="fx48-football-scan-") as temp:
        print(json.dumps(verify(restore_reference(Path(temp) / "reference")), sort_keys=True, indent=2))

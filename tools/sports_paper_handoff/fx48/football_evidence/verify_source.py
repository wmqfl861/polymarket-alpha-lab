"""Verify each relocated or shared football evidence declaration against the published runtime."""

import ast
from hashlib import sha256
import json
from pathlib import Path
import tempfile

from tools.sports_paper_handoff.fx48.basketball_study.verify_native import restore_reference
from tools.sports_paper_handoff.fx57_retained.restore import restore as restore_quote_readers
from tools.sports_paper_handoff.fx48.football_admission.verify_source import verify as verify_admission


HERE = Path(__file__).resolve().parent
PAPERSIM = HERE.parents[3] / "src/polymarket_alpha_lab/papersim"
PACKAGE = PAPERSIM / "football_evidence"
# These are the only changes to the bodies of the original declarations.
MOVED = {
    "football_admission": "..football_admission.policy",
    "football_forward": ".collect",
    "football_model": ".clubs",
    "football_lineup_history": ".lineups",
    "football_research": ".research",
    "football_totals_calibration": ".domestic",
}


def declarations(path):
    source = path.read_text()
    nodes = ast.parse(source).body
    lines = source.splitlines(keepends=True)
    result = {}
    for node in nodes:
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
            names = [node.name]
            start = min([node.lineno, *(dec.lineno for dec in node.decorator_list)])
        elif isinstance(node, ast.Assign):
            names = [
                name.id
                for target in node.targets
                for name in ast.walk(target)
                if isinstance(name, ast.Name) and isinstance(name.ctx, ast.Store)
            ]
            start = node.lineno
        else:
            continue
        result.update(dict.fromkeys(names, "".join(lines[start - 1 : node.end_lineno])))
    return result, nodes


def verify(reference):
    with tempfile.TemporaryDirectory(prefix="fx57-readers-") as tmp:
        corrected = Path(tmp) / "readers"
        restore_quote_readers(reference, corrected)
        quote_source = declarations(corrected / "football_forward.py")[0]["_validated_quote"]
    counts = {}
    reused = 0
    with (HERE / "source-map.json").open() as source_map:
        mapping = json.load(source_map)
    for output_module, row in mapping.items():
        source = reference / row["source"]
        assert sha256(source.read_bytes()).hexdigest() == row["source_sha256"], row["source"]
        original, _ = declarations(source)
        relocated, nodes = declarations(PACKAGE / (output_module + ".py"))
        assert set(row["definitions"]) == set(relocated), output_module
        for name, actual in relocated.items():
            expected = original[name]
            for before, after in MOVED.items():
                expected = expected.replace("from " + before + " import ", "from " + after + " import ")
            if output_module == "collect" and name in ("_insert", "_due_contracts"):
                signature, body = expected.split("\n", 1)
                expected = signature + "\n    sql = sql_composition()\n" + body
            if output_module == "collect" and name == "_validated_quote":
                expected = quote_source
            assert actual == expected, (output_module, name)
        bindings = {
            (node.module, alias.name, alias.asname or alias.name)
            for node in nodes
            if isinstance(node, ast.ImportFrom) and node.level == 2
            for alias in node.names
        }
        for name, origin in row["reused"].items():
            module, symbol = origin.rsplit(".", 1)
            assert (module, symbol, name) in bindings, (output_module, name, "shared import")
            shared, _ = declarations(PAPERSIM / (module.replace(".", "/") + ".py"))
            assert shared[symbol] == original[name], (output_module, name, "shared definition")
            reused += 1
        counts[output_module] = len(relocated)
    return {
        "verified_modules": counts,
        "selected_original_definitions": sum(counts.values()),
        "shared_definitions_checked": reused,
        "football_admission": verify_admission(reference),
    }


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="fx48-football-source-") as tmp:
        restored = restore_reference(Path(tmp) / "reference")
        print(json.dumps(verify(restored), indent=2, sort_keys=True))

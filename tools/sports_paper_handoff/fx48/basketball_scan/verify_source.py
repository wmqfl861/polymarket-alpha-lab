"""Validate the exact copied and shared declarations for the new basketball-only scanner."""

import ast
from hashlib import sha256
import json
from pathlib import Path
import tempfile

from tools.sports_paper_handoff.fx48.basketball_study.verify_native import restore_reference

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
PACKAGE = ROOT / "src/polymarket_alpha_lab/papersim"


def members(path):
    result = {}
    for node in ast.parse(path.read_bytes()).body:
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
            result[node.name] = node
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                for part in ast.walk(target):
                    if isinstance(part, ast.Name) and isinstance(part.ctx, ast.Store):
                        result[part.id] = node
    return result


class RelativeSourceImports(ast.NodeTransformer):
    def __init__(self, names):
        self.names = names

    def visit_Import(self, node):
        if len(node.names) == 1 and node.names[0].name in self.names:
            alias = node.names[0]
            local = self.names[alias.name]
            label = alias.asname or alias.name
            return ast.ImportFrom(
                module=None, names=[ast.alias(name=local, asname=label if local != label else None)], level=1
            )
        return node

    def visit_ImportFrom(self, node):
        if node.level == 0 and node.module in self.names:
            return ast.ImportFrom(module=self.names[node.module], names=node.names, level=1)
        return node


def verify(original_directory, *, providers=PACKAGE):
    mapping = json.loads((HERE / "source-map.json").read_bytes())
    paths = {source: Path(record["filename"]).stem for source, record in mapping.items()}
    counts = {}
    for original_name, info in mapping.items():
        original_path = original_directory / (original_name + ".py")
        moved_path = PACKAGE / "basketball_scan" / info["filename"]
        assert sha256(original_path.read_bytes()).hexdigest() == info["source_sha256"]
        assert sha256(moved_path.read_bytes()).hexdigest() == info["new_sha256"]
        original, moved = members(original_path), members(moved_path)
        assert set(moved) == set(info["copied"])
        for name in info["copied"]:
            expected = RelativeSourceImports(paths).visit(original[name])
            assert ast.dump(moved[name]) == ast.dump(expected), (original_name, name)
        for name, provider in info["shared"].items():
            target = providers / Path(*provider.split(".")).with_suffix(".py")
            actual = members(target)[name]
            want = original[name]
            if (original_name, name) == ("sports_runtime", "college_scan"):
                want = RelativeSourceImports({"basketball_college_forward": "college_forward"}).visit(want)
            elif (original_name, name) == ("basketball_models", "euro_archive"):
                for call in ast.walk(want):
                    if (
                        isinstance(call, ast.Call)
                        and ast.unparse(call.func) == "archived.open"
                        and len(call.args) == 1
                        and ast.unparse(call.args[0]) == "'games.csv'"
                    ):
                        call.keywords = [
                            ast.keyword(arg="name", value=call.args.pop()),
                            ast.keyword(arg="mode", value=ast.Constant(value="r")),
                        ]
            elif (original_name, name) == ("basketball_forward", "_managed_promotion"):
                source = ast.unparse(want).replace(
                    "from football_admission import PROJECT_ROOT, _read_managed_promotion",
                    "from ..football_admission.policy import PROJECT_ROOT, _read_managed_promotion",
                )
                want = ast.parse(source).body[0]
                assignments = [
                    n
                    for n in actual.body
                    if isinstance(n, ast.Assign)
                    and ast.unparse(n) == "PostgresError = store_psycopg.driver_error_type()"
                ]
                assert len(assignments) == 1
                position = actual.body.index(assignments[0])
                want.body.insert(position, assignments[0])
            assert ast.dump(want) == ast.dump(actual), (original_name, name, provider)
        counts[original_name] = {"copied": len(info["copied"]), "shared": len(info["shared"])}
    return counts


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="basketball-scan-reference-") as directory:
        print(json.dumps(verify(restore_reference(Path(directory) / "release")), indent=2, sort_keys=True))

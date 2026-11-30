"""Read the installed capture bindings and scan the project for legacy runtime imports."""

import ast
import importlib
import json
from pathlib import Path

from polymarket_alpha_lab.papersim import operating_sports_calendars, sports_paper_portfolio
from polymarket_alpha_lab.papersim.sports_settlement import models as settlement_models
from tools.sports_market_windows import operating


ROOT = Path(__file__).resolve().parents[3]
SOURCE = ROOT / "src" / "polymarket_alpha_lab" / "papersim"
PACKAGES = (
    "basketball_scan", "basketball_study", "football_admission", "football_evidence",
    "football_scan", "football_study", "sports_settlement",
)

# All top-level module names in the registered historical runtime, including its
# out-of-project entry points. No filesystem access to that runtime is necessary.
FLAT_MODULES = set("""
    basketball_bbl basketball_college basketball_college_forward basketball_feed
    basketball_focus basketball_forward basketball_models basketball_nba_ratings
    basketball_nba_ratings_replay football_admission football_daily football_domestic_study
    football_feed football_focus football_forward football_learning football_legacy
    football_lineup_history football_model football_research football_shortlist football_store
    football_totals_calibration local_weixin_delivery sports_focus sports_paper_pricing
    sports_portfolio sports_runtime weixin_delivery
""".split())
FLAT_LOCATIONS = ("--runtime-scripts", "PAPERSIM_RUNTIME_SCRIPTS", "paper-football-weixin")


def import_names(node):
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
        return [node.module]
    if isinstance(node, ast.Call) and node.args:
        target = node.func
        function_name = target.id if isinstance(target, ast.Name) else getattr(target, "attr", None)
        first = node.args[0]
        if function_name in {"import_module", "__import__"} and isinstance(first, ast.Constant) and isinstance(first.value, str):
            return [first.value]
    return []


def source_files():
    files = set((ROOT / "tools" / "sports_market_windows").rglob("*.py"))
    for name in PACKAGES:
        files.update((SOURCE / name).rglob("*.py"))
    prefixes = ("operating_", "sports_paper_", "sports_capture_windows", "sports_market_coverage_assessment")
    files.update(path for path in SOURCE.glob("*.py") if path.stem.startswith(prefixes))
    return files


def verify():
    modules = {
        "fixed_window_football": operating.football_feed,
        "fixed_window_basketball": operating.basketball_feed,
        "fixed_window_operations_connection": operating.football_store,
        "calendar_domestic": operating_sports_calendars.football_model,
        "calendar_research": operating_sports_calendars.football_research,
        "settlement_nba_variants": settlement_models.ratings,
        "cny_portfolio": sports_paper_portfolio,
        "cny_portfolio_database": sports_paper_portfolio.store,
    }
    for name in PACKAGES:
        modules[name] = importlib.import_module(f"polymarket_alpha_lab.papersim.{name}.__main__")
    origins = {}
    for name, module in modules.items():
        path = Path(module.__file__).resolve()
        if not path.is_relative_to(SOURCE):
            raise ValueError(f"{name} loaded outside the checked-out project packages")
        origins[name] = path.relative_to(ROOT).as_posix()

    tests = set((ROOT / "tests").rglob("*.py"))
    sources = source_files()
    hits = []
    for path in sorted(tests | sources):
        for node in ast.walk(ast.parse(path.read_bytes())):
            reason = None
            if any(name.split(".")[0] in FLAT_MODULES for name in import_names(node)):
                reason = "flat_import"
            elif isinstance(node, ast.Constant) and isinstance(node.value, str) and any(
                location in node.value for location in FLAT_LOCATIONS
            ):
                reason = "flat_location"
            if reason:
                hits.append({"file": path.relative_to(ROOT).as_posix(), "line": node.lineno, "reason": reason})
    return {
        "flat_runtime_imports_or_paths": hits,
        "default_and_migrated_test_modules_scanned": len(tests),
        "fixed_window_and_operating_source_modules_scanned": len(sources),
        "loaded_module_paths": origins,
    }


if __name__ == "__main__":
    report = verify()
    print(json.dumps(report, indent=2))
    raise SystemExit(bool(report["flat_runtime_imports_or_paths"]))

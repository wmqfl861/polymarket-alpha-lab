"""Use the project's CNY ledger source in the hash-locked reconstruction of the sports runtime."""
import ast
import re
from pathlib import Path


def store_primitives(source):
    """Compare only the supplied-session operations used by the ledger."""
    names = {'LOCK_NAMESPACE', 'StoreError', 'timestamp', 'db_now', 'require_relations'}
    selected = {}
    for node in ast.parse(source).body:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef)):
            name = node.name
        elif isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
        else:
            continue
        if name in names:
            selected[name] = ast.get_source_segment(source, node)
    if selected.keys() != names:
        raise ValueError('ledger store primitive missing')
    return selected


def restore_portfolio(scripts: Path, project_src: Path):
    package = project_src / 'polymarket_alpha_lab' / 'papersim'
    portable = (package / 'sports_paper_portfolio.py').read_text()
    canonical_store = (package / 'sports_paper_portfolio_store.py').read_text()
    if store_primitives((scripts / 'football_store.py').read_text()) != store_primitives(canonical_store):
        raise ValueError('ledger store differs from registered runtime')

    # Preserve the historical launcher's own account binding, schema fixture and CLI.
    # The caller subsequently checks the complete generated file against its registered release hash.
    path = scripts / 'sports_portfolio.py'
    field = path.read_text()
    constants, engine = portable[portable.index('OPENING_CASH_FEN = '):].split('class PortfolioError(', 1)
    header = field[:field.index('OPENING_CASH_FEN = ')]
    schema = field[field.index('SCHEMA = """'):field.index('class PortfolioError(')]
    cli = field[field.index('def _present_cny('):]
    # Only the historic CLI supplies a default. The directly importable package requires a key before SQL.
    guard = '    store.require_account_key(restart_key)\n'
    keyed_signatures = r'(?m)^def (?:status|restart|plan|enter|open_positions|statement|settle)\([^)]*\):'

    def with_launcher_default(match):
        signature, substitutions = re.subn(r'\brestart_key\b(?=[,)])', 'restart_key=RESTART_KEY', match[0])
        if substitutions != 1:
            raise ValueError('unexpected ledger key parameter')
        return signature

    if engine.count(guard) != 7:
        raise ValueError('unexpected ledger key checks')
    engine, matches = re.subn(keyed_signatures, with_launcher_default, engine.replace(guard, ''))
    if matches != 7:
        raise ValueError('unexpected ledger launcher signatures')
    path.write_text(header + constants + schema + 'class PortfolioError(' + engine.rstrip() + '\n\n\n' + cli)

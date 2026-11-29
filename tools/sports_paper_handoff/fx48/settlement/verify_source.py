"""Check the sports settlement dispatcher and transitive business functions against the public release."""
import ast
import builtins
from hashlib import sha256
import importlib
import json
from pathlib import Path
import symtable
import tempfile
from types import ModuleType

from tools.sports_paper_handoff.fx48.basketball_study.verify_native import declarations, restore_reference

HERE = Path(__file__).resolve().parent
PACKAGE = HERE.parents[3] / 'src/polymarket_alpha_lab/papersim'
SCHEDULE = PACKAGE / 'sports_settlement'


def source_members(path):
    result = declarations(path)
    text = path.read_text()
    lines = text.splitlines(keepends=True)
    for node in ast.parse(text).body:
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Tuple):
            for target in node.targets[0].elts:
                result[target.id] = ''.join(lines[node.lineno - 1:node.end_lineno])
    return result


def check_global_dependencies(path):
    text = path.read_text()
    tree = symtable.symtable(text, str(path), 'exec')
    defined = {s.get_name() for s in tree.get_symbols() if s.is_assigned() or s.is_imported() or s.is_namespace()}
    remaining = [tree]
    while remaining:
        scope = remaining.pop()
        remaining.extend(scope.get_children())
        for ref in scope.get_symbols():
            if ref.is_global() and ref.is_referenced():
                assert ref.get_name() in defined or hasattr(builtins, ref.get_name()), (path.name, ref.get_name())
    module = importlib.import_module('polymarket_alpha_lab.papersim.sports_settlement.' + path.stem)
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            bound = getattr(module, node.value.id, None)
            if isinstance(bound, ModuleType) and bound.__name__.startswith('polymarket_alpha_lab.'):
                assert hasattr(bound, node.attr), (path.name, node.value.id, node.attr)


def verify(reference):
    mapping = json.loads((HERE / 'source-map.json').read_bytes())
    changes = json.loads((HERE / 'expected-changes.json').read_bytes())
    local, common = {}, {}
    for name, spec in mapping.items():
        original_file = reference / spec['source']
        original_module = original_file.stem
        assert sha256(original_file.read_bytes()).hexdigest() == spec['sha256'], original_file.name
        original = source_members(original_file)
        target_file = SCHEDULE / (name + '.py')
        relocated = source_members(target_file)
        check_global_dependencies(target_file)
        assert set(relocated) == set(spec['declarations']), name
        for symbol, candidate in relocated.items():
            expected = original[symbol]
            for before, after in changes.get(original_module, {}).get(symbol, ()):
                assert expected.count(before) == 1, (name, symbol, 'original replacement')
                expected = expected.replace(before, after)
            assert candidate == expected, (name, symbol)
        for symbol, module in spec['same_declarations_imported_from'].items():
            assert source_members(PACKAGE / (module.replace('.', '/') + '.py'))[symbol] == original[symbol], symbol
        local[name] = len(relocated)
        common[name] = len(spec['same_declarations_imported_from'])
    cache = source_members(PACKAGE / 'basketball_study/cache.py')
    learning = source_members(reference / 'football_learning.py')
    for name in ('cached', 'save_cache'):
        assert cache[name] == learning[name]
    return {'source_files': len(mapping), 'local_declarations': local, 'shared_declarations': common,
            'shared_cache_functions': 2, 'all_normal_globals_resolved': True}


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as work:
        print(json.dumps(verify(restore_reference(Path(work) / 'public')), sort_keys=True, indent=2))

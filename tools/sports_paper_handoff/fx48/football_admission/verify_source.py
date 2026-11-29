"""Verify the exact declarations reused by the ordinary football admission entry."""
from hashlib import sha256
import json
from pathlib import Path
import tempfile

from tools.sports_paper_handoff.fx48.basketball_study.verify_native import declarations, restore_reference


HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3]
PACKAGE = REPO / 'src/polymarket_alpha_lab/papersim/football_admission'
SHARED_DATA = ('clean_label', 'document_digest', 'number', 'numeric_id', 'record', 'rows', 'stamp', 'utc_iso')
ROUTE_CHANGES = {
    '_score_scopes': ('    import football_research as research', '    from . import registry as research'),
    '_declare_studies': ('store.source_cache(connection)', 'source_cache(connection)'),
    '_formal_promotions': ('    try:\n        with store_psycopg.connect_managed',
                           '    PostgresError = store_psycopg.driver_error_type()\n    try:\n        with store_psycopg.connect_managed'),
    # The running installation used this data root for the secondary project DB.
    'PROJECT_ROOT': ('Path(__file__).resolve().parents[4]', 'Path.home() / "polymarket-alpha-lab"'),
}


def replaced(text, before, after):
    assert text.count(before) == 1
    return text.replace(before, after)


def verify(reference):
    reference = Path(reference)
    mapping = json.loads((HERE / 'source-map.json').read_bytes())
    counts = {}
    for name, mapping_row in mapping.items():
        path = reference / mapping_row['source']
        assert sha256(path.read_bytes()).hexdigest() == mapping_row['source_sha256']
        original = declarations(path)
        relocated = declarations(PACKAGE / (name + '.py'))
        assert set(relocated) == set(mapping_row['declarations'])
        for symbol, candidate in relocated.items():
            expected = original[symbol]
            if name == 'policy' and symbol in ROUTE_CHANGES:
                expected = replaced(expected, *ROUTE_CHANGES[symbol])
            assert candidate == expected, (name, symbol)
        counts[name] = len(relocated)
    original_feed = declarations(reference / 'football_feed.py')
    shared = declarations(PACKAGE.parent / 'basketball_study/public_data.py')
    assert all(shared[name] == original_feed[name] for name in SHARED_DATA)
    original_learning = declarations(reference / 'football_learning.py')
    shared_cache = declarations(PACKAGE.parent / 'basketball_study/cache.py')
    assert original_learning['save_cache'] == shared_cache['save_cache']
    services = declarations(PACKAGE / 'service.py')
    assert services['source_cache'] == declarations(reference / 'football_store.py')['source_cache']
    assert services['admission'] == replaced(original_learning['admission'], 'from football_admission import evaluate',
                                              'from .policy import evaluate')
    return {'verified_declarations':counts, 'common_input_functions_reused':len(SHARED_DATA),
            'original_cache_and_entry_functions_compared':3}


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as tmp:
        verified = verify(restore_reference(Path(tmp) / 'reference'))
    print(json.dumps(verified, indent=2, sort_keys=True))

# Existing sports settlement schedule

The existing `sports_runtime.py settle` processes due football and basketball paper positions, collects the professional basketball forward window and result observations, then processes the registered college basketball price window. The ordinary project entry runs these three operations in the original order. Each operation retains the original advisory lock. The paper scope must already exist in the adopted database.

```bash
python -B -m polymarket_alpha_lab.papersim.sports_settlement --check-database
python -B -m polymarket_alpha_lab.papersim.sports_settlement
```

The launcher supplies the existing scope through `PAL_PAPER_ACCOUNT_KEY` and the registered local database binding. Its read-only check verifies 13 business relations, 3 indexes, the existing paper scope and privileges for the individual operations. The account row lock needs update permission on at least one column. The normal business entry also rejects unknown bindings. Project evidence and retained public bytes use the adopted PostgreSQL database.

## Provenance and reproduction

`source-map.json` pins the nine original files and maps local and shared declarations. `expected-changes.json` lists the declaration edits. The original file-level business logic supplies the price windows, scope checks, settlement decisions and ledger economics.

Use the following commands in the repository root with the normal Python environment. The source verifier reconstructs the published source in a temporary directory. The native trial starts an isolated project test cluster. The suite uses synthetic public market bytes, scheduled fixtures and final scores.

```bash
PYTHONPATH=.:src python -B -m tools.sports_paper_handoff.fx48.settlement.verify_source
PYTHONPATH=.:src POLYMARKET_ALPHA_LAB_RUN_NATIVE_PROJECT_POSTGRES=1 \
  POLYMARKET_ALPHA_LAB_NATIVE_PG_PREFIX=/usr/lib/postgresql/18 \
  python -B -m pytest -q tests/test_sports_paper_settlement.py \
    tools/sports_paper_handoff/fx48/settlement/compare_native.py
```

The three private databases start with identical rows. The original CLI receives retained book objects in the first database and the same book keys supplied as plain dictionaries in the second. The third runs the ordinary project CLI with retained objects. Each receives the same frozen public quotes and verified official settlement inputs. The trial runs each schedule twice, then repeats it while another transaction holds all three locks. It also checks immutable positions, another paper scope, a missing market result, a different frozen contract and a malformed basketball signal.

The original price decoder requires a plain dictionary. Its retention layer attaches the response digest and item index to a dictionary subclass. Passing that subclass directly to the old decoder discarded both valid quotes at the college price window. The new public-book reader supplies a copy of the existing JSON keys to the same strict decoder and derives provenance from the original object. The underlying raw response, its two item indices and their canonical book digests can be compared independently.

The trial exercises both sports' resulting payouts, one missing professional forward sample, one verified professional final and one strictly matched college price. Independent formal-promotion access and a professional fixture with full pregame evidence have separate coverage. The native receipt records the exact scope tested.

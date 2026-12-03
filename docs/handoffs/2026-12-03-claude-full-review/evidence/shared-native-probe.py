"""Use the repository's disposable PostgreSQL fixture and simultaneously read the same synthetic publication."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from io import StringIO
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from threading import Barrier
import json
import runpy
import sys

repo=Path.cwd()
regression=runpy.run_path(str(repo/'docs/paper-sim/design/shared-history/test_native.py'))
result={'source_commit':'3b9ead10e95fd0f08084bbff0bbec4f92f8e184e', 'started_utc':datetime.now(UTC).isoformat(),
        'database_scope':'new local socket-only test cluster; synthetic data'}
with regression['cluster'](Path(sys.argv[1])) as setup:
    connect,psql=setup
    with redirect_stdout(StringIO()):
        regression['test_new_version_reuses_proved_originals_without_transfer'](connect,psql)
    result['archived_version_reuse_test']='passed'
    barrier=Barrier(2)
    def read(side):
        with connect('pm_shared_sports_pilot') as conn:
            with conn.transaction():
                conn.execute('SET TRANSACTION READ ONLY')
                conn.execute('SET ROLE sports_share_'+side+'_reader')
                barrier.wait(timeout=5)
                row=conn.execute('SELECT body FROM sports_history.'+side+'_raw WHERE dataset_id=%s AND version=%s',
                                 ('peer-public','first')).fetchone()
                data=bytes(row[0])
                assert data==b'shared source'
                barrier.wait(timeout=5)
                return sha256(data).hexdigest()
    with ThreadPoolExecutor(max_workers=2) as workers:
        observed=list(workers.map(read,['alpha','peer']))
    assert len(set(observed))==1
    result['concurrent_readers']=2
    result['verified_same_body_sha256']=observed[0]
result['finished_utc']=datetime.now(UTC).isoformat()
print(json.dumps(result,indent=2))

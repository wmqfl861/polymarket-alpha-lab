"""Fixed, read-only SQL for a project-scoped archive command. The operator binds the runner."""
import base64
from datetime import datetime
import json


SCOPES = {"alpha": "sports_history.alpha", "peer": "sports_history.peer",
          "shared": "sports_history_access.shared"}


def _text(value):
    # Encode every caller string as a single SQL expression, including arbitrary archived paths.
    if not isinstance(value, str) or not value or "\0" in value or len(value) > 4096:
        raise ValueError("invalid lookup value")
    encoded = base64.b64encode(value.encode()).decode()
    return f"convert_from(decode('{encoded}','base64'),'UTF8')"


def read_request(request, scope, run_sql):
    view = SCOPES[scope]
    op = request["op"]
    allowed = {"op", "as_of"} if op == "list" else {"op", "dataset_id", "version", "as_of"}
    if op == "read":
        allowed.add("paths")
    if op not in {"list", "manifest", "read"} or set(request) - allowed:
        raise ValueError("unknown history operation or field")
    predicates = []
    if "as_of" in request:
        cutoff = request["as_of"]
        if datetime.fromisoformat(cutoff).utcoffset() is None:
            raise ValueError("center publication cutoff requires a time zone")
        predicates.append(f"published_at <= {_text(cutoff)}::timestamptz")
    if op != "list":
        predicates.extend([f"dataset_id = {_text(request['dataset_id'])}", f"version = {_text(request['version'])}"])
    table = view + "_versions"
    if op == "list":
        columns = "batch_id,dataset_id,version,source,publisher,audience,manifest_sha256,file_count,byte_count,published_at"
    elif op == "manifest":
        columns = "manifest_sha256,translate(encode(manifest_bytes,'base64'),chr(10),'') AS manifest_b64,published_at"
    else:
        paths = request["paths"]
        if not isinstance(paths, list) or not 0 < len(paths) <= 128 or len(set(paths)) != len(paths):
            raise ValueError("supply one to 128 unique member paths")
        predicates.append("path IN (" + ",".join(map(_text, paths)) + ")")
        table = view + "_raw"
        columns = ("path,sha256,byte_length AS bytes,receipt_id,source_published_at,publisher_received_at,"
                   "center_received_at,published_at,translate(encode(body,'base64'),chr(10),'') AS body_b64")
    where = " WHERE " + " AND ".join(predicates) if predicates else ""
    order = " ORDER BY path" if op == "read" else " ORDER BY batch_id"
    query = (f"BEGIN TRANSACTION READ ONLY; SET LOCAL statement_timeout='150s'; "
             f"SELECT row_to_json(q) FROM (SELECT {columns} FROM {table}{where}{order}) q; COMMIT;")
    rows = [json.loads(line) for line in run_sql(query).splitlines() if line]
    if op == "manifest":
        if len(rows) != 1:
            raise LookupError("publication unavailable at this scope and cutoff")
        return rows[0]
    if op == "read" and {r["path"] for r in rows} != set(paths):
        raise LookupError("one or more requested objects are unavailable at this cutoff")
    return {"entries": rows}

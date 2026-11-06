"""Regression: api-request-blob transcript lines must not become chat messages."""
import importlib.util, json, sys, tempfile, pathlib, os
HERE = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("ps", HERE / "portal_server.py")
ps = importlib.util.module_from_spec(spec); spec.loader.exec_module(ps)

def _transcript():
    d = pathlib.Path(tempfile.mkdtemp()) / "7f6e5a11-0000-0000-0000-000000000000.jsonl"
    real = {"type": "assistant", "uuid": "u-1", "timestamp": "2026-11-06T17:00:00.000Z",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "hello operator one"}]}}
    blob = {"type": "api-request-blob", "sessionId": "x", "hash": "h",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "hello operator one"}]}}
    d.write_text("\n".join(json.dumps(x) for x in (blob, real, blob)) + "\n")
    return d

def test_blob_lines_ignored():
    msgs = ps._parse_jsonl_messages_from_file(_transcript())
    assert [m["id"] for m in msgs] == ["u-1"], msgs

def test_legacy_polluted_rows_hidden():
    assert ps._BLOB_DUP_ID_RE.match("msg-7f6e5a11-40")
    assert not ps._BLOB_DUP_ID_RE.match("fe66a7db-2082-4602-a362-82433ffafbbc")
    assert not ps._BLOB_DUP_ID_RE.match("portal-1793984997000")

if __name__ == "__main__":
    test_blob_lines_ignored(); test_legacy_polluted_rows_hidden(); print("ok")

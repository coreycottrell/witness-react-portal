"""Guards for the ws_chat re-parse fix (witness-portal-ws-chat-reparse-fix-20261218).

Old behaviour: _parse_all_messages had a 1.0 s TTL cache, shorter than ws_chat's 0.8 s poll
plus expiry, so every poll re-read and re-parsed the WHOLE portal-chat.jsonl (159 MB, 226k
rows, ~0.65 s each, ~52% of a core). These tests fail on that code and pass on the fix.

Run: python3 -m unittest discover -s tests -p 'test_parse_all_incremental.py' -v
(stdlib only; pytest is not installed on this host)
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import portal_server as ps  # noqa: E402


def _row(i, text=None, sender=None, ts=None, rid=None):
    r = {"role": "user", "text": text if text is not None else f"hello {i}",
         "timestamp": ts if ts is not None else 1_000_000 + i, "id": rid or f"portal-{i}"}
    if sender:
        r["sender"] = sender
    return r


def _write(path, rows, mode="w"):
    with open(path, mode) as f:
        for r in rows:
            f.write((r if isinstance(r, str) else json.dumps(r)) + "\n")


def _old_load(path):
    """Reference copy of the pre-fix whole-file loader (malformed non-dict rows skipped
    individually, which is the one deliberate difference: the old code aborted the whole
    load at such a row)."""
    out = []
    with open(path, "r") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                e = json.loads(line)
                t = e.get("text", "").strip()
            except (ValueError, AttributeError):
                continue
            if not t or (len(t) <= 2 and not any(c.isalnum() for c in t)):
                continue
            if ps._BLOB_DUP_ID_RE.match(str(e.get("id", ""))):
                continue
            out.append(e)
    return out


def _old_merge(rows):
    rows = sorted(rows, key=lambda m: m["timestamp"])
    seen = {}
    for i, m in enumerate(rows):
        seen[m["id"]] = i
    return [rows[i] for i in sorted(seen.values())]


class PortalCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp_path = Path(self._tmp.name)
        self.log = self.tmp_path / "portal-chat.jsonl"
        self.log.write_text("")
        self.sessions = []
        for p in (mock.patch.object(ps, "PORTAL_CHAT_LOG", self.log),
                  mock.patch.object(ps, "_get_all_session_log_paths",
                                    lambda max_files=10: list(self.sessions))):
            p.start()
            self.addCleanup(p.stop)
        ps._parse_all_cache.clear()
        if hasattr(ps, "_portal_inc"):
            ps._portal_inc.update(ino=None, off=0, messages=[])
        self.loads = {"n": 0}
        real_loads = json.loads

        def counting_loads(*a, **k):
            self.loads["n"] += 1
            return real_loads(*a, **k)

        p = mock.patch.object(ps.json, "loads", counting_loads)
        p.start()
        self.addCleanup(p.stop)

    def ids(self, last_n=500):
        return [m["id"] for m in ps._parse_all_messages(last_n=last_n)]


class TestParseAllIncremental(PortalCase):
    def test_unchanged_file_is_parsed_once_even_after_ttl(self):
        _write(self.log, [_row(i) for i in range(50)])
        first = ps._parse_all_messages(last_n=200)
        self.assertEqual(self.loads["n"], 50)
        # ws_chat polls every 0.8 s; the old TTL was 1.0 s. Jump the clock far past any TTL.
        real_time = ps.time.time
        with mock.patch.object(ps.time, "time", lambda: real_time() + 3600):
            for _ in range(5):
                again = ps._parse_all_messages(last_n=200)
        self.assertEqual(self.loads["n"], 50, "unchanged file must not be parsed again")
        self.assertEqual(again, first)

    def test_two_back_to_back_polls_parse_once(self):
        _write(self.log, [_row(i) for i in range(20)])
        ps._parse_all_messages(last_n=200)
        import time as _t
        _t.sleep(1.2)  # longer than the old 1.0 s TTL, real time
        ps._parse_all_messages(last_n=200)
        self.assertEqual(self.loads["n"], 20)

    def test_append_parses_only_the_new_rows(self):
        _write(self.log, [_row(i) for i in range(100)])
        ps._parse_all_messages(last_n=500)
        self.assertEqual(self.loads["n"], 100)
        _write(self.log, [_row(100, sender="Russell"), _row(101)], mode="a")
        out = ps._parse_all_messages(last_n=500)
        self.assertEqual(self.loads["n"], 102, "only the 2 appended rows may be parsed")
        self.assertEqual([m["id"] for m in out][-2:], ["portal-100", "portal-101"])
        self.assertEqual(out[-2]["sender"], "Russell")  # operator tag survives

    def test_result_identical_to_old_full_parse_through_appends(self):
        rows = [_row(i, ts=1_000_000 + (i * 7) % 40) for i in range(120)]  # out-of-order ts
        rows[10] = _row(10, text="x")                                      # noise, filtered
        rows[11] = _row(11, text="  ")                                     # blank, filtered
        rows.append(_row(500, rid="msg-0123abcd-7"))                       # blob dup id, filtered
        rows.append(_row(5, text="hello 5 streamed longer", ts=1_000_050, rid="portal-5"))
        _write(self.log, rows[:60])
        ps._parse_all_messages(last_n=500)
        junk = ["", "not json", json.dumps([1, 2]), json.dumps({"text": 5, "id": "q"})]
        _write(self.log, junk + rows[60:], mode="a")
        got = ps._parse_all_messages(last_n=500)
        self.assertEqual(got, _old_merge(_old_load(self.log)))
        self.assertNotIn("msg-0123abcd-7", [m["id"] for m in got])
        self.assertEqual([m for m in got if m["id"] == "portal-5"][0]["text"],
                         "hello 5 streamed longer")

    def test_last_n_window(self):
        _write(self.log, [_row(i) for i in range(30)])
        self.assertEqual(self.ids(last_n=5), [f"portal-{i}" for i in range(25, 30)])

    def test_partial_line_waits_for_newline(self):
        _write(self.log, [_row(0)])
        self.assertEqual(self.ids(50), ["portal-0"])
        full = json.dumps(_row(1))
        with open(self.log, "a") as f:
            f.write(full[:15])  # writer mid-append
        self.assertEqual(self.ids(50), ["portal-0"])
        with open(self.log, "a") as f:
            f.write(full[15:] + "\n")
        self.assertEqual(self.ids(50), ["portal-0", "portal-1"])

    def test_complete_row_without_trailing_newline_is_taken_once(self):
        with open(self.log, "w") as f:
            f.write(json.dumps(_row(0)))  # no newline
        self.assertEqual(self.ids(50), ["portal-0"])
        with open(self.log, "a") as f:
            f.write("\n" + json.dumps(_row(1)) + "\n")
        self.assertEqual(self.ids(50), ["portal-0", "portal-1"])

    def test_truncated_or_replaced_file_resets(self):
        _write(self.log, [_row(i) for i in range(30)])
        self.assertEqual(len(self.ids()), 30)
        _write(self.log, [_row(1000), _row(1001)])  # truncate + rewrite, smaller
        self.assertEqual(self.ids(), ["portal-1000", "portal-1001"])
        new = self.log.with_name("new.jsonl")        # replace by rename: new inode
        _write(new, [_row(i, ts=2_000_000 + i, rid=f"r-{i}") for i in range(40)])
        os.replace(new, self.log)
        self.assertEqual(len(self.ids()), 40)

    def test_missing_file_is_empty_then_recovers(self):
        self.log.unlink()
        self.assertEqual(self.ids(10), [])
        _write(self.log, [_row(1)])
        self.assertEqual(self.ids(10), ["portal-1"])

    def test_session_log_change_invalidates_cache(self):
        _write(self.log, [_row(1)])
        sess = self.tmp_path / "s.jsonl"
        sess.write_text("")
        self.sessions.append(sess)
        ps._parse_all_messages(last_n=50)
        line = {"type": "user", "uuid": "u-1", "timestamp": 1_000_500_000,
                "message": {"role": "user", "content": "hi from the session log"}}
        sess.write_text(json.dumps(line) + "\n")
        self.assertIn("u-1", self.ids(50))


if __name__ == "__main__":
    unittest.main()

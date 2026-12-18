"""ws_chat live push still works with the incremental reader (witness-portal-ws-chat-reparse-fix-20261218).

Opens /ws/chat, checks the initial batch is NOT re-sent as new, appends rows to the portal log
and expects exactly those rows pushed, in order, operator tag intact.
Run: python3 -m unittest discover -s tests -p 'test_ws_chat_push.py' -v
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import portal_server as ps  # noqa: E402

try:
    from starlette.testclient import TestClient
except Exception:  # httpx missing
    TestClient = None


@unittest.skipIf(TestClient is None, "starlette TestClient (httpx) not available")
class TestWsChatPush(unittest.TestCase):
    def test_appended_rows_are_pushed_in_order_with_sender(self):
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "portal-chat.jsonl"
            rows = [{"role": "user", "text": f"old {i}", "timestamp": 1_000_000 + i, "id": f"portal-{i}"}
                    for i in range(5)]
            log.write_text("".join(json.dumps(r) + "\n" for r in rows))
            with mock.patch.object(ps, "PORTAL_CHAT_LOG", log), \
                 mock.patch.object(ps, "_get_all_session_log_paths", lambda max_files=10: []), \
                 mock.patch.object(ps, "_mirror_to_portal_log", lambda m: None):
                ps._parse_all_cache.clear()
                ps._portal_inc.update(ino=None, off=0, messages=[])
                client = TestClient(ps.app)
                with client.websocket_connect(f"/ws/chat?token={ps.BEARER_TOKEN}") as ws:
                    with log.open("a") as f:
                        f.write(json.dumps({"role": "user", "text": "new from Russell", "timestamp": 1_000_100,
                                            "id": "portal-100", "sender": "Russell"}) + "\n")
                        f.write(json.dumps({"role": "assistant", "text": "reply goes here", "timestamp": 1_000_101,
                                            "id": "portal-101"}) + "\n")
                    got = []
                    while len(got) < 2:
                        m = json.loads(ws.receive_text())
                        if m.get("type") == "ping":
                            continue
                        got.append(m)
                self.assertEqual([m["id"] for m in got], ["portal-100", "portal-101"])
                self.assertEqual(got[0]["sender"], "Russell")


if __name__ == "__main__":
    unittest.main()

"""Check commit notifications used by local tracking streams."""
import tempfile
import threading
import unittest
from pathlib import Path

from tomato.store import Store


class StoreTests(unittest.TestCase):
    def test_only_committed_writes_notify_readers(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(str(Path(directory) / "changes.sqlite3"))
            version = store.change_version()
            with self.assertRaises(ValueError):
                with store.transaction() as db:
                    db.execute("INSERT INTO riders VALUES('r',1,1,1,1)")
                    raise ValueError("rollback")
            self.assertEqual(store.change_version(), version)
            self.assertFalse(store.read("SELECT * FROM riders"))

            waiting = threading.Event()
            observed = []

            def reader():
                waiting.set()
                store.wait_for_change(version, 3)
                observed.extend(store.read("SELECT id FROM riders"))

            thread = threading.Thread(target=reader)
            thread.start()
            waiting.wait(timeout=2)
            with store.transaction() as db:
                db.execute("INSERT INTO riders VALUES('r',1,1,1,1)")
            thread.join(timeout=4)
            self.assertFalse(thread.is_alive())
            self.assertEqual(observed, [{"id": "r"}])

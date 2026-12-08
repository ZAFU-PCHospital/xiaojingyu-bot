import importlib.util
from pathlib import Path
import tempfile
import unittest
import uuid


CORE = Path(__file__).resolve().parents[1] / "plugins/astrbot_plugin_whale_features/core.py"
spec = importlib.util.spec_from_file_location("whale_deploy_version_core", CORE)
core = importlib.util.module_from_spec(spec)
spec.loader.exec_module(core)
A, B, C = ("a" * 40, "b" * 40, "c" * 40)


class DeployVersionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "test.db"
        self.store = self.open_store()

    def open_store(self):
        store = core.Store(self.path, muted_github_deploy_sessions=["muted"])
        self.addCleanup(store.db.close)
        return store

    def notices(self):
        return [tuple(row) for row in self.store.db.execute(
            "SELECT origin, state, body FROM outbox ORDER BY rowid"
        )]

    def sample(self, *commits, target="management"):
        for commit in commits:
            self.store.observe_site_version(commit, target)

    def test_transient_invalid_and_unstable_observations_do_not_confirm(self):
        self.sample(None, A, B, None, B, C, B, "b" * 39, B)
        self.assertEqual(self.notices(), [])
        self.sample(B.upper(), B)
        self.assertEqual(self.notices(), [
            ("management", "pending", "【官网版本变更】aaaaaaa → bbbbbbb"),
        ])

    def test_restart_and_repeated_rollbacks(self):
        self.sample(A, B)
        self.store = self.open_store()
        self.sample(B)
        self.assertEqual(self.notices(), [])
        self.sample(B, A, A, B, B)
        self.assertEqual(len(self.notices()), 3)
        self.store = self.open_store()
        self.sample(B, B)
        self.assertEqual(len(self.notices()), 3)

    def test_old_success_keeps_record_without_duplicate_notification(self):
        for status, delivery in [
            ("success", "suppressed"), ("rollback", "suppressed"),
            ("failed", "pending"), ("unknown", "pending"),
        ]:
            payload = {
                "operation_id": str(uuid.uuid4()), "status": status,
                "commit": A, "smoke": "passed",
            }
            self.assertEqual(self.store.deploy(payload, "management")["delivery"], delivery)
            self.assertTrue(self.store.deploy(payload, "management")["duplicate"])
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM deployments").fetchone()[0], 4)

    def test_mute_uses_real_deploy_dispatch_rules(self):
        self.sample(A, B, B, target="muted")
        self.assertEqual(self.notices()[0][:2], ("muted", "suppressed"))
        self.sample(C, C, target=None)
        self.assertEqual(len(self.notices()), 1)
        self.assertEqual(self.store.get(core.Store.SITE_VERSION_KEY)["commit"], C)

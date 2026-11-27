from pathlib import Path
import tempfile
import unittest

from tests.support import load_module


class SRABindingStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "sra_bindings.json"
        self.mod = load_module("StarRailUID/starrailuid_sra/bindings.py")
        self.store = self.mod.SRABindingStore(self.path)

    def test_multi_account_bind_switch_and_persist(self):
        alias1, cfg1 = self.store.allocate_alias_and_config("10001", "大号")
        alias2, cfg2 = self.store.allocate_alias_and_config("10001", None)
        self.assertEqual(alias1, "大号")
        self.assertEqual(cfg1, "sra_10001_大号")
        self.assertEqual(alias2, "账号1")
        self.assertEqual(cfg2, "sra_10001_账号1")

        self.store.bind_account("10001", alias1, cfg1)
        self.store.bind_account("10001", alias2, cfg2)

        # Reload from disk
        reloaded = self.mod.SRABindingStore(self.path)
        accounts, active = reloaded.list_accounts("10001")
        self.assertEqual(len(accounts), 2)
        self.assertEqual(active, "账号1")
        self.assertEqual(reloaded.resolve_account("10001", "1").alias, "大号")
        self.assertEqual(reloaded.resolve_account("10001", "2").alias, "账号1")

        switched = reloaded.switch_account("10001", "1")
        self.assertIsNotNone(switched)
        self.assertEqual(switched.alias, "大号")
        self.assertEqual(reloaded.get_active_account("10001").config_name, cfg1)

    def test_same_alias_across_different_qq_is_isolated(self):
        _, cfg_a = self.store.allocate_alias_and_config("10001", "大号")
        _, cfg_b = self.store.allocate_alias_and_config("20002", "大号")
        self.assertNotEqual(cfg_a, cfg_b)

        self.store.bind_account("10001", "大号", cfg_a)
        self.store.bind_account("20002", "大号", cfg_b)
        self.assertEqual(self.store.get_active_account("10001").config_name, cfg_a)
        self.assertEqual(self.store.get_active_account("20002").config_name, cfg_b)

        owner = self.store.find_owner_by_config(cfg_b)
        self.assertIsNotNone(owner)
        self.assertEqual(owner[0], "20002")

    def test_unbind_updates_active_and_cleans_empty_user(self):
        self.store.bind_account("10001", "大号", "sra_10001_大号")
        self.store.bind_account("10001", "小号", "sra_10001_小号")

        removed = self.store.unbind_account("10001", "小号")
        self.assertIsNotNone(removed)
        self.assertEqual(self.store.get_active_account("10001").alias, "大号")

        self.store.unbind_account("10001", "1")
        accounts, active = self.store.list_accounts("10001")
        self.assertEqual(accounts, [])
        self.assertEqual(active, "")

    def test_corrupt_file_is_handled_gracefully(self):
        self.path.write_text("{broken json", encoding="utf-8")
        accounts, active = self.store.list_accounts("10001")
        self.assertEqual(accounts, [])
        self.assertEqual(active, "")

    def test_auto_daily_requires_valid_cookie_and_preserves_queue_order(self):
        self.store.bind_account("10001", "大号", "sra_10001_大号", cookie_valid=False)
        acc, code = self.store.set_auto_daily("10001", "大号", enabled=True)
        self.assertIsNotNone(acc)
        self.assertEqual(code, "cookie_invalid")
        self.assertEqual(self.store.list_auto_daily_queue(), [])

        self.store.set_cookie_valid("10001", "sra_10001_大号", True)
        self.store.bind_account("20002", "小号", "sra_20002_小号", cookie_valid=True)

        _, code_b = self.store.set_auto_daily("20002", "小号", enabled=True)
        _, code_a = self.store.set_auto_daily("10001", "大号", enabled=True)
        self.assertEqual(code_b, "ok")
        self.assertEqual(code_a, "ok")

        queue = self.store.list_auto_daily_queue()
        self.assertEqual([(qq, item.alias) for qq, item in queue], [("20002", "小号"), ("10001", "大号")])

        self.store.set_cookie_valid("20002", "sra_20002_小号", False)
        valid_queue = self.store.list_auto_daily_queue(only_valid_cookie=True)
        self.assertEqual([(qq, item.alias) for qq, item in valid_queue], [("10001", "大号")])

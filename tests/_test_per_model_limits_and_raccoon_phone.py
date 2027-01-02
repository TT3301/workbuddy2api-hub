"""Regression tests for Issue #217 (per-model daily token limit overrides)
and Issue #255 (Raccoon masked phone extraction, backfill, and display).
"""

import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKEND = os.path.join(ROOT, "backend")
if BACKEND not in sys.path:
    sys.path.insert(0, BACKEND)

import wb_accounts
import wb_raccoon
import wb_settings


class PerModelDailyTokenLimitsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="wb-model-limits-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_settings_clean_persist_and_effective_resolution(self):
        saved = wb_settings.set_model_daily_token_limits(
            self.tmp,
            {
                " hy4flash-free ": 50_000_000,
                "deepseek-v4.1-flash": "200000000",
                "zero-ignored": 0,
                "": 100,
                "bool-ignored": True,
                "neg-ignored": -5,
                "bad\nkey": 999,
            },
        )
        self.assertEqual(
            saved,
            {
                "deepseek-v4.1-flash": 200_000_000,
                "hy4flash-free": 50_000_000,
            },
        )
        self.assertEqual(wb_settings.model_daily_token_limits(self.tmp), saved)
        self.assertEqual(
            wb_settings.effective_model_daily_token_limit(self.tmp, "hy4flash-free", "cn"),
            50_000_000,
        )
        self.assertEqual(
            wb_settings.effective_model_daily_token_limit(self.tmp, "HY4FLASH-FREE", "cn"),
            50_000_000,
        )
        # Falls back to scalar default when model has no override.
        self.assertEqual(
            wb_settings.effective_model_daily_token_limit(self.tmp, "other-model", "cn"),
            0,
        )
        wb_settings.set_model_daily_token_limit(self.tmp, 120_000_000)
        self.assertEqual(
            wb_settings.effective_model_daily_token_limit(self.tmp, "other-model", "cn"),
            120_000_000,
        )
        self.assertEqual(
            wb_settings.effective_model_daily_token_limit(self.tmp, "deepseek-v4.1-flash", "cn"),
            200_000_000,
        )
        # Clearing removes key cleanly.
        self.assertEqual(wb_settings.set_model_daily_token_limits(self.tmp, {}), {})
        self.assertNotIn("model_daily_token_limits", wb_settings.load(self.tmp))

    def test_account_blocks_only_overridden_model_even_when_default_is_zero(self):
        acct = wb_accounts.Account(
            {"uid": "u1", "accessToken": "tok", "refreshToken": "ref", "realm": "cn"}
        )
        pool = wb_accounts.AccountPool(self.tmp)
        pool.accounts = [acct]
        wb_settings.set_model_daily_token_limit(self.tmp, 0)
        wb_settings.set_model_daily_token_limits(
            self.tmp, {"hy4flash-free": 50_000_000, "deepseek-v4.1-flash": 200_000_000}
        )
        pool.apply_model_daily_token_limit(
            per_model={
                "u1": {
                    "hy4flash-free": 50_000_000,
                    "deepseek-v4.1-flash": 80_000_000,
                    "unlisted-model": 999_999_999,
                }
            }
        )
        self.assertTrue(acct.model_token_limit_blocked("hy4flash-free"))
        self.assertFalse(acct.model_token_limit_blocked("deepseek-v4.1-flash"))
        self.assertFalse(acct.model_token_limit_blocked("unlisted-model"))
        self.assertEqual(acct.effective_model_daily_token_limit("HY4FLASH-FREE"), 50_000_000)
        self.assertEqual(
            acct.public()["modelDailyTokenLimits"],
            {"deepseek-v4.1-flash": 200_000_000, "hy4flash-free": 50_000_000},
        )


class RaccoonPhoneTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="wb-raccoon-phone-")
        os.makedirs(wb_raccoon.accounts_path(self.tmp), exist_ok=True)
        self.cfg = dict(wb_raccoon.DEFAULTS)
        self.cfg["accounts_dir"] = self.tmp

    def tearDown(self):
        wb_raccoon.invalidate_pool(self.tmp)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_extract_and_mask_phone(self):
        self.assertEqual(wb_raccoon._extract_phone({"mobile": "13812345678"}), "13812345678")
        self.assertEqual(
            wb_raccoon._extract_phone({"user": {"phone_number": "+8613900001111"}}),
            "+8613900001111",
        )
        self.assertEqual(wb_raccoon._extract_phone({"name": "no-phone"}), "")
        self.assertEqual(wb_raccoon._mask_phone("13812345678"), "138****5678")
        self.assertEqual(wb_raccoon._mask_phone("+8613900001111"), "+86 139****1111")
        self.assertEqual(wb_raccoon._mask_phone("138****5678"), "138****5678")
        self.assertEqual(wb_raccoon._mask_phone(""), "")

    def test_get_user_info_finish_login_and_backfill(self):
        fake_user_payload = {
            "id": "rc-u1",
            "name": "Tester",
            "phone": "13812345678",
            "trusted_device": {"bound": True},
        }
        with mock.patch.object(wb_raccoon, "_json_http", return_value=fake_user_payload):
            uid, nick, _org, prof = wb_raccoon.get_user_info("fake-token", self.cfg)
        self.assertEqual(uid, "rc-u1")
        self.assertEqual(nick, "Tester")
        self.assertEqual(prof["phone"], "13812345678")

        # _finish_login persists phone and view() exposes masked form.
        with mock.patch.object(wb_raccoon, "get_user_info", return_value=(uid, nick, "", prof)):
            acct = wb_raccoon._finish_login(
                self.cfg,
                {
                    "uid": "rc-u1",
                    "access_token": "tok-1",
                    "refresh_token": "ref-1",
                    "expires_at": 4_000_000_000_000,
                },
            )
        self.assertEqual(acct.phone, "13812345678")
        self.assertEqual(acct.view()["phone"], "138****5678")

        # Backfill on existing account missing phone via test_account().
        acct.phone = ""
        acct.auth.pop("phone", None)
        with mock.patch.object(wb_raccoon, "_ensure_token", return_value="tok-1"), \
             mock.patch.object(wb_raccoon, "get_user_info", return_value=(uid, nick, "", prof)), \
             mock.patch.object(wb_raccoon, "ensure_models", return_value=[{"id": "m1"}]), \
             mock.patch.object(wb_raccoon, "fetch_balance", return_value={"remain": 100.0}):
            res = wb_raccoon.test_account(self.cfg, "rc-u1")
        self.assertTrue(res["ok"])
        self.assertEqual(acct.phone, "13812345678")
        self.assertEqual(acct.view()["phone"], "138****5678")


if __name__ == "__main__":
    unittest.main()

"""Offline storage credential and config regressions."""
import os
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.storage import S3Storage, resolve_storage_credentials, s3_client_config


class StorageCredentialTests(unittest.TestCase):
    def test_incomplete_primary_uses_complete_secondary(self):
        with patch.dict(os.environ, {
            "STORAGE_ACCESS_KEY_ID": "incomplete",
            "STORAGE_ACCESS_KEY": "paired", "STORAGE_SECRET_KEY": "paired-secret",
        }, clear=True):
            store = S3Storage()
            self.assertEqual((store.access_key, store.secret_key), ("paired", "paired-secret"))

    def test_incomplete_schemes_are_not_mixed(self):
        with patch.dict(os.environ, {
            "STORAGE_ACCESS_KEY_ID": "unpaired", "STORAGE_SECRET_KEY": "unpaired-secret",
        }, clear=True):
            self.assertEqual(resolve_storage_credentials(), (None, None, None))
            store = S3Storage()
            self.assertIsNone(store.access_key)
            self.assertIsNone(store.secret_key)

    def test_complete_primary_wins(self):
        with patch.dict(os.environ, {
            "STORAGE_ACCESS_KEY_ID": "key-a", "STORAGE_SECRET_ACCESS_KEY": "secret-a",
            "STORAGE_ACCESS_KEY": "key-b", "STORAGE_SECRET_KEY": "secret-b",
        }, clear=True):
            self.assertEqual(resolve_storage_credentials()[:2], ("key-a", "secret-a"))

    def test_complete_aws_pair_supported(self):
        with patch.dict(os.environ, {
            "AWS_ACCESS_KEY_ID": "test-key", "AWS_SECRET_ACCESS_KEY": "test-secret",
        }, clear=True):
            self.assertEqual(resolve_storage_credentials()[:2], ("test-key", "test-secret"))

    def test_r2_checksum_config(self):
        # Stub only the Config constructor; no SDK/credentials/network needed.
        config = types.ModuleType("botocore.config")
        config.Config = lambda **kwargs: kwargs
        with patch.dict(sys.modules, {"botocore.config": config}):
            result = s3_client_config("https://test.r2.cloudflarestorage.com", retries={"max_attempts": 3})
            self.assertEqual(result["request_checksum_calculation"], "when_required")
            self.assertEqual(result["response_checksum_validation"], "when_required")
            self.assertEqual(result["signature_version"], "s3v4")
            self.assertEqual(result["retries"], {"max_attempts": 3})

    def test_non_r2_keeps_sdk_defaults(self):
        config = types.ModuleType("botocore.config")
        config.Config = lambda **kwargs: kwargs
        with patch.dict(sys.modules, {"botocore.config": config}):
            result = s3_client_config("https://s3.example.com")
            self.assertEqual(result, {"signature_version": "s3v4"})


if __name__ == "__main__":
    unittest.main()

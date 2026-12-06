from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from engine import provider


class ProviderConfigTests(unittest.TestCase):
    def test_accepts_local_9router_endpoint(self) -> None:
        self.assertEqual(
            provider.normalize_base_url("http://127.0.0.1:20128/v1/"),
            "http://127.0.0.1:20128/v1",
        )

    def test_rejects_credentials_query_and_insecure_remote_http(self) -> None:
        invalid = [
            "http://user:pass@127.0.0.1:20128/v1",
            "http://127.0.0.1:20128/v1?token=secret",
            "http://router.example.com/v1",
        ]
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(provider.ProviderConfigError):
                provider.normalize_base_url(value)

    def test_saves_secret_separately_and_never_returns_it(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir, patch.dict(os.environ, {}, clear=False):
            root = Path(temp_dir)
            with (
                patch.object(provider, "CONFIG_DIR", root / "config"),
                patch.object(provider, "SECRETS_DIR", root / "secrets"),
                patch.object(provider, "CONFIG_FILE", root / "config" / "provider.json"),
                patch.object(provider, "SECRET_FILE", root / "secrets" / "provider.key"),
                patch.dict(os.environ, {"CLIPFORGE_PROVIDER_API_KEY": ""}),
            ):
                result = provider.save_config({
                    "provider": "nine_router",
                    "baseUrl": "http://127.0.0.1:20128/v1",
                    "model": "kr/claude-sonnet-4.5",
                    "timeoutSeconds": 90,
                    "maxAttempts": 1,
                    "apiKey": "local-test-key",
                })
                stored = json.loads(provider.CONFIG_FILE.read_text(encoding="utf-8"))
                self.assertNotIn("apiKey", stored)
                self.assertNotIn("local-test-key", json.dumps(stored))
                self.assertTrue(result["hasApiKey"])
                self.assertEqual(result["apiKeyRef"], "local_secret")
                self.assertEqual(provider.SECRET_FILE.read_text(encoding="utf-8"), "local-test-key")

    def test_parses_json_object_or_fenced_list(self) -> None:
        object_result = provider._parse_rankings('{"clips":[{"candidateId":2,"score":94}]}')
        list_result = provider._parse_rankings('```json\n[{"candidateId":1}]\n```')
        self.assertEqual(object_result[0]["candidateId"], 2)
        self.assertEqual(list_result[0]["candidateId"], 1)


if __name__ == "__main__":
    unittest.main()

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path


def load_patch_config():
    module_path = Path(__file__).resolve().parents[1] / "scripts" / "patch-config.py"
    spec = importlib.util.spec_from_file_location("patch_config", module_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


pc = load_patch_config()

ENV = {
    "HERMES_DISABLE_LAZY_INSTALLS": "1",
    "PORT": "10000",
    "RENDER_EXTERNAL_URL": "https://hermes-x.onrender.com/",
    "RENDER_MCP_API_KEY": "rnd_test",
}


class PatchConfigTests(unittest.TestCase):
    def test_fresh_config_gets_everything(self):
        config: dict = {}
        changes = pc.patch(config, ENV)
        self.assertTrue(changes)
        self.assertEqual(config["mcp_servers"]["render"]["url"], pc.RENDER_MCP_URL)
        self.assertNotIn("tools", config["mcp_servers"]["render"])
        self.assertEqual(config["skills"]["external_dirs"], list(pc.RENDER_SKILL_DIRS))
        self.assertEqual(config["kanban"]["max_in_progress"], 1)
        self.assertEqual(
            config["webapp"],
            {
                "enabled": True,
                "host": "0.0.0.0",
                "port": 10000,
                "public_url": "https://hermes-x.onrender.com",
            },
        )
        self.assertEqual(config["dashboard"]["trusted_proxies"], ["10.0.0.0/8"])
        self.assertNotIn("model", config)

    def test_render_mcp_needs_a_key(self):
        config: dict = {}
        pc.patch(config, {**ENV, "RENDER_MCP_API_KEY": ""})
        self.assertNotIn("render", config.get("mcp_servers") or {})

    def test_lazy_installs_are_turned_off(self):
        config = {"security": {"allow_lazy_installs": True, "other": 1}}
        pc.patch(config, ENV)
        self.assertEqual(config["security"], {"allow_lazy_installs": False, "other": 1})

    def test_lazy_installs_opt_back_in(self):
        config: dict = {}
        pc.patch(config, {**ENV, "HERMES_DISABLE_LAZY_INSTALLS": "0"})
        self.assertIs(config["security"]["allow_lazy_installs"], True)

    def test_second_run_is_a_no_op(self):
        config: dict = {}
        pc.patch(config, ENV)
        self.assertEqual(pc.patch(config, ENV), [])

    def test_insert_only_keys_keep_user_edits(self):
        config = {
            "mcp_servers": {"render": {"url": "https://example.com/mcp"}},
            "skills": {"external_dirs": ["/mine"]},
            "kanban": {"max_in_progress": 4},
        }
        pc.patch(config, ENV)
        self.assertEqual(config["mcp_servers"]["render"], {"url": "https://example.com/mcp"})
        self.assertEqual(config["skills"]["external_dirs"], ["/mine", *pc.RENDER_SKILL_DIRS])
        self.assertEqual(config["kanban"]["max_in_progress"], 4)

    def test_webapp_is_enforced(self):
        config = {"webapp": {"enabled": False, "host": "127.0.0.1", "port": 9120, "public_url": ""}}
        pc.patch(config, {"PORT": "8080"})
        self.assertEqual(
            config["webapp"], {"enabled": True, "host": "0.0.0.0", "port": 8080, "public_url": ""}
        )

    def test_trusted_proxies_override(self):
        config: dict = {}
        pc.patch(config, {**ENV, "WEBAPP_TRUSTED_PROXIES": "10.1.0.0/16, 10.2.0.0/16"})
        self.assertEqual(config["dashboard"]["trusted_proxies"], ["10.1.0.0/16", "10.2.0.0/16"])

    def test_model_from_env_replaces_unconfigured_sentinel(self):
        config = {"model": ""}
        pc.patch(
            config, {**ENV, "HERMES_RENDER_PROVIDER": "openrouter", "HERMES_RENDER_MODEL": "x/y"}
        )
        self.assertEqual(config["model"], {"provider": "openrouter", "default": "x/y"})

    def test_model_base_url_for_custom_endpoints(self):
        config: dict = {}
        pc.patch(
            config,
            {**ENV, "HERMES_RENDER_PROVIDER": "custom", "HERMES_RENDER_BASE_URL": "http://x/v1"},
        )
        self.assertEqual(config["model"], {"provider": "custom", "base_url": "http://x/v1"})

    def test_model_from_env_keeps_other_model_keys(self):
        config = {
            "model": {"provider": "anthropic", "default": "a", "api_mode": "chat_completions"}
        }
        pc.patch(config, {**ENV, "HERMES_RENDER_MODEL": "b"})
        self.assertEqual(
            config["model"],
            {"provider": "anthropic", "default": "b", "api_mode": "chat_completions"},
        )

    def test_non_mapping_sections_are_left_alone(self):
        config = {"mcp_servers": ["oops"], "skills": "oops"}
        pc.patch(config, ENV)
        self.assertEqual(config["mcp_servers"], ["oops"])
        self.assertEqual(config["skills"], "oops")


if __name__ == "__main__":
    unittest.main()

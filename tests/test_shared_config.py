#!/usr/bin/env python3
"""Tests for shared config safety and Cockpit plugin daemon coordination."""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "usb-passthrough-web.py"


def load_module():
    spec = importlib.util.spec_from_file_location("usb_passthrough_web_under_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class SharedConfigTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="usb-web-test-"))
        self.mod = load_module()
        self.mod.CFG_DIR = str(self.tmp / "cfg")
        self.mod.CFG_F = os.path.join(self.mod.CFG_DIR, "config.json")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_save_cfg_atomic_and_preserves_mode(self):
        self.mod.save_cfg({"port": 8765, "auto": {"win11": ["046d:c548"]}})
        os.chmod(self.mod.CFG_F, 0o600)
        self.mod.save_cfg({"port": 8765, "auto": {}})
        data = json.loads(Path(self.mod.CFG_F).read_text(encoding="utf-8"))
        self.assertEqual(data, {"port": 8765, "auto": {}})
        self.assertEqual(os.stat(self.mod.CFG_F).st_mode & 0o777, 0o600)
        leftovers = [p for p in os.listdir(self.mod.CFG_DIR) if p.startswith(".config-")]
        self.assertEqual(leftovers, [])
        with self.mod.cfg_lock():
            pass
        self.assertTrue(os.path.exists(self.mod.CFG_F + ".lock"))

    def test_plugin_daemon_detection_requires_active_and_same_config(self):
        cfg = self.mod.CFG_F
        active = (
            "ActiveState=active\n"
            f"Environment=USB_PASSTHROUGH_CONFIG={cfg} PYTHONUNBUFFERED=1\n"
        )

        def fake_run(cmd, **kwargs):
            if "--user" in cmd:
                return SimpleNamespace(returncode=1, stdout="", stderr="")
            if getattr(fake_run, "stdout", active) == "ERR":
                return SimpleNamespace(returncode=1, stdout="", stderr="")
            return SimpleNamespace(returncode=0, stdout=getattr(fake_run, "stdout", active), stderr="")

        with mock.patch.object(self.mod.subprocess, "run", side_effect=fake_run):
            self.assertTrue(self.mod.plugin_auto_daemon_handles(cfg))
            self.assertFalse(self.mod.plugin_auto_daemon_handles(cfg + "-other"))

        inactive = (
            "ActiveState=inactive\n"
            f"Environment=USB_PASSTHROUGH_CONFIG={cfg}\n"
        )
        fake_run.stdout = inactive
        with mock.patch.object(self.mod.subprocess, "run", side_effect=fake_run):
            self.assertFalse(self.mod.plugin_auto_daemon_handles(cfg))

        # 未配置 USB_PASSTHROUGH_CONFIG 的插件服务不应让原版让渡自动直通
        no_env = "ActiveState=active\nEnvironment=PYTHONUNBUFFERED=1\n"
        fake_run.stdout = no_env
        with mock.patch.object(self.mod.subprocess, "run", side_effect=fake_run):
            self.assertFalse(self.mod.plugin_auto_daemon_handles(cfg))

    def test_auto_tick_delegates_to_plugin_daemon(self):
        self.mod.save_cfg({"auto": {"win11": ["046d:c548"]}})
        with mock.patch.object(self.mod, "plugin_auto_daemon_handles", return_value=True), \
             mock.patch.object(self.mod, "virsh") as virsh_mock:
            self.mod.auto_tick()
            virsh_mock.assert_not_called()

    def test_auto_tick_attaches_matching_device_when_plugin_idle(self):
        self.mod.save_cfg({"auto": {"win11": ["046d:c548"]}})
        with mock.patch.object(self.mod, "plugin_auto_daemon_handles", return_value=False), \
             mock.patch.object(self.mod, "virsh", return_value=SimpleNamespace(stdout="win11\n", returncode=0)), \
             mock.patch.object(self.mod, "attached_ids", return_value=set()), \
             mock.patch.object(self.mod, "list_devices", return_value=[{"id": "046d:c548"}, {"id": "1a86:8095"}]), \
             mock.patch.object(self.mod, "hotplug", return_value=(True, "ok")) as hotplug_mock:
            self.mod.auto_tick()
            hotplug_mock.assert_called_once_with("win11", "046d:c548", True)


if __name__ == "__main__":
    unittest.main()

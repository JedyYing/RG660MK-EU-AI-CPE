import ast
import errno
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, mock_open, patch
import runpy


ROOT = Path(__file__).resolve().parent


class SmartHomeTests(unittest.TestCase):
    def check_status(self, success, value, error="", proxy=False, counter=397):
        # Isolate the check from the dashboard's global HTTP hooks and board paths.
        tree = ast.parse((ROOT / "aicpe_demo.py").read_text())
        tree.body = [node for node in tree.body if isinstance(node, ast.FunctionDef)
                     and node.name in ("check_smart_home", "_field")]
        status = dict(success=success, error_detail=error, agent_status="running",
                      result=[dict(code="switch_led", value=value),
                              dict(code="driver", value="matter"),
                              dict(code="proxy", value=proxy)])
        ctx = dict(json=json, time=Mock(time=time.time), BULB_IPS=["lamp"],
                   sh=Mock(return_value=(0, "")), set_item=Mock(),
                   open=lambda path, *a, **kw: mock_open(read_data="{}" if path.endswith(".json") else str(counter))(),
                   _smarthome=Mock(return_value=(int(not success), status)))
        exec(compile(tree, "aicpe_demo.py", "exec"), ctx)
        ctx["check_smart_home"]({})
        self.assertTrue(all(call.args == ("status",) for call in ctx["_smarthome"].call_args_list))
        return ctx["set_item"].call_args.args[1:]

    def test_storage_failure_on_both_rounds(self):
        for counter in (396, 397):
            result, detail, metrics = self.check_status(
                False, None, "PersistentStorageOpCertStore.cpp:280", counter=counter)
            self.assertEqual(result, "fail")
            self.assertIn("KVS", detail)
            self.assertEqual(dict(metrics)["指令前状态"], "未知")

    def test_invalid_or_proxy_readback(self):
        for success, value, proxy in [(False, False, False), (True, None, False),
                                      (True, 1, False), (True, True, True)]:
            self.assertEqual(self.check_status(success, value, proxy=proxy)[0], "fail")

    def test_readback(self):
        for value, label in [(False, "关"), (True, "开")]:
            result, detail, metrics = self.check_status(True, value)
            self.assertEqual(result, "pass")
            self.assertEqual(dict(metrics)["真实回读"], label)

    def test_disk_full_keeps_previous_config(self):
        driver = runpy.run_path(str(ROOT.parent / "smarthome/drivers/matter_driver.py"))
        copy = driver["MatterDriver"]._atomic_copy
        with tempfile.TemporaryDirectory() as directory:
            src, dst = Path(directory) / "source", Path(directory) / "config"
            src.write_bytes(b"new")
            dst.write_bytes(b"original")
            with patch("os.fsync", side_effect=OSError(errno.ENOSPC, "disk full")):
                with self.assertRaises(OSError):
                    copy(src, dst)
            self.assertEqual(dst.read_bytes(), b"original")
            self.assertEqual(set(Path(directory).iterdir()), {src, dst})
            copy(src, dst)
            self.assertEqual(dst.read_bytes(), b"new")


if __name__ == "__main__":
    unittest.main()

"""无需显卡/驱动的兼容工具保护性回归；不会调用 NVAPI 或修改机器设置。"""

import ctypes as ct
from contextlib import redirect_stderr
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


SPEC = importlib.util.spec_from_file_location(
    "nvidia_opengl_compat", Path(__file__).resolve().parents[1] / "tools" / "nvidia_opengl_compat.py")
compat = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(compat)


class ReadOnlyDriver:
    """只提供读取；若保护条件失效而触及写接口，测试立即失败。"""
    def __init__(self, snapshot):
        self.snapshot = snapshot

    def inspect(self, _):
        """返回受控的应用关联，不加载驱动 DLL。"""
        return self.snapshot, ct.c_void_p(33) if self.snapshot["profile"] else None

    def global_handles(self):
        """提供全局句柄供真实归属保护逻辑识别。"""
        return [ct.c_void_p(11), ct.c_void_p(22)]

    def __getattr__(self, name):
        """没有模拟任何写操作，防止测试把危险调用当成成功。"""
        raise AssertionError("保护条件失效，触及额外驱动接口: " + name)


class CompatibilityGuards(unittest.TestCase):
    """围绕持久配置边界、备份归属和恢复冲突验证可观察行为。"""
    def setUp(self):
        """每例使用独立临时目录，只有普通文件，不启动可执行程序。"""
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.exe = Path(self.directory.name) / "MediaStudio.exe"
        self.exe.touch()
        self.backup = self.exe.with_suffix(".nvidia-opengl-backup.json")
        self.name = compat.PROFILE_PREFIX + "guard-test"
        self.before = {"profile": None, "setting": {"value": 0, "location": 0, "predefined": False}}
        self.active = {"profile": self.name, "apps": 1, "settings": 1, "predefined": False,
                       "setting": {"value": 2, "location": 0, "predefined": False}}

    def data(self):
        """构造最小合法的归属记录，不模拟驱动实现。"""
        return {"schema": 1, "setting_id": compat.THREAD_CONTROL, "state": "applied",
                "executable": str(self.exe), "exe_name": self.exe.name, "created_profile": True,
                "applied_profile": self.name, "before": self.before}

    def test_global_and_shared_profiles_are_rejected(self):
        """即使全局配置只有一个应用，也不能把它当作本程序独占配置。"""
        driver = ReadOnlyDriver(self.active)
        for handle, apps in ((ct.c_void_p(11), 1), (ct.c_void_p(22), 1), (ct.c_void_p(33), 2), (None, 1)):
            with self.subTest(handle=handle, apps=apps), self.assertRaises(RuntimeError):
                compat.NvApi.require_exclusive(driver, {"apps": apps}, handle)
        compat.NvApi.require_exclusive(driver, {"apps": 1}, ct.c_void_p(33))

    def test_unwritable_backup_prevents_driver_changes(self):
        """无法先保存原值时必须停止，不能继续调用任何驱动写接口。"""
        with self.assertRaises(FileNotFoundError):
            compat.apply(ReadOnlyDriver(self.before), self.exe, self.backup.parent / "missing" / "backup.json")

    def test_repeated_apply_preserves_original_backup(self):
        """重复应用只核对状态，原始备份字节保持不变。"""
        compat.write_backup(self.backup, self.data())
        original = self.backup.read_bytes()
        result = compat.apply(ReadOnlyDriver(self.active), self.exe, self.backup)
        self.assertEqual(result["result"], "already_applied")
        self.assertEqual(self.backup.read_bytes(), original)
        inherited = dict(self.active, setting={"value": 2, "location": 1, "predefined": False})
        with self.assertRaisesRegex(RuntimeError, "未恢复"):
            compat.apply(ReadOnlyDriver(inherited), self.exe, self.backup)
        self.assertEqual(self.backup.read_bytes(), original)

    def test_restore_rejects_external_setting_change(self):
        """用户之后启用了线程优化，恢复必须拒绝覆盖这一新决定。"""
        data = self.data()
        data["created_profile"] = False
        data["before"] = {"profile": self.name, "setting": {"value": 0, "location": 0, "predefined": False}}
        compat.write_backup(self.backup, data)
        for setting in ({"value": 1, "location": 0, "predefined": False},
                        {"value": 2, "location": 1, "predefined": False},
                        {"value": 2, "location": 0, "predefined": True}):
            with self.subTest(setting=setting), self.assertRaisesRegex(RuntimeError, "外部更改"):
                compat.restore(ReadOnlyDriver(dict(self.active, setting=setting)), self.exe, self.backup)

    def test_restore_rejects_changed_marker_before_driver_access(self):
        """标记归属改变时，在进入配置删除/写入路径前就拒绝。"""
        data = self.data()
        data["marker_name"] = self.exe.name + ".nvidia-opengl-" + "a" * 32 + ".marker"
        compat.write_backup(self.backup, data)
        marker = self.exe.with_name(data["marker_name"])
        marker.write_text(json.dumps({"owner": "external"}), encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "外部更改"):
            compat.restore(ReadOnlyDriver(self.active), self.exe, self.backup)
        self.assertTrue(marker.exists())

    def test_backup_cannot_target_another_executable(self):
        """另一个目录/程序的备份不能成为当前目标的恢复依据。"""
        data = self.data()
        data["executable"] = str(self.exe.with_name("Other.exe"))
        compat.write_backup(self.backup, data)
        with self.assertRaisesRegex(RuntimeError, "不属于"):
            compat.read_backup(self.backup, self.exe)

    def test_marker_cannot_escape_executable_directory(self):
        """备份中的标记名不能包含目录跳转，避免清理越过目标目录。"""
        data = self.data()
        data["marker_name"] = "../other.marker"
        compat.write_backup(self.backup, data)
        with self.assertRaisesRegex(RuntimeError, "标记名称"):
            compat.read_backup(self.backup, self.exe)

    def test_malformed_backup_is_rejected(self):
        """错误 JSON 结构不能触发原值恢复或配置删除。"""
        for data in ([], dict(self.data(), before=None), dict(self.data(), before={"setting": []}),
                     dict(self.data(), marker_name=123), dict(self.data(), executable=[]),
                     dict(self.data(), exe_name=123)):
            with self.subTest(data=data), self.assertRaises(RuntimeError):
                compat.write_backup(self.backup, data)
                compat.read_backup(self.backup, self.exe)

    def test_cli_backup_cannot_overwrite_executable(self):
        """备份误指向 EXE/非 JSON 路径时，在初始化驱动前拒绝，保留原文件。"""
        for target in (self.exe, self.exe.with_suffix(".txt")):
            with self.subTest(target=target), redirect_stderr(io.StringIO()), patch.object(
                    compat.sys, "argv", ["compat", "apply", "--exe", str(self.exe), "--backup", str(target)]), patch.object(
                    compat, "NvApi", side_effect=AssertionError("不应初始化驱动")):
                with self.assertRaises(SystemExit) as error:
                    compat.main()
                self.assertEqual(error.exception.code, 2)
                self.assertEqual(self.exe.read_bytes(), b"")


if __name__ == "__main__":
    unittest.main()

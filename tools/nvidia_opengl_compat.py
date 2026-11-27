"""为指定 EXE 配置 NVIDIA OpenGL 线程优化兼容项，并保留可恢复的原值。

仅开发/维护时运行，播放器运行和构建不依赖 Python。新建配置同时匹配 EXE
文件名和所在目录的独占标记，避免影响其他目录中的同名副本。不会改变全局配置。
ABI 与接口 ID 依据 NVIDIA 官方 MIT SDK： https://github.com/NVIDIA/nvapi
"""

import argparse
import ctypes as ct
import json
import os
from pathlib import Path
import re
import sys
import uuid


THREAD_CONTROL = 0x20C1221E
THREAD_DISABLED = 2
EXECUTABLE_NOT_FOUND = -166
PROFILE_NOT_FOUND = -163
PROFILE_PREFIX = "MediaStudio OpenGL compatibility - "
U32, HANDLE = ct.c_uint32, ct.c_void_p
UNICODE = ct.c_wchar * 2048


class BinaryValue(ct.Structure):
    """SDK 的定长二进制成员；决定设置值联合体的 ABI 大小。"""
    _fields_ = [("length", U32), ("data", ct.c_ubyte * 4096)]


class SettingValue(ct.Union):
    """只使用 DWORD 成员，其余成员保留官方布局与对齐。"""
    _pack_ = 4
    _fields_ = [("dword", U32), ("binary", BinaryValue),
                ("string", UNICODE), ("qword", ct.c_uint64)]


class Setting(ct.Structure):
    """NVDRS_SETTING_V1；不能将其按宿主默认的八字节联合体对齐。"""
    _pack_ = 4
    _fields_ = [("version", U32), ("name", UNICODE), ("id", U32),
                ("type", U32), ("location", U32), ("predefined", U32),
                ("predefined_valid", U32), ("default", SettingValue),
                ("current", SettingValue)]


class Profile(ct.Structure):
    """NVDRS_PROFILE_V1，用于核对归属、应用数和设置数。"""
    _fields_ = [("version", U32), ("name", UNICODE), ("gpu_support", U32),
                ("predefined", U32), ("apps", U32), ("settings", U32)]


class Application(ct.Structure):
    """NVDRS_APPLICATION_V2 使用目录内标记限定目标，不填写启动器规则。"""
    STRUCT_VERSION = 2
    _fields_ = [("version", U32), ("predefined", U32), ("name", UNICODE),
                ("friendly", UNICODE), ("launcher", UNICODE), ("file_in_folder", UNICODE)]


def versioned(struct_type):
    """将结构大小与版本号交给驱动校验，防止静默使用错误 ABI。"""
    value = struct_type()
    value.version = ct.sizeof(value) | (getattr(struct_type, "STRUCT_VERSION", 1) << 16)
    return value


class NvApi:
    """短生命周期 DRS 会话；只暴露单应用设置，不绑定全局写入接口。"""
    signatures = {
        "Initialize": (0x0150E828, []),
        "Unload": (0xD22BDD7E, []),
        "GetErrorMessage": (0x6C2D048C, [ct.c_int, HANDLE]),
        "CreateSession": (0x0694D52E, [ct.POINTER(HANDLE)]),
        "DestroySession": (0xDAD9CFF8, [HANDLE]),
        "LoadSettings": (0x375DBD6B, [HANDLE]),
        "SaveSettings": (0xFCBC7E14, [HANDLE]),
        "GetCurrentGlobalProfile": (0x617BFF9F, [HANDLE, ct.POINTER(HANDLE)]),
        "GetBaseProfile": (0xDA8466A0, [HANDLE, ct.POINTER(HANDLE)]),
        "FindApplicationByName": (0xEEE566B2, [HANDLE, ct.c_wchar_p,
                                               ct.POINTER(HANDLE), ct.POINTER(Application)]),
        "FindProfileByName": (0x7E4A9A0B, [HANDLE, ct.c_wchar_p, ct.POINTER(HANDLE)]),
        "GetProfileInfo": (0x61CD6FD6, [HANDLE, HANDLE, ct.POINTER(Profile)]),
        "CreateProfile": (0xCC176068, [HANDLE, ct.POINTER(Profile), ct.POINTER(HANDLE)]),
        "DeleteProfile": (0x17093206, [HANDLE, HANDLE]),
        "CreateApplication": (0x4347A9DE, [HANDLE, HANDLE, ct.POINTER(Application)]),
        "EnumApplications": (0x7FA2173A, [HANDLE, HANDLE, U32, ct.POINTER(U32), ct.POINTER(Application)]),
        "GetSetting": (0x73BF8338, [HANDLE, HANDLE, U32, ct.POINTER(Setting)]),
        "SetSetting": (0x577DD202, [HANDLE, HANDLE, ct.POINTER(Setting)]),
        "DeleteProfileSetting": (0xE4A26362, [HANDLE, HANDLE, U32]),
    }

    def __init__(self):
        """从 Windows 系统目录加载驱动接口，初始化失败也平衡会话归属。"""
        if os.name != "nt" or ct.sizeof(HANDLE) != 8:
            raise RuntimeError("此工具仅支持 64 位 Windows/Python")
        if (ct.sizeof(Setting), ct.sizeof(Profile), ct.sizeof(Application)) != (12320, 4116, 16392):
            raise RuntimeError("NVAPI ABI 大小不匹配")
        system = ct.create_unicode_buffer(32768)
        kernel = ct.WinDLL("kernel32.dll")
        kernel.GetSystemDirectoryW.argtypes = [ct.c_wchar_p, U32]
        if not kernel.GetSystemDirectoryW(system, len(system)):
            raise RuntimeError("读取 Windows 系统目录失败")
        self.dll = ct.WinDLL(str(Path(system.value) / "nvapi64.dll"))
        query = self.dll.nvapi_QueryInterface
        query.argtypes, query.restype = [U32], HANDLE
        self.api = {}
        for name, (identifier, signature) in self.signatures.items():
            pointer = query(identifier)
            if not pointer:
                raise RuntimeError("驱动不提供 NVAPI " + name)
            self.api[name] = ct.CFUNCTYPE(ct.c_int, *signature)(pointer)
        self.session, self.initialized = HANDLE(), False
        try:
            self.check(self.api["Initialize"](), "Initialize")
            self.initialized = True
            self.check(self.api["CreateSession"](ct.byref(self.session)), "CreateSession")
            self.reload()
        except BaseException:
            # 构造尚未完成时 with 的退出钩子不会执行，Ctrl+C 也必须收回会话。
            self.close()
            raise

    def check(self, status, operation):
        """保留驱动原始错误码；读取失败不能冒充默认值或成功。"""
        if status:
            message = ct.create_string_buffer(64)
            self.api["GetErrorMessage"](status, message)
            raise RuntimeError(f"NVAPI {operation}: {status} {message.value.decode(errors='replace')}")

    def close(self):
        """接回 DRS 会话与初始化引用；不执行任何配置恢复或隐含写入。"""
        try:
            if self.session:
                self.check(self.api["DestroySession"](self.session), "DestroySession")
        finally:
            self.session = HANDLE()
            if self.initialized:
                self.initialized = False
                self.check(self.api["Unload"](), "Unload")

    def __enter__(self):
        """保证调用端的 with 范围独占本次会话。"""
        return self

    def __exit__(self, *_):
        """正常返回和异常退出均释放驱动会话。"""
        self.close()

    def reload(self):
        """重新读数据库，保存后必须核对实际结果。"""
        self.check(self.api["LoadSettings"](self.session), "LoadSettings")

    def global_handles(self):
        """读取全局/基线句柄，所有写路径均拒绝它们。"""
        result = []
        for name in ("GetCurrentGlobalProfile", "GetBaseProfile"):
            handle = HANDLE()
            self.check(self.api[name](self.session, ct.byref(handle)), name)
            result.append(handle)
        return result

    def read_setting(self, profile):
        """区分本配置的用户覆盖、预定义值与继承值，以便精确恢复。"""
        value = versioned(Setting)
        self.check(self.api["GetSetting"](self.session, profile, THREAD_CONTROL, ct.byref(value)), "GetSetting")
        if value.type != 0:
            raise RuntimeError("线程优化设置不是 DWORD")
        return {"value": int(value.current.dword), "location": int(value.location),
                "predefined": bool(value.predefined)}

    def inspect(self, executable):
        """只读解析 EXE 的实际关联；没有关联时读取继承的全局值。"""
        handle, app = HANDLE(), versioned(Application)
        status = self.api["FindApplicationByName"](self.session, str(executable), ct.byref(handle), ct.byref(app))
        # 必须按完整路径查询；退回裸文件名会绕过 fileInFolder 的目录限定。
        if status == EXECUTABLE_NOT_FOUND:
            return {"profile": None, "setting": self.read_setting(self.global_handles()[0])}, None
        self.check(status, "FindApplicationByName")
        info = versioned(Profile)
        self.check(self.api["GetProfileInfo"](self.session, handle, ct.byref(info)), "GetProfileInfo")
        return {"profile": info.name, "apps": int(info.apps), "settings": int(info.settings),
                "predefined": bool(info.predefined), "app_name": app.name,
                "file_in_folder": app.file_in_folder,
                "setting": self.read_setting(handle)}, handle

    def owned_profile(self, data):
        """即使标记文件被清理，也能按备份找到并核对本工具的独占配置。"""
        handle = HANDLE()
        status = self.api["FindProfileByName"](self.session, data["applied_profile"], ct.byref(handle))
        if status == PROFILE_NOT_FOUND:
            return None, None
        self.check(status, "FindProfileByName")
        info, app, count = versioned(Profile), versioned(Application), U32(1)
        self.check(self.api["GetProfileInfo"](self.session, handle, ct.byref(info)), "GetProfileInfo")
        if info.predefined or info.apps != 1 or info.settings != 1:
            raise RuntimeError("新配置已被扩展，拒绝删除其中的其他应用或设置")
        self.check(self.api["EnumApplications"](self.session, handle, 0, ct.byref(count), ct.byref(app)), "EnumApplications")
        if (count.value != 1 or app.name.casefold() != data["exe_name"].casefold()
                or app.file_in_folder.casefold() != data.get("marker_name", "").casefold()):
            raise RuntimeError("独占配置的应用/目录绑定已被更改，拒绝删除")
        return {"profile": info.name, "apps": int(info.apps), "settings": int(info.settings),
                "predefined": bool(info.predefined), "app_name": app.name,
                "file_in_folder": app.file_in_folder, "setting": self.read_setting(handle)}, handle

    def require_exclusive(self, snapshot, handle):
        """共享或全局配置拒绝写入，避免兼容项影响其他应用。"""
        if not handle or handle.value in {h.value for h in self.global_handles()} or snapshot["apps"] != 1:
            raise RuntimeError("目标关联了共享/全局配置，拒绝修改；请在 NVIDIA 控制面板单独配置该程序")

    def save(self, globals_before):
        """只保存已准备的单项改动，再核对全局线程优化未改变。"""
        self.check(self.api["SaveSettings"](self.session), "SaveSettings")
        self.reload()
        if globals_before != [self.read_setting(h) for h in self.global_handles()]:
            raise RuntimeError("保存期间全局设置发生变化，请检查备份；工具未调用全局写接口")


def write_backup(path, data):
    """先完整写入旁边的临时文件，再原子替换；配置保存前必须成功。"""
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with temporary.open("x", encoding="utf-8") as file:
            json.dump(data, file, ensure_ascii=False, indent=2)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def read_backup(path, executable):
    """恢复数据必须属于明确目标和本工具协议，不能将任意 JSON 当成删除指令。"""
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise RuntimeError("备份必须是 JSON 对象")
    if (not isinstance(data.get("executable"), str) or not isinstance(data.get("exe_name"), str)
            or data.get("schema") != 1 or data.get("setting_id") != THREAD_CONTROL
            or os.path.normcase(data.get("executable", "")) != os.path.normcase(str(executable))
            or data.get("exe_name", "").casefold() != executable.name.casefold()
            or data.get("state") not in ("prepared", "applied", "restored")):
        raise RuntimeError("备份不属于此 EXE 或格式不受支持")
    before = data.get("before")
    if not isinstance(before, dict) or not isinstance(before.get("setting"), dict):
        raise RuntimeError("备份缺少有效的原始设置")
    original = before["setting"]
    name = data.get("applied_profile")
    if (not isinstance(name, str) or not 0 < len(name) < 2048
            or type(data.get("created_profile")) is not bool
            or type(original.get("value")) is not int or original["value"] not in (0, 1, 2)
            or type(original.get("location")) is not int or original["location"] not in (0, 1, 2, 3)
            or type(original.get("predefined")) is not bool):
        raise RuntimeError("备份的原始设置或配置归属不合法")
    if ((data["created_profile"] and data["before"].get("profile") is not None)
            or (not data["created_profile"] and data["before"].get("profile") != name)):
        raise RuntimeError("备份的原始配置关系不一致")
    if data.get("created_profile") and not data.get("applied_profile", "").startswith(PROFILE_PREFIX):
        raise RuntimeError("备份没有本工具创建的配置归属")
    marker = data.get("marker_name")
    if marker is not None and (not isinstance(marker, str) or not re.fullmatch(
            re.escape(executable.name) + r"\.nvidia-opengl-[0-9a-f]{32}\.marker", marker, re.IGNORECASE)):
        raise RuntimeError("备份的目录标记名称不合法")
    return data


def marker_path(executable, data):
    """标记只能位于目标 EXE 的同目录，名称由备份严格校验。"""
    return executable.with_name(data["marker_name"]) if data.get("marker_name") else None


def remove_marker(executable, data):
    """仅删除仍携带本配置归属的单个标记文件，不扫描或清理目录。"""
    path = verify_marker(executable, data)
    if path and path.exists():
        path.unlink()


def verify_marker(executable, data):
    """先检查标记归属，再允许恢复驱动配置；缺失标记仍可按备份清理孤立配置。"""
    path = marker_path(executable, data)
    if path and path.exists():
        marker = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(marker, dict) or marker.get("owner") != data["applied_profile"]:
            raise RuntimeError("目录标记已被外部更改，拒绝恢复或删除")
    return path


def apply(api, executable, backup):
    """备份原状后仅关闭指定程序的驱动线程提交，不改变解码线程或 GPU 选择。"""
    before, handle = api.inspect(executable)
    if before["setting"]["value"] not in (0, 1, 2):
        raise RuntimeError("未知的驱动线程优化值，拒绝覆盖")
    if backup.exists():
        old = read_backup(backup, executable)
        if old["state"] != "restored":
            if (before["profile"] == old["applied_profile"]
                    and before["setting"] == {"value": THREAD_DISABLED, "location": 0, "predefined": False}):
                verify_marker(executable, old)
                return {"result": "already_applied", "backup": str(backup), "status": before}
            raise RuntimeError("存在未恢复的备份；拒绝覆盖，请先检查 status/restore")
    if before["setting"]["value"] == THREAD_DISABLED:
        return {"result": "already_disabled", "status": before}
    if handle:
        api.require_exclusive(before, handle)
    name = before["profile"] or PROFILE_PREFIX + executable.name + " - " + uuid.uuid4().hex
    data = {"schema": 1, "setting_id": THREAD_CONTROL, "state": "prepared",
            "executable": str(executable), "exe_name": executable.name,
            "created_profile": handle is None, "applied_profile": name, "before": before}
    if handle is None:
        data["marker_name"] = executable.name + ".nvidia-opengl-" + uuid.uuid4().hex + ".marker"
    write_backup(backup, data)
    globals_before = [api.read_setting(h) for h in api.global_handles()]
    if handle is None:
        with marker_path(executable, data).open("x", encoding="utf-8") as file:
            json.dump({"schema": 1, "owner": name}, file, ensure_ascii=False)
        info, handle = versioned(Profile), HANDLE()
        info.name = name
        api.check(api.api["CreateProfile"](api.session, ct.byref(info), ct.byref(handle)), "CreateProfile")
        app = versioned(Application)
        app.name, app.friendly = executable.name, "MediaStudio OpenGL compatibility"
        app.file_in_folder = data["marker_name"]
        api.check(api.api["CreateApplication"](api.session, handle, ct.byref(app)), "CreateApplication")
    value = versioned(Setting)
    value.id, value.type, value.current.dword = THREAD_CONTROL, 0, THREAD_DISABLED
    api.check(api.api["SetSetting"](api.session, handle, ct.byref(value)), "SetSetting")
    api.save(globals_before)
    after, _ = api.inspect(executable)
    if after["profile"] != name or after["setting"]["value"] != THREAD_DISABLED:
        raise RuntimeError("保存后实际程序配置不匹配，保留备份供恢复")
    data["state"] = "applied"
    write_backup(backup, data)
    return {"result": "applied", "backup": str(backup), "status": after,
            "restart_required": True}


def restore(api, executable, backup):
    """只撤销本工具的一项覆盖；新配置仅在仍独占且未被扩展时才删除。"""
    data = read_backup(backup, executable)
    current, handle = api.inspect(executable)
    if data["state"] == "restored":
        return {"result": "already_restored", "status": current}
    verify_marker(executable, data)
    if data["created_profile"]:
        owned, owned_handle = api.owned_profile(data)
        if owned_handle:
            current, handle = owned, owned_handle
        elif current["profile"] != data["before"]["profile"]:
            raise RuntimeError("原独占配置已不存在，但应用关联已被外部更改")
        else:
            remove_marker(executable, data)
            data["state"] = "restored"
            write_backup(backup, data)
            return {"result": "already_restored", "status": current}
    elif current == data["before"]:
        data["state"] = "restored"
        write_backup(backup, data)
        return {"result": "already_restored", "status": current}
    # 数值相同但已改为继承/预定义，也不再属于本工具的覆盖，不能据此删除其他设置。
    if (current["profile"] != data["applied_profile"]
            or current["setting"] != {"value": THREAD_DISABLED, "location": 0, "predefined": False}):
        raise RuntimeError("应用配置已被外部更改，拒绝覆盖新设置；备份保留")
    api.require_exclusive(current, handle)
    globals_before = [api.read_setting(h) for h in api.global_handles()]
    if data["created_profile"]:
        if current["predefined"] or current["settings"] != 1:
            raise RuntimeError("新配置已被扩展，拒绝删除其中的其他设置")
        api.check(api.api["DeleteProfile"](api.session, handle), "DeleteProfile")
    else:
        original = data["before"]["setting"]
        if original["location"] == 0 and not original["predefined"]:
            value = versioned(Setting)
            value.id, value.type, value.current.dword = THREAD_CONTROL, 0, original["value"]
            api.check(api.api["SetSetting"](api.session, handle, ct.byref(value)), "RestoreSetting")
        else:
            api.check(api.api["DeleteProfileSetting"](api.session, handle, THREAD_CONTROL), "DeleteProfileSetting")
    api.save(globals_before)
    after, _ = api.inspect(executable)
    if data["created_profile"]:
        if after["profile"] is not None:
            raise RuntimeError("恢复后程序仍关联配置，请检查备份")
    else:
        original = data["before"]["setting"]
        if after["profile"] != data["before"]["profile"]:
            raise RuntimeError("恢复后应用关联发生变化")
        if original["location"] == 0 and not original["predefined"]:
            if after["setting"] != original:
                raise RuntimeError("恢复的用户覆盖与原值不一致")
        elif after["setting"]["location"] == 0 and not after["setting"]["predefined"]:
            raise RuntimeError("恢复后仍存在本工具的用户覆盖")
    data["state"] = "restored"
    remove_marker(executable, data)
    write_backup(backup, data)
    return {"result": "restored", "status": after, "restart_required": True}


def main():
    """显式选择只读、应用或恢复；常规启动播放器不会自动写入驱动配置。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("status", "apply", "restore"))
    parser.add_argument("--exe", required=True, type=Path, help="播放器 EXE 路径；新配置由目录标记限定")
    parser.add_argument("--backup", type=Path, help="默认在 EXE 旁保存本机原值，不能提交 Git")
    args = parser.parse_args()
    executable = args.exe.resolve()
    if (len(str(executable)) >= 2048 or executable.suffix.lower() != ".exe"
            or (args.action != "restore" and not executable.is_file())):
        parser.error("请指定实际的 .exe 文件；恢复时允许文件已被清理")
    backup = args.backup.resolve() if args.backup else executable.with_name(executable.stem + ".nvidia-opengl-backup.json")
    if backup == executable or backup.suffix.lower() != ".json":
        parser.error("备份必须是独立的 .json 文件，不能覆盖目标 EXE")
    try:
        with NvApi() as api:
            if args.action == "status":
                result = {"result": "status", "status": api.inspect(executable)[0]}
            elif args.action == "apply":
                result = apply(api, executable, backup)
            else:
                result = restore(api, executable, backup)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError, RuntimeError) as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

"""Security, integrity, Hancom security-module registration, and ultra-fast Win32 PID isolation guardrails."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import hashlib
import os
import winreg
from pathlib import Path

REG_HWP_MODULES_PATH = r"Software\HNC\HwpAutomation\Modules"
DEFAULT_MODULE_NAME = "FilePathCheckerModule"

# Win32 Toolhelp32 constants (zero subprocess overhead: ~0.5ms vs ~800ms for PowerShell)
_TH32CS_SNAPPROCESS = 0x00000002
_PROCESS_TERMINATE = 0x0001
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wt.DWORD),
        ("cntUsage", wt.DWORD),
        ("th32ProcessID", wt.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wt.DWORD),
        ("cntThreads", wt.DWORD),
        ("th32ParentProcessID", wt.DWORD),
        ("pcPriClassBase", wt.LONG),
        ("dwFlags", wt.DWORD),
        ("szExeFile", wt.WCHAR * 260),
    ]


def sha256_file(path: Path) -> str:
    """Compute SHA-256 hex digest of a file without modifying it."""
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def get_running_hwp_pids() -> set[int]:
    """Return PIDs of all currently running Hwp.exe processes in ~0.5ms via Win32 Toolhelp32."""
    kernel32 = ctypes.windll.kernel32
    snap = kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if snap == _INVALID_HANDLE_VALUE:
        return set()
    pids: set[int] = set()
    try:
        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
        ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            if entry.szExeFile.lower() == "hwp.exe":
                pids.add(int(entry.th32ProcessID))
            ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snap)
    return pids


def terminate_pids(pids: set[int]) -> list[int]:
    """Force-terminate ONLY the specified Hwp.exe PIDs spawned by this tool (~0.2ms via Win32)."""
    kernel32 = ctypes.windll.kernel32
    terminated: list[int] = []
    alive = get_running_hwp_pids()
    for pid in sorted(pids):
        if pid not in alive:
            continue
        handle = kernel32.OpenProcess(_PROCESS_TERMINATE, False, int(pid))
        if handle:
            try:
                if kernel32.TerminateProcess(handle, 1):
                    terminated.append(pid)
            finally:
                kernel32.CloseHandle(handle)
    return terminated


def _is_transient_dll_path(path: Path) -> bool:
    low = str(path).lower()
    return any(seg in low for seg in ("\\scratch\\", "\\temp\\", "\\_mei", "\\.gemini\\"))


def get_registered_security_module(module_name: str = DEFAULT_MODULE_NAME) -> Path | None:
    """Read currently registered FilePathCheckerModule DLL path from HKCU."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_HWP_MODULES_PATH, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, module_name)
            p = Path(str(val))
            return p if p.exists() else None
    except OSError:
        return None


def ensure_security_module(
    bundled_dll_candidates: list[Path] | None = None,
    module_name: str = DEFAULT_MODULE_NAME,
) -> tuple[bool, str]:
    """Ensure Hancom FilePathCheckerModule is registered in HKCU at a stable non-temp path."""
    existing = get_registered_security_module(module_name)
    if existing is not None and not _is_transient_dll_path(existing):
        return True, f"등록됨: {existing}"

    candidates = list(bundled_dll_candidates or [])
    from saenggibu_checker.paths import get_asset_candidates

    candidates.extend(get_asset_candidates("FilePathCheckerModule.dll"))
    candidates.append(Path(os.getcwd()) / "FilePathCheckerModule.dll")

    for cand in candidates:
        if cand.exists() and not _is_transient_dll_path(cand.resolve()):
            try:
                with winreg.CreateKey(winreg.HKEY_CURRENT_USER, REG_HWP_MODULES_PATH) as key:
                    winreg.SetValueEx(key, module_name, 0, winreg.REG_SZ, str(cand.resolve()))
                return True, f"영구 경로 등록 완료: {cand.resolve()}"
            except OSError as exc:
                if existing is not None:
                    return True, f"등록됨: {existing}"
                return False, f"레지스트리 등록 실패: {exc}"

    if existing is not None:
        return True, f"등록됨: {existing}"

    return (
        False,
        "FilePathCheckerModule.dll이 등록되어 있지 않습니다. 파일 열기 시 한글의 '접근 허용' 안내창에서 [모두 허용]을 눌러주세요.",
    )


def detect_hancom_installation() -> dict[str, str | bool]:
    """Check local Hancom Office COM registration and security module status."""
    info: dict[str, str | bool] = {
        "com_registered": False,
        "clsid": "",
        "security_module_ok": False,
        "security_module_detail": "",
    }
    try:
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, r"HWPFrame.HwpObject\CLSID") as key:
            clsid, _ = winreg.QueryValueEx(key, "")
            info["com_registered"] = bool(clsid)
            info["clsid"] = str(clsid)
    except OSError:
        pass

    sec_ok, sec_detail = ensure_security_module()
    info["security_module_ok"] = sec_ok
    info["security_module_detail"] = sec_detail
    return info

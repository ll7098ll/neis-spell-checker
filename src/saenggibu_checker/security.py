"""Security, integrity, multi-version Hancom detection/repair, and Win32 PID isolation guardrails."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import hashlib
import os
import re
import shlex
import subprocess
import winreg
from pathlib import Path

from saenggibu_checker.models import EngineMode, HancomStatus

REG_HWP_MODULES_PATH = r"Software\HNC\HwpAutomation\Modules"
DEFAULT_MODULE_NAME = "FilePathCheckerModule"

COM_PROGID_CANDIDATES: tuple[str, ...] = (
    "HWPFrame.HwpObject",
    "HWPFrame.HwpObject.2",
    "HWPFrame.HwpObject.1",
)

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


class _VS_FIXEDFILEINFO(ctypes.Structure):
    _fields_ = [
        ("dwSignature", wt.DWORD),
        ("dwStrucVersion", wt.DWORD),
        ("dwFileVersionMS", wt.DWORD),
        ("dwFileVersionLS", wt.DWORD),
        ("dwProductVersionMS", wt.DWORD),
        ("dwProductVersionLS", wt.DWORD),
        ("dwFileFlagsMask", wt.DWORD),
        ("dwFileFlags", wt.DWORD),
        ("dwFileOS", wt.DWORD),
        ("dwFileType", wt.DWORD),
        ("dwFileSubtype", wt.DWORD),
        ("dwFileDateMS", wt.DWORD),
        ("dwFileDateLS", wt.DWORD),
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


def get_pe_file_version(path: Path) -> str:
    """Read Windows PE FileVersion string (e.g. '13.0.0.564') in ~0.5ms via version.dll."""
    try:
        if not path.exists():
            return ""
        version_dll = ctypes.windll.version
        p_str = str(path)
        dummy = wt.DWORD(0)
        size = version_dll.GetFileVersionInfoSizeW(p_str, ctypes.byref(dummy))
        if not size:
            return ""
        buf = ctypes.create_string_buffer(size)
        if not version_dll.GetFileVersionInfoW(p_str, 0, size, buf):
            return ""
        ffi_ptr = ctypes.POINTER(_VS_FIXEDFILEINFO)()
        ffi_len = wt.UINT(0)
        if not version_dll.VerQueryValueW(buf, "\\", ctypes.byref(ffi_ptr), ctypes.byref(ffi_len)):
            return ""
        ffi = ffi_ptr.contents
        major = (ffi.dwFileVersionMS >> 16) & 0xFFFF
        minor = ffi.dwFileVersionMS & 0xFFFF
        build = (ffi.dwFileVersionLS >> 16) & 0xFFFF
        rev = ffi.dwFileVersionLS & 0xFFFF
        return f"{major}.{minor}.{build}.{rev}"
    except Exception:
        return ""


def parse_hancom_version_info(version_str: str) -> tuple[int, str]:
    """Parse Hancom COM/file version string (e.g. '13.0.0.564' or '10, 0, 0, 14939') -> (major, product_label)."""
    nums = [int(x) for x in re.findall(r"\d+", str(version_str or ""))]
    if not nums:
        return 0, "한컴오피스 한글"
    major = nums[0]
    minor = nums[1] if len(nums) > 1 else 0
    if major <= 8:
        return major, "한컴오피스 2010"
    if major == 9:
        return major, ("한컴오피스 NEO" if minor >= 6 else "한컴오피스 2014")
    if major == 10:
        return major, "한컴오피스 2018"
    if major == 11:
        return major, "한컴오피스 2020"
    if major == 12:
        return major, "한컴오피스 2022"
    if major == 13:
        return major, "한컴오피스 2024"
    return major, f"한컴오피스 v{major}"


def _extract_exe_from_command(cmd: str) -> Path | None:
    """Extract executable path from a Windows registry command or icon string."""
    s = (cmd or "").strip()
    if not s:
        return None
    # Handle ApplicationIcon format: '"C:\...\hwp.exe",0'
    if s.startswith('"'):
        end_q = s.find('"', 1)
        if end_q > 1:
            cand = Path(s[1:end_q])
            if cand.suffix.lower() == ".exe":
                return cand
    # Try regex for .exe path
    m = re.search(r'([A-Za-z]:\\[^"]*?\.exe)', s, re.IGNORECASE)
    if m:
        return Path(m.group(1))
    try:
        parts = shlex.split(s, posix=False)
        if parts:
            cand = Path(parts[0].strip('"'))
            if cand.suffix.lower() == ".exe":
                return cand
    except Exception:
        pass
    return None


def _is_transient_dll_path(path: Path) -> bool:
    low = str(path).lower()
    return any(seg in low for seg in ("\\scratch\\", "\\temp\\", "\\_mei", "\\.gemini\\"))


def get_registered_security_module(module_name: str = DEFAULT_MODULE_NAME) -> Path | None:
    """Read currently registered FilePathCheckerModule DLL path from HKCU (stripping stray quotes)."""
    for access in (winreg.KEY_READ, winreg.KEY_READ | winreg.KEY_WOW64_32KEY):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_HWP_MODULES_PATH, 0, access) as key:
                val, _ = winreg.QueryValueEx(key, module_name)
                cleaned = str(val).strip().strip('"')
                if not cleaned:
                    continue
                p = Path(cleaned)
                if p.exists():
                    return p
        except OSError:
            continue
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


def _lookup_com_registration() -> tuple[bool, str, str, str]:
    """Check all Windows Registry roots/views for HWPFrame.HwpObject* ProgIDs & LocalServer32 target.

    Returns (com_registered, prog_id, clsid, local_server_exe).
    """
    roots_and_prefixes: list[tuple[int, str, int]] = [
        (winreg.HKEY_CLASSES_ROOT, "", winreg.KEY_READ),
        (winreg.HKEY_CURRENT_USER, r"Software\Classes\\", winreg.KEY_READ),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Classes\\", winreg.KEY_READ),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Classes\\", winreg.KEY_READ),
        (winreg.HKEY_CLASSES_ROOT, "", winreg.KEY_READ | winreg.KEY_WOW64_32KEY),
    ]

    for prog_id in COM_PROGID_CANDIDATES:
        for hive, prefix, access in roots_and_prefixes:
            try:
                with winreg.OpenKey(hive, f"{prefix}{prog_id}\\CLSID", 0, access) as key:
                    clsid, _ = winreg.QueryValueEx(key, "")
                    clsid_str = str(clsid or "").strip()
                    if not clsid_str:
                        continue
                    target_exe = _resolve_clsid_local_server(clsid_str)
                    return True, prog_id, clsid_str, target_exe
            except OSError:
                continue
    return False, "", "", ""


def _resolve_clsid_local_server(clsid: str) -> str:
    """Resolve LocalServer32 / InprocServer32 exe path for a COM CLSID across 64/32-bit views."""
    clsid_paths = [
        (winreg.HKEY_CLASSES_ROOT, rf"CLSID\{clsid}\LocalServer32", winreg.KEY_READ),
        (winreg.HKEY_CLASSES_ROOT, rf"WOW6432Node\CLSID\{clsid}\LocalServer32", winreg.KEY_READ),
        (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\Classes\WOW6432Node\CLSID\{clsid}\LocalServer32", winreg.KEY_READ),
        (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\Classes\CLSID\{clsid}\LocalServer32", winreg.KEY_READ),
        (winreg.HKEY_CURRENT_USER, rf"Software\Classes\CLSID\{clsid}\LocalServer32", winreg.KEY_READ),
        (winreg.HKEY_CLASSES_ROOT, rf"CLSID\{clsid}\LocalServer32", winreg.KEY_READ | winreg.KEY_WOW64_32KEY),
    ]
    for hive, sub, access in clsid_paths:
        try:
            with winreg.OpenKey(hive, sub, 0, access) as key:
                raw, _ = winreg.QueryValueEx(key, "")
                exe = _extract_exe_from_command(str(raw))
                if exe is not None:
                    return str(exe)
                if raw:
                    return str(raw).strip().strip('"')
        except OSError:
            continue
    return ""


def _find_installed_hancom_exes() -> tuple[list[dict[str, str]], list[str], str]:
    """Discover installed Hwp.exe binaries regardless of COM registration.

    Checks:
      1) HKLM\\SOFTWARE\\(WOW6432Node\\)HNC\\Hwp\\<ver>\\Capabilities
      2) HKLM\\SOFTWARE\\(WOW6432Node\\)HNC\\Shared\\HncUpdate\\*
      3) HKCR\\Hwp.Document.*\\shell\\open\\command
      4) Standard Program Files (x86)\\Hnc and Program Files\\Hnc folders
      5) Uninstall DisplayName for edition info (e.g. '한컴오피스 2024 한글 Edu')

    Returns (found_entries_sorted_newest_first, residual_legacy_dirs, hconfig_exe_path).
    """
    candidates_by_path: dict[str, dict[str, str]] = {}
    legacy_dirs: list[str] = []
    hconfig_path = ""

    def _register_exe(exe: Path | None, label: str = "") -> None:
        if exe is None:
            return
        try:
            if not exe.exists() or not exe.is_file():
                return
            rp = str(exe.resolve())
        except OSError:
            return
        key = rp.lower()
        ver = get_pe_file_version(Path(rp))
        major, inferred_name = parse_hancom_version_info(ver)
        prev = candidates_by_path.get(key)
        best_label = label or (prev["product_name"] if prev else "") or inferred_name
        candidates_by_path[key] = {
            "exe_path": rp,
            "file_version": ver,
            "major_version": str(major),
            "product_name": best_label,
        }

    # 1) HNC\Hwp\<ver>\Capabilities
    for base in (r"SOFTWARE\WOW6432Node\HNC\Hwp", r"SOFTWARE\HNC\Hwp"):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base, 0, winreg.KEY_READ) as hwp_key:
                idx = 0
                while True:
                    try:
                        ver_sub = winreg.EnumKey(hwp_key, idx)
                        idx += 1
                    except OSError:
                        break
                    try:
                        with winreg.OpenKey(hwp_key, rf"{ver_sub}\Capabilities", 0, winreg.KEY_READ) as cap:
                            app_name = ""
                            app_icon = ""
                            try:
                                app_name = str(winreg.QueryValueEx(cap, "ApplicationName")[0])
                            except OSError:
                                pass
                            try:
                                app_icon = str(winreg.QueryValueEx(cap, "ApplicationIcon")[0])
                            except OSError:
                                pass
                            _register_exe(_extract_exe_from_command(app_icon), app_name)
                    except OSError:
                        continue
        except OSError:
            continue

    # 2) HNC\Shared\HncUpdate\*
    for base in (r"SOFTWARE\WOW6432Node\HNC\Shared\HncUpdate", r"SOFTWARE\HNC\Shared\HncUpdate"):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base, 0, winreg.KEY_READ) as upd_key:
                idx = 0
                while True:
                    try:
                        sub = winreg.EnumKey(upd_key, idx)
                        idx += 1
                    except OSError:
                        break
                    try:
                        with winreg.OpenKey(upd_key, sub, 0, winreg.KEY_READ) as sk:
                            p_root = ""
                            p_name = ""
                            try:
                                p_root = str(winreg.QueryValueEx(sk, "Path")[0])
                            except OSError:
                                pass
                            try:
                                p_name = str(winreg.QueryValueEx(sk, "ProductName")[0])
                            except OSError:
                                pass
                            if p_root and Path(p_root).exists():
                                for exe in Path(p_root).glob("HOffice*/Bin/Hwp.exe"):
                                    _register_exe(exe, p_name)
                    except OSError:
                        continue
        except OSError:
            continue

    # 3) HKCR\Hwp.Document.<ver>\shell\open\command (check known version suffixes fast!)
    for doc_key in (
        "Hwp.Document.140",
        "Hwp.Document.130",
        "Hwp.Document.120",
        "Hwp.Document.110",
        "Hwp.Document.100",
        "Hwp.Document.96",
        "Hwp.Document.90",
        "Hwp.Document.80",
        "Hwp.Document.hwpx.130",
        "Hwp.Document.hwpx.120",
        "Hwp.Document.hwpx.110",
        "Hwp.Document.hwpx.100",
        "Hwp.Document.1",
        "Hwp.Document",
    ):
        try:
            with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, rf"{doc_key}\shell\open\command", 0, winreg.KEY_READ) as ck:
                cmd, _ = winreg.QueryValueEx(ck, "")
                _register_exe(_extract_exe_from_command(str(cmd)))
        except OSError:
            continue

    # 4) Standard install roots + detect residual legacy Office folders & HConfig.exe
    for prog_env in ("ProgramFiles(x86)", "ProgramFiles"):
        root_str = os.environ.get(prog_env)
        if not root_str:
            continue
        hnc_dir = Path(root_str) / "Hnc"
        if not hnc_dir.exists():
            continue
        try:
            for child in hnc_dir.iterdir():
                if not child.is_dir():
                    continue
                found_here = list(child.glob("HOffice*/Bin/Hwp.exe")) + list(child.glob("Bin/Hwp.exe"))
                if found_here:
                    for exe in found_here:
                        _register_exe(exe)
                elif re.search(r"Office\s*\d+|HOffice", child.name, re.IGNORECASE):
                    legacy_dirs.append(str(child))
                if not hconfig_path:
                    for hc in child.glob("HncUtils/HConfig*/HConfig*.exe"):
                        hconfig_path = str(hc)
                        break
                    if not hconfig_path:
                        for hc in child.glob("HncUtils/HConfig/*.exe"):
                            hconfig_path = str(hc)
                            break
        except OSError:
            continue

    # 5) Enrich product_name from Uninstall registry (catches Edu edition e.g. '한컴오피스 2024 한글 Edu')
    uninstall_roots = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
    ]
    for hive, base in uninstall_roots:
        try:
            with winreg.OpenKey(hive, base, 0, winreg.KEY_READ) as ukey:
                idx = 0
                while True:
                    try:
                        sub = winreg.EnumKey(ukey, idx)
                        idx += 1
                    except OSError:
                        break
                    try:
                        with winreg.OpenKey(ukey, sub, 0, winreg.KEY_READ) as sk:
                            dname = str(winreg.QueryValueEx(sk, "DisplayName")[0])
                            if not any(k in dname for k in ("한컴", "한글", "Hancom")):
                                continue
                            iloc = ""
                            try:
                                iloc = str(winreg.QueryValueEx(sk, "InstallLocation")[0]).strip().rstrip("\\").lower()
                            except OSError:
                                pass
                            if iloc:
                                for info_d in candidates_by_path.values():
                                    if info_d["exe_path"].lower().startswith(iloc):
                                        info_d["product_name"] = dname
                    except OSError:
                        continue
        except OSError:
            continue

    def _ver_sort_key(d: dict[str, str]) -> tuple[int, ...]:
        parts = [int(x) for x in re.findall(r"\d+", d.get("file_version") or "0")]
        return tuple(parts) if parts else (0,)

    entries = sorted(candidates_by_path.values(), key=_ver_sort_key, reverse=True)
    return entries, legacy_dirs, hconfig_path


def detect_hancom_user_dictionaries() -> dict[str, object]:
    """Read-only inspection of Hancom Hangul's personal PC User Dictionary files (`%APPDATA%\\HNC\\User\\...`).

    NEVER modifies, moves, or deletes any user dictionary file. Merely reports whether non-empty
    personal user dictionaries exist so teachers know F8 might skip words registered on this PC
    (while our independent local grammar/typo checker still catches core errors!).
    """
    appdata = os.environ.get("APPDATA", "")
    found_files: list[dict[str, object]] = []
    total_bytes = 0
    if appdata:
        hnc_user_root = Path(appdata) / "HNC" / "User"
        if hnc_user_root.exists():
            try:
                for p in hnc_user_root.rglob("*"):
                    if not p.is_file():
                        continue
                    ext = p.suffix.lower()
                    parent_low = p.parent.name.lower()
                    name_low = p.name.lower()
                    if ext in (".uax", ".udc", ".dic") and (
                        "dic" in parent_low or "user" in name_low or ext in (".uax", ".udc")
                    ):
                        try:
                            sz = p.stat().st_size
                        except OSError:
                            continue
                        if sz > 0:
                            found_files.append({"path": str(p), "size": sz})
                            total_bytes += sz
            except OSError:
                pass

    if found_files:
        kb = max(1, round(total_bytes / 1024))
        summary = (
            f"한글 PC 개인 사용자 사전 {len(found_files)}개 감지(약 {kb}KB) — "
            "자체 로컬 문법·조사·오타 보완 검사를 병행해 PC 사용자 사전 영향을 최소화합니다."
        )
    else:
        summary = "한글 PC 개인 사용자 사전 미감지 (깨끗한 기본 사전 환경)"

    return {
        "found": bool(found_files),
        "files": found_files,
        "total_bytes": total_bytes,
        "summary": summary,
    }


def detect_hancom_installation() -> dict[str, object]:
    """Comprehensively detect Hancom Office COM registration, installed Hwp.exe, and security module status.

    Preserves legacy keys (`com_registered`, `clsid`, `security_module_ok`, `security_module_detail`)
    while providing multi-version, No-COM fallback, and personal User Dictionary diagnostics.
    """
    com_ok, prog_id, clsid, com_target_exe = _lookup_com_registration()
    exes, legacy_dirs, hconfig_path = _find_installed_hancom_exes()
    sec_ok, sec_detail = ensure_security_module()
    user_dic_info = detect_hancom_user_dictionaries()

    best = exes[0] if exes else {}
    exe_path = best.get("exe_path", "")
    file_version = best.get("file_version", "")
    major_version = int(best.get("major_version", "0") or 0)
    product_name = best.get("product_name", "")

    # Detect broken COM registration pointing to a removed Hwp.exe
    com_target_missing = bool(com_ok and com_target_exe and not Path(com_target_exe).exists())
    if com_ok and not com_target_missing:
        status = HancomStatus.COM_READY
        rec_mode = EngineMode.COM
        if not product_name and com_target_exe and Path(com_target_exe).exists():
            exe_path = com_target_exe
            file_version = get_pe_file_version(Path(com_target_exe))
            major_version, product_name = parse_hancom_version_info(file_version)
        summary = f"{product_name or '한컴오피스'} COM 정상 연결 ({prog_id})"
    elif com_ok and com_target_missing and exe_path:
        status = HancomStatus.COM_BROKEN_PATH
        rec_mode = EngineMode.NOCOM_UIA
        summary = (
            f"{product_name or '한컴오피스'} 감지됨 — COM이 삭제된 구버전 경로를 가리켜 호환(No-COM) 모드로 동작합니다."
        )
    elif exe_path:
        status = HancomStatus.EXE_ONLY_NO_COM
        rec_mode = EngineMode.NOCOM_UIA
        summary = (
            f"{product_name or '한컴오피스'} 감지됨 (COM 미등록) — 호환(No-COM) 모드로 바로 점검할 수 있습니다."
        )
    else:
        status = HancomStatus.NOT_INSTALLED
        rec_mode = EngineMode.LOCAL_ONLY
        summary = "한컴오피스 미설치 — 생기부 5대 기재요령 및 연속 공백 로컬 점검만 가능합니다."

    return {
        "com_registered": bool(com_ok and not com_target_missing),
        "raw_com_registered": bool(com_ok),
        "prog_id": prog_id,
        "clsid": clsid,
        "com_target_exe": com_target_exe,
        "security_module_ok": sec_ok,
        "security_module_detail": sec_detail,
        "status": status.value,
        "recommended_engine_mode": rec_mode.value,
        "exe_path": exe_path,
        "file_version": file_version,
        "major_version": major_version,
        "product_name": product_name,
        "installed_exes": exes,
        "legacy_conflict_dirs": legacy_dirs,
        "hconfig_path": hconfig_path,
        "user_dict_found": bool(user_dic_info["found"]),
        "user_dict_files": user_dic_info["files"],
        "user_dict_summary": str(user_dic_info["summary"]),
        "summary": summary,
    }


def exe_supports_regserver(exe_path: Path) -> bool:
    """Check whether a Hwp.exe binary contains the -regserver / /regserver switch."""
    try:
        if not exe_path.exists():
            return False
        raw = exe_path.read_bytes()
        return (b"regserver" in raw.lower()) or ("regserver".encode("utf-16le") in raw.lower())
    except OSError:
        return False


def launch_hancom_com_repair(exe_path: str = "", hconfig_path: str = "") -> tuple[bool, str]:
    """Attempt sanctioned Hancom COM repair via HConfig or elevated Hwp.exe -regserver (user UAC prompt).

    Never bypasses UAC or permissions — invokes standard Windows ShellExecuteW 'runas' when needed.
    """
    if exe_path:
        p_exe = Path(exe_path)
        if p_exe.exists() and exe_supports_regserver(p_exe):
            try:
                rc = ctypes.windll.shell32.ShellExecuteW(
                    None, "runas", str(p_exe), "-regserver", str(p_exe.parent), 0
                )
                if rc > 32:
                    return True, (
                        "한글 COM 서버 재등록(-regserver)을 요청했습니다. "
                        "잠시 후 [환경 다시 확인]을 눌러 연결 상태를 확인해 주세요."
                    )
            except Exception as exc:
                return False, f"관리자 권한 재등록 실행 실패: {exc}"

    if hconfig_path and Path(hconfig_path).exists():
        try:
            subprocess.Popen([hconfig_path], close_fds=True)
            return True, (
                "한컴 기본 설정(HConfig)을 실행했습니다. [기본값으로 설정]을 진행한 뒤 "
                "[환경 다시 확인]을 눌러주세요."
            )
        except Exception as exc:
            return False, f"한컴 기본 설정 실행 실패: {exc}"

    return False, (
        "현재 설치된 한글 빌드(예: 한글 Edu)는 직접 -regserver 등록을 지원하지 않거나 "
        "한컴 기본 설정 도구를 찾을 수 없습니다.\n"
        "별도 복구 없이도 본 프로그램의 [호환(No-COM) 모드]로 .hwpx 파일을 정상 점검할 수 있습니다."
    )

"""Version-agnostic Win32 + UIA helpers for Hancom Office (2010 / 2014 / NEO / 2018 / 2020 / 2022 / 2024 / Edu).

Shared by BOTH Tier 1 (COM Engine) and Tier 2 (No-COM Direct Hwp.exe Engine):
- Multi-strategy window stealth (DWMWA_CLOAK + toolwindow/noactivate + offscreen/layered fallback)
- Automatic detection of floating SpellCheck dialogs, 2020~2024 docked Task Panes,
  completion popups (#32770 / HncDialog by static body text), and security approval popups
- Label-first + positional-fallback UIA/Win32 control mapping (supports WPF & 2014/NEO MFC dialogs)
- Version-agnostic button invocation (UIA InvokePattern -> Win32 BM_CLICK -> dynamic Alt+<mnemonic>)
"""

from __future__ import annotations

import ctypes
import re
import time
from dataclasses import dataclass, field

from saenggibu_checker.whitelist import normalize_hwp_token

_ALT_SUFFIX_RE = re.compile(r"\s*(?:\(([A-Z])\)|ALT\+([A-Z]))\s*$", re.IGNORECASE)
_DWMWA_CLOAK = 13
_WM_GETTEXT = 0x000D
_WM_GETTEXTLENGTH = 0x000E
_BM_CLICK = 0x00F5

SPELL_DIALOG_TITLES: tuple[str, ...] = (
    "맞춤법 검사/교정",
    "맞춤법 검사",
    "맞춤법 도우미",
    "맞춤법",
)

COMPLETION_POPUP_TEXT_KEYWORDS: tuple[str, ...] = (
    "맞춤법 검사를 끝냈",
    "검사를 끝냈",
    "끝까지 검사",
    "틀린 곳을 찾지 못",
    "틀린 곳이 없",
    "처음부터 계속",
    "계속 검사하시겠습니까",
    "검사를 마쳤습니다",
)

SECURITY_POPUP_KEYWORDS: tuple[str, ...] = (
    "접근하려는 시도",
    "접근 허용",
    "보안 모듈",
    "모두 허용",
)

DISMISSABLE_STARTUP_POPUP_KEYWORDS: tuple[str, ...] = (
    "복구",
    "임시 파일",
    "업데이트",
    "새 버전",
    "알림",
    "읽기 전용",
)


def clean_alt_hint(text: str) -> str:
    if not text:
        return ""
    return normalize_hwp_token(_ALT_SUFFIX_RE.sub("", text).strip())


def extract_mnemonic_letter(name: str, access_key: str = "") -> str:
    """Extract shortcut letter from UIA AccessKey (e.g. 'Alt+D') or button label (e.g. '지나감(D)')."""
    for src in (access_key, name):
        if not src:
            continue
        m = re.search(r"(?:ALT\+|\()([A-Z])\)?", src, re.IGNORECASE)
        if m:
            return m.group(1).upper()
    return ""


def read_win32_text(hwnd: int) -> str:
    """Read text directly via Win32 WM_GETTEXT (works reliably on 2014/NEO MFC Edit & RichEdit controls)."""
    if not hwnd:
        return ""
    try:
        user32 = ctypes.windll.user32
        length = int(user32.SendMessageW(hwnd, _WM_GETTEXTLENGTH, 0, 0))
        if length <= 0 or length > 65535:
            return ""
        buf = ctypes.create_unicode_buffer(length + 2)
        copied = int(user32.SendMessageW(hwnd, _WM_GETTEXT, length + 1, buf))
        return buf.value[:copied].strip() if copied > 0 else ""
    except Exception:
        return ""


def read_ctrl_text(ctrl, is_win32_edit: bool = False) -> str:
    """Fast 4-tier control text reader supporting WPF (2018~2024) AND Win32/MFC (2010/2014/NEO).

    On WPF controls (`is_win32_edit=False`), reads `.Name` directly in ~0.5ms without extra COM roundtrips.
    """
    if ctrl is None:
        return ""
    if is_win32_edit:
        try:
            vp = ctrl.GetValuePattern()
            if vp and vp.Value is not None and str(vp.Value).strip():
                return str(vp.Value).strip()
        except Exception:
            pass
        try:
            nh = int(getattr(ctrl, "NativeWindowHandle", 0) or 0)
            if nh:
                wtxt = read_win32_text(nh)
                if wtxt:
                    return wtxt
        except Exception:
            pass

    # Fast path (~0.5ms): Hancom WPF DocumentControl / EditControl / ListItemControl expose live text in .Name
    try:
        name = ctrl.Name
        if name and name.strip():
            return name.strip()
    except Exception:
        pass

    # Fallbacks for non-WPF or empty .Name controls
    try:
        vp = ctrl.GetValuePattern()
        if vp and vp.Value:
            return str(vp.Value).strip()
    except Exception:
        pass
    try:
        tp = ctrl.GetTextPattern()
        if tp:
            txt = tp.DocumentRange.GetText(-1)
            if txt and txt.strip():
                return txt.strip()
    except Exception:
        pass
    try:
        nh = int(getattr(ctrl, "NativeWindowHandle", 0) or 0)
        if nh:
            wtxt = read_win32_text(nh)
            if wtxt:
                return wtxt
    except Exception:
        pass
    return ""


def make_window_stealth(hwnd: int) -> None:
    """Hide a Hancom window cleanly across Win32/MFC (2014/NEO) and WPF (2018~2024) without blocking UIA."""
    if not hwnd:
        return
    try:
        import win32con
        import win32gui

        if not win32gui.IsWindow(hwnd):
            return
        try:
            ex = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
            new_ex = (
                (ex | win32con.WS_EX_TOOLWINDOW | win32con.WS_EX_NOACTIVATE)
                & ~win32con.WS_EX_APPWINDOW
            )
            if new_ex != ex:
                win32gui.SetWindowLong(hwnd, win32con.GWL_EXSTYLE, new_ex)
        except Exception:
            pass
        # Try layered alpha=0 (works on standard dialogs; WPF HwndWrapper main frames may reject error 87)
        try:
            ex2 = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
            if not (ex2 & win32con.WS_EX_LAYERED):
                win32gui.SetWindowLong(hwnd, win32con.GWL_EXSTYLE, ex2 | win32con.WS_EX_LAYERED | win32con.WS_EX_TRANSPARENT)
            win32gui.SetLayeredWindowAttributes(hwnd, 0, 0, win32con.LWA_ALPHA)
        except Exception:
            pass
        # Always move off-screen as universal zero-flicker stealth guarantee (avoids DWMWA_CLOAK UIA stalls!)
        try:
            win32gui.SetWindowPos(
                hwnd,
                win32con.HWND_BOTTOM,
                -32000,
                -32000,
                0,
                0,
                win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE,
            )
        except Exception:
            pass
    except Exception:
        pass


def unhide_window(hwnd: int) -> None:
    """Restore visibility of a popup (e.g. Hancom security approval dialog) so the teacher can click it."""
    if not hwnd:
        return
    try:
        import win32con
        import win32gui

        if not win32gui.IsWindow(hwnd):
            return
        try:
            cloak = ctypes.c_int(0)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, _DWMWA_CLOAK, ctypes.byref(cloak), ctypes.sizeof(cloak)
            )
        except Exception:
            pass
        ex = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
        restored = ex & ~(win32con.WS_EX_TRANSPARENT | win32con.WS_EX_NOACTIVATE)
        if restored != ex:
            win32gui.SetWindowLong(hwnd, win32con.GWL_EXSTYLE, restored)
        if restored & win32con.WS_EX_LAYERED:
            win32gui.SetLayeredWindowAttributes(hwnd, 0, 255, win32con.LWA_ALPHA)
        win32gui.ShowWindow(hwnd, win32con.SW_SHOW)
        win32gui.SetWindowPos(
            hwnd,
            win32con.HWND_TOPMOST,
            0,
            0,
            0,
            0,
            win32con.SWP_NOMOVE | win32con.SWP_NOSIZE,
        )
    except Exception:
        pass


def post_alt_key(hwnd: int, letter: str, activate_first: bool = True) -> None:
    """Send Alt+<letter> to a Hancom dialog (works even when hidden/offscreen via WM_ACTIVATE)."""
    if not hwnd or not letter:
        return
    try:
        import win32con
        import win32gui

        if activate_first:
            win32gui.PostMessage(hwnd, win32con.WM_ACTIVATE, win32con.WA_ACTIVE, 0)
        vk = ord(letter.upper())
        ch = ord(letter.lower())
        lparam_down = (1 << 29) | 1
        lparam_up = lparam_down | (1 << 30) | (1 << 31)
        win32gui.PostMessage(hwnd, win32con.WM_SYSKEYDOWN, vk, lparam_down)
        win32gui.PostMessage(hwnd, win32con.WM_SYSCHAR, ch, lparam_down)
        win32gui.PostMessage(hwnd, win32con.WM_SYSKEYUP, vk, lparam_up)
    except Exception:
        pass


def post_key(hwnd: int, vk: int) -> None:
    if not hwnd:
        return
    try:
        import win32con
        import win32gui

        win32gui.PostMessage(hwnd, win32con.WM_KEYDOWN, vk, 1)
        win32gui.PostMessage(hwnd, win32con.WM_KEYUP, vk, (1 << 30) | (1 << 31) | 1)
    except Exception:
        pass


def post_close_window(hwnd: int) -> None:
    if not hwnd:
        return
    try:
        import win32con
        import win32gui

        win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
    except Exception:
        pass


def read_dialog_body_text(hwnd: int) -> str:
    """Concatenate child Static/Text control texts of a Win32 dialog (~0.3ms)."""
    if not hwnd:
        return ""
    import win32gui

    parts: list[str] = []

    def _cb(child_hwnd, _):
        try:
            cls = (win32gui.GetClassName(child_hwnd) or "").lower()
            if "static" in cls or "text" in cls or "edit" in cls:
                t = (win32gui.GetWindowText(child_hwnd) or "").strip()
                if not t:
                    t = read_win32_text(child_hwnd)
                if t:
                    parts.append(t)
        except Exception:
            pass
        return True

    try:
        win32gui.EnumChildWindows(hwnd, _cb, None)
    except Exception:
        pass
    return " ".join(parts)


@dataclass(slots=True)
class HancomWindowScan:
    main_hwnd: int = 0
    spell_hwnd: int = 0
    popup_hwnd: int = 0
    popup_title: str = ""
    popup_body: str = ""
    security_popup_hwnd: int = 0


def scan_hancom_windows(target_pid: int | None) -> HancomWindowScan:
    """Ultra-fast (~0.3ms) Win32 window scanner across all Hancom versions (2010~2024 / Edu)."""
    import win32gui
    import win32process

    res = HancomWindowScan()

    def cb(hwnd, _):
        try:
            if not win32gui.IsWindowVisible(hwnd):
                return True
            if target_pid is not None:
                _, pid = win32process.GetWindowThreadProcessId(hwnd)
                if pid != target_pid:
                    return True
            cls = win32gui.GetClassName(hwnd) or ""
            title = win32gui.GetWindowText(hwnd) or ""

            if cls == "FrameWindowImpl" or cls.startswith("HwpApp:") or ("한글" in title and "맞춤법" not in title and cls != "#32770"):
                if not res.main_hwnd and ("FrameWindow" in cls or "HwpApp" in cls or " - 한글" in title or title.startswith("빈 문서")):
                    res.main_hwnd = hwnd
                return True

            if not title and cls != "#32770":
                return True

            # CRITICAL: Hancom 2018~2024 Edu completion popup is a WPF HwndWrapper titled '맞춤법 검사기'
            # (NOT '#32770'), which would otherwise match SPELL_DIALOG_TITLES ('맞춤법 검사'/'맞춤법')!
            if "맞춤법 검사기" in title and "맞춤법 검사/교정" not in title:
                res.popup_hwnd = hwnd
                res.popup_title = title
                res.popup_body = read_dialog_body_text(hwnd) if (cls == "#32770" or "Dialog" in cls) else ""
                return True

            if any(t in title for t in SPELL_DIALOG_TITLES):
                # Distinguish the main spellcheck dialog from a small alert popup titled '맞춤법 검사/교정'
                body = read_dialog_body_text(hwnd) if cls == "#32770" else ""
                if cls == "#32770" and any(k in body for k in COMPLETION_POPUP_TEXT_KEYWORDS):
                    res.popup_hwnd = hwnd
                    res.popup_title = title
                    res.popup_body = body
                else:
                    res.spell_hwnd = hwnd
                return True

            # Check security approval popup OR completion/alert popups
            is_dialog_cls = cls == "#32770" or "Dialog" in cls or "HwndWrapper" in cls
            if is_dialog_cls:
                # Only enumerate Win32 child static text on Win32 dialogs (WPF HwndWrapper has no Win32 Statics)
                body = read_dialog_body_text(hwnd) if (cls == "#32770" or "Dialog" in cls) else ""
                combined = f"{title} {body}"
                if any(k in combined for k in SECURITY_POPUP_KEYWORDS):
                    res.security_popup_hwnd = hwnd
                    return True
                if any(k in combined for k in COMPLETION_POPUP_TEXT_KEYWORDS) or any(
                    k in title for k in ("맞춤법 검사기", "끝까지", "끝냈", "틀린 곳", "알림", "확인", "한글", "한/글", "\uf53a글")
                ):
                    res.popup_hwnd = hwnd
                    res.popup_title = title
                    res.popup_body = body
        except Exception:
            pass
        return True

    try:
        win32gui.EnumWindows(cb, None)
    except Exception:
        pass
    return res


def dismiss_popup_hwnd(pop_hwnd: int, pop_title: str = "", stealth: bool = True) -> None:
    """Dismiss a Hancom completion/alert popup cleanly across Win32 (#32770) and WPF dialogs."""
    if not pop_hwnd:
        return
    import win32con
    import win32gui

    if stealth:
        make_window_stealth(pop_hwnd)

    # First try clicking '아니오' / '확인' / '닫기' button directly via Win32 BM_CLICK
    clicked = False

    def _find_btn(child_hwnd, _):
        nonlocal clicked
        if clicked:
            return False
        try:
            cls = (win32gui.GetClassName(child_hwnd) or "").lower()
            if "button" in cls:
                txt = (win32gui.GetWindowText(child_hwnd) or "").replace("&", "").strip()
                if any(k in txt for k in ("아니오", "아니요", "확인", "닫기", "취소")):
                    win32gui.PostMessage(child_hwnd, _BM_CLICK, 0, 0)
                    clicked = True
                    return False
        except Exception:
            pass
        return True

    try:
        win32gui.EnumChildWindows(pop_hwnd, _find_btn, None)
    except Exception:
        pass

    if not clicked:
        post_alt_key(pop_hwnd, "N")
        time.sleep(0.03)
    post_key(pop_hwnd, win32con.VK_ESCAPE)
    time.sleep(0.03)
    post_close_window(pop_hwnd)
    time.sleep(0.04)


def _invoke_button(btn, fallback_hwnd: int, fallback_key: str) -> bool:
    """Invoke a Hancom dialog button reliably across BOTH WPF (2018~2024) and Win32/MFC (2010/2014/NEO).

    CRITICAL: On Hancom 2018~2024 WPF dialogs (`NativeWindowHandle == 0`), UIA `InvokePattern.Invoke()`
    silently no-ops on custom buttons like '시작 : ALT+D'. Using `WM_ACTIVATE` + `Alt+<mnemonic>` works
    reliably even on offscreen/stealth windows! On Win32/MFC buttons (`NativeWindowHandle != 0`),
    `BM_CLICK` works directly.
    """
    if btn is not None:
        # 1) Win32/MFC native button (2010/2014/NEO): direct BM_CLICK
        try:
            nh = int(getattr(btn, "NativeWindowHandle", 0) or 0)
            if nh:
                import win32gui

                win32gui.PostMessage(nh, _BM_CLICK, 0, 0)
                return True
        except Exception:
            pass

        # 2) WPF dialog (2018~2024 / Edu): WM_ACTIVATE + dynamic Alt+<mnemonic>
        if fallback_hwnd:
            letter = fallback_key
            if not letter:
                try:
                    letter = extract_mnemonic_letter(
                        str(getattr(btn, "Name", "") or ""),
                        str(getattr(btn, "AccessKey", "") or ""),
                    )
                except Exception:
                    letter = ""
            if letter:
                post_alt_key(fallback_hwnd, letter, activate_first=True)
                return True

        # 3) UIA InvokePattern fallback (e.g. docked panes or buttons without mnemonic)
        try:
            ip = btn.GetInvokePattern()
            if ip is not None:
                ip.Invoke()
                return True
        except Exception:
            pass

    if fallback_hwnd and fallback_key:
        post_alt_key(fallback_hwnd, fallback_key, activate_first=True)
        return True
    return False


@dataclass
class SpellDialogAdapter:
    """Version-agnostic controller for Hancom's SpellCheck dialog or docked Task Pane."""

    hwnd: int
    root_ctrl: object
    is_docked_pane: bool = False
    doc_context: object = None
    doc_help: object = None
    edit_replace: object = None
    edit_category: object = None
    edit_wrong: object = None
    list_suggestions: object = None
    start_btn: object = None
    skip_btn: object = None
    close_btn: object = None
    skip_mnemonic: str = "D"
    start_mnemonic: str = "D"
    is_win32_dialog: bool = False
    all_buttons: dict[str, object] = field(default_factory=dict)

    @classmethod
    def attach(cls, dlg_hwnd: int, main_hwnd: int = 0) -> "SpellDialogAdapter | None":
        """Attach to floating SpellCheck dialog OR docked SpellCheck Task Pane inside main_hwnd."""
        import uiautomation as auto

        root = None
        is_docked = False
        target_hwnd = dlg_hwnd

        if dlg_hwnd:
            try:
                root = auto.ControlFromHandle(dlg_hwnd)
            except Exception:
                root = None

        if root is None and main_hwnd:
            # 2020~2024 docked SpellCheck Task Pane fallback: search descendants of main_hwnd
            try:
                main_ctrl = auto.ControlFromHandle(main_hwnd)
                root = cls._find_docked_spell_pane(main_ctrl)
                if root is not None:
                    is_docked = True
                    target_hwnd = int(getattr(root, "NativeWindowHandle", 0) or main_hwnd)
            except Exception:
                root = None

        if root is None:
            return None

        adapter = cls(hwnd=target_hwnd, root_ctrl=root, is_docked_pane=is_docked)
        adapter._scan_controls()
        return adapter

    @staticmethod
    def _find_docked_spell_pane(main_ctrl) -> object | None:
        """Locate a docked '맞춤법' pane inside Hancom's main FrameWindowImpl (shallow fast search)."""
        found = None

        def walk(node, depth: int = 0) -> None:
            nonlocal found
            if found is not None or depth > 3:
                return
            try:
                name = (node.Name or "").strip()
                ct = node.ControlTypeName or ""
                if ct in ("PaneControl", "WindowControl", "CustomControl", "GroupControl") and any(
                    t in name for t in SPELL_DIALOG_TITLES
                ):
                    found = node
                    return
                for ch in node.GetChildren():
                    walk(ch, depth + 1)
            except Exception:
                pass

        walk(main_ctrl)
        return found

    def _scan_controls(self) -> None:
        """Walk UIA tree (up to depth 10) and map controls semantically + positionally."""
        docs: list[object] = []
        edits: list[object] = []
        lists: list[object] = []
        btns: dict[str, object] = {}
        ordered_nodes: list[tuple[str, str, object]] = []

        def walk(node, depth: int = 0) -> None:
            if depth > 10:
                return
            try:
                ct = node.ControlTypeName or ""
                name = (node.Name or "").strip()
                aid = (node.AutomationId or "").strip()
                ordered_nodes.append((ct, f"{name} {aid}".strip(), node))
                if ct == "DocumentControl":
                    docs.append(node)
                elif ct == "EditControl":
                    edits.append(node)
                elif ct in ("ListControl", "DataGridControl"):
                    lists.append(node)
                elif ct == "ButtonControl":
                    key = name or aid or f"btn_{len(btns)}"
                    btns[key] = node
                for ch in node.GetChildren():
                    walk(ch, depth + 1)
            except Exception:
                pass

        walk(self.root_ctrl)
        self.all_buttons = btns

        # Semantic button matching across 2010/2014/NEO/2018/2020/2022/2024
        # IMPORTANT: Never match '계속 지나가기' (Skip All) as single-step skip_btn!
        self.start_btn = next(
            (b for k, b in btns.items() if k.startswith("시작") or "검사 시작" in k),
            None,
        )
        self.skip_btn = next(
            (
                b for k, b in btns.items()
                if "계속" not in k and "모두" not in k
                and any(w in k for w in ("지나감", "건너뛰", "무시", "다음 오류"))
            ),
            None,
        )
        self.close_btn = next(
            (b for k, b in btns.items() if k == "닫기" or k.startswith("닫기") or k == "취소"),
            None,
        )

        if self.start_btn is not None:
            m = extract_mnemonic_letter(
                str(getattr(self.start_btn, "Name", "") or ""),
                str(getattr(self.start_btn, "AccessKey", "") or ""),
            )
            if m:
                self.start_mnemonic = m

        if self.skip_btn is not None:
            m = extract_mnemonic_letter(
                str(getattr(self.skip_btn, "Name", "") or ""),
                str(getattr(self.skip_btn, "AccessKey", "") or ""),
            )
            if m:
                self.skip_mnemonic = m

        # Semantic label-neighbor matching (for Win32/MFC 2014/NEO & 2024 UI variations)
        for i, (ct, meta, _node) in enumerate(ordered_nodes):
            if ct != "TextControl":
                continue
            # Find next Edit/Document/List within 3 siblings
            nxt_ctrl = None
            nxt_ct = ""
            for j in range(i + 1, min(len(ordered_nodes), i + 4)):
                c_t, _, c_n = ordered_nodes[j]
                if c_t in ("EditControl", "DocumentControl", "ListControl"):
                    nxt_ctrl = c_n
                    nxt_ct = c_t
                    break
            if nxt_ctrl is None:
                continue
            if ("바꿀" in meta or "대치" in meta) and nxt_ct == "EditControl" and self.edit_replace is None:
                self.edit_replace = nxt_ctrl
            elif ("오류" in meta or "유형" in meta or "종류" in meta) and nxt_ct == "EditControl" and self.edit_category is None:
                self.edit_category = nxt_ctrl
            elif ("틀린" in meta or "잘못" in meta) and nxt_ct in ("EditControl", "DocumentControl") and self.edit_wrong is None:
                self.edit_wrong = nxt_ctrl
            elif ("추천" in meta or "후보" in meta) and nxt_ct == "ListControl" and self.list_suggestions is None:
                self.list_suggestions = nxt_ctrl
            elif ("도움말" in meta or "설명" in meta) and nxt_ct in ("DocumentControl", "EditControl") and self.doc_help is None:
                self.doc_help = nxt_ctrl

        # Positional fallbacks (matches 2018/2020/2022/2024 WPF layout identically to proven baseline)
        if self.doc_context is None and len(docs) >= 1:
            self.doc_context = docs[0]
        if self.doc_help is None and len(docs) >= 2:
            self.doc_help = docs[1]
        if self.edit_replace is None and len(edits) >= 1:
            self.edit_replace = edits[0]
        if self.edit_category is None and len(edits) >= 2:
            self.edit_category = edits[1]
        # On pure Win32/MFC dialogs with 0 DocumentControl and 3+ EditControls: map extra edits to context/help
        if self.doc_context is None and len(edits) >= 3:
            self.doc_context = edits[0]
            if self.edit_replace == edits[0]:
                self.edit_replace = edits[1]
            if self.edit_category == edits[1] and len(edits) >= 3:
                self.edit_category = edits[2]
            if self.doc_help is None and len(edits) >= 4:
                self.doc_help = edits[3]
        if self.list_suggestions is None and len(lists) >= 1:
            self.list_suggestions = lists[0]

        # Detect once whether this is a Win32/MFC dialog (2010/2014/NEO) vs WPF dialog (2018~2024)
        try:
            probe_ctrl = self.edit_replace or self.start_btn
            self.is_win32_dialog = bool(probe_ctrl is not None and int(getattr(probe_ctrl, "NativeWindowHandle", 0) or 0))
        except Exception:
            self.is_win32_dialog = False

    def needs_start(self) -> bool:
        if self.start_btn is None:
            return False
        try:
            name = (self.start_btn.Name or "").strip()
            return bool(self.start_btn.IsEnabled) and (name.startswith("시작") or "검사 시작" in name)
        except Exception:
            return True

    def is_start_ready_again(self) -> bool:
        return self.needs_start()

    def trigger_start(self) -> None:
        if not _invoke_button(self.start_btn, self.hwnd, self.start_mnemonic):
            post_alt_key(self.hwnd, self.start_mnemonic, activate_first=True)

    def trigger_skip(self) -> None:
        # Fast path for WPF floating dialog: single WM_ACTIVATE + Alt+<mnemonic> (~0.1ms, zero UIA query!)
        if not self.is_win32_dialog and not self.is_docked_pane and self.hwnd and self.skip_mnemonic:
            post_alt_key(self.hwnd, self.skip_mnemonic, activate_first=True)
            return
        btn = self.skip_btn or self.start_btn
        if not _invoke_button(btn, self.hwnd, self.skip_mnemonic):
            post_alt_key(self.hwnd, self.skip_mnemonic, activate_first=True)

    def trigger_close(self) -> None:
        if not self.is_docked_pane and self.hwnd:
            post_close_window(self.hwnd)
            return
        if self.close_btn is not None:
            if _invoke_button(self.close_btn, self.hwnd, ""):
                return
        if self.hwnd:
            import win32con

            post_key(self.hwnd, win32con.VK_ESCAPE)

    def read_poll_signature(self) -> tuple[str, str, str]:
        """Ultra-fast (~1.5ms) minimal UIA read for advance polling: (context, first_edit, category)."""
        w32 = self.is_win32_dialog
        context = normalize_hwp_token(read_ctrl_text(self.doc_context, is_win32_edit=w32)) if self.doc_context is not None else ""
        first_edit = clean_alt_hint(read_ctrl_text(self.edit_replace, is_win32_edit=w32)) if self.edit_replace is not None else ""
        category = clean_alt_hint(read_ctrl_text(self.edit_category, is_win32_edit=w32)) if self.edit_category is not None else ""
        return context, first_edit, category

    def read_fields(
        self,
        read_help: bool = True,
        read_list: bool = False,
    ) -> tuple[str, str, list[str], str, str, str]:
        """Read current spellcheck dialog state.

        Returns `(context, help_text, suggestions, category, first_edit, wrong_word_hint)`.
        """
        w32 = self.is_win32_dialog
        context = normalize_hwp_token(read_ctrl_text(self.doc_context, is_win32_edit=w32)) if self.doc_context is not None else ""
        first_edit = clean_alt_hint(read_ctrl_text(self.edit_replace, is_win32_edit=w32)) if self.edit_replace is not None else ""
        category = clean_alt_hint(read_ctrl_text(self.edit_category, is_win32_edit=w32)) if self.edit_category is not None else ""
        help_text = normalize_hwp_token(read_ctrl_text(self.doc_help, is_win32_edit=w32)) if (read_help and self.doc_help is not None) else ""
        wrong_hint = clean_alt_hint(read_ctrl_text(self.edit_wrong, is_win32_edit=w32)) if self.edit_wrong is not None else ""

        suggestions: list[str] = []
        if read_list and self.list_suggestions is not None:
            try:
                for li in self.list_suggestions.GetChildren():
                    if li.ControlTypeName in ("ListItemControl", "DataItemControl"):
                        val = read_ctrl_text(li, is_win32_edit=w32)
                        if val:
                            suggestions.append(normalize_hwp_token(val))
            except Exception:
                pass
        if first_edit and not suggestions:
            suggestions.append(first_edit)
        return context, help_text, suggestions, category, first_edit, wrong_hint

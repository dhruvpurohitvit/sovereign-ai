"""
The windows of other programs, through UI Automation: the interface that screen readers use on Windows.

It names the controls of a window and operates one of them directly. No mouse or keyboard is imitated, so nothing can
land in another window. Which programs may be used, and who has to agree, is decided in backend/desktop.py.

Everything runs in one thread of its own, because the interface belongs to the thread that opened it.
"""

from __future__ import annotations

import ctypes
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from ctypes import wintypes
from dataclasses import dataclass, field
from typing import Any

import psutil

from backend import desktop_browser

MAX_CONTROLS = 150
MAX_WINDOWS = 5
MAX_NAME = 200
MAX_TEXT = 1000
ANSWER_MS = 3000  # a program that hangs must not hang the server
KINDS = {50000: "button", 50002: "check box", 50003: "combo box", 50004: "text box", 50005: "link", 50007: "list item",
         50011: "menu item", 50013: "radio button", 50019: "tab", 50020: "text", 50024: "tree item", 50030: "document",
         50031: "split button"}


class Gone(Exception):
    """The control is not what it was when it was read."""


@dataclass(frozen=True)
class Window:
    handle: int
    pid: int
    program: str  # full path
    title: str
    store_id: str = ""  # of an app from the Store, whose path changes with every update

    @property
    def key(self) -> str:
        """What the owner allows, and what opens the app."""
        return self.store_id or self.program


@dataclass(frozen=True)
class Control:
    kind: str
    name: str
    text: str
    window: str  # the title
    can_press: bool
    can_type: bool
    pid: int
    element: Any = field(repr=False, compare=False, default=None)


_thread = ThreadPoolExecutor(1, "desktop")
_automation = None
_automation_lock = threading.Lock()


def _in_thread(work, *args):
    return _thread.submit(work, *args).result(timeout=30)


def _client():
    """The interface and its constants. Imported here: other systems do not have it."""
    global _automation
    with _automation_lock:
        if _automation is None:
            sys.coinit_flags = 0  # read by comtypes when it is imported: no message loop needed in this thread
            import comtypes.client

            # The import does this for the thread that imports it first, which may be another one.
            comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
            comtypes.client.GetModule("UIAutomationCore.dll")
            from comtypes.gen import UIAutomationClient as names

            client = comtypes.client.CreateObject(names.CUIAutomation8, interface=names.IUIAutomation2)
            client.ConnectionTimeout = client.TransactionTimeout = ANSWER_MS
            _automation = client, names
        return _automation


# ----------------------------------------------------------------- windows

def windows() -> list[Window]:
    """The visible windows on the screen. Those of programs this account may not look at are left out."""
    user32, dwm = ctypes.WinDLL("user32"), ctypes.WinDLL("dwmapi")
    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [callback, wintypes.LPARAM]
    user32.EnumChildWindows.argtypes = [wintypes.HWND, callback, wintypes.LPARAM]
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    dwm.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]

    def handles(enumerate_them, *first) -> list[int]:
        found = []

        def add(handle, _):
            found.append(handle)
            return True

        enumerate_them(*first, callback(add), 0)
        return found

    def pid_of(handle: int) -> int:
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(handle, ctypes.byref(pid))
        return pid.value

    result = []
    for handle in handles(user32.EnumWindows):
        hidden = wintypes.DWORD()
        dwm.DwmGetWindowAttribute(handle, 14, ctypes.byref(hidden), 4)  # DWMWA_CLOAKED: visible, but not shown
        if not user32.IsWindowVisible(handle) or hidden.value:
            continue
        title = ctypes.create_unicode_buffer(MAX_NAME)
        user32.GetWindowTextW(handle, title, MAX_NAME)
        try:
            pid = pid_of(handle)
            program = psutil.Process(pid).exe()
            if program.lower().endswith("\\applicationframehost.exe"):
                # One system program draws the frame of every Store app. The app itself is a window inside it.
                inside = next((child for child in handles(user32.EnumChildWindows, handle) if pid_of(child) != pid), None)
                if inside is None:
                    continue
                handle, pid = inside, pid_of(inside)
                program = psutil.Process(pid).exe()
        except psutil.Error:
            continue
        if program.lower().endswith("\\chrome.exe") and _is_separate(pid):
            result.append(Window(handle, pid, desktop_browser.PROGRAM, title.value, desktop_browser.KEY))
        else:
            result.append(Window(handle, pid, program, title.value, _store_id(pid)))
    return result


def _is_separate(pid: int) -> bool:
    try:
        return desktop_browser.is_ours(psutil.Process(pid).cmdline())
    except psutil.Error:
        return False


def _store_id(pid: int) -> str:
    kernel = ctypes.WinDLL("kernel32")
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.GetApplicationUserModelId.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.UINT), wintypes.LPWSTR]
    process = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not process:
        return ""
    try:
        size = wintypes.UINT(256)
        text = ctypes.create_unicode_buffer(256)
        return text.value if kernel.GetApplicationUserModelId(process, ctypes.byref(size), text) == 0 else ""
    finally:
        kernel.CloseHandle(process)


# ---------------------------------------------------------------- controls

def read(of: list[Window]) -> list[Control]:
    """The controls of these windows. What stands in a password box is never read."""
    import comtypes

    try:
        return _in_thread(_read, of)
    except comtypes.COMError:  # a busy or changing window: once more
        time.sleep(0.5)
        return _in_thread(_read, of)


def _read(of: list[Window]) -> list[Control]:
    import comtypes

    client, names = _client()
    cache = client.CreateCacheRequest()
    press = (names.UIA_IsInvokePatternAvailablePropertyId, names.UIA_IsTogglePatternAvailablePropertyId,
             names.UIA_IsSelectionItemPatternAvailablePropertyId, names.UIA_IsExpandCollapsePatternAvailablePropertyId)
    for number in (*press, names.UIA_NamePropertyId, names.UIA_ControlTypePropertyId, names.UIA_ProcessIdPropertyId,
                   names.UIA_IsPasswordPropertyId, names.UIA_IsEnabledPropertyId, names.UIA_ValueIsReadOnlyPropertyId,
                   names.UIA_IsValuePatternAvailablePropertyId):
        cache.AddProperty(number)
    shown = client.CreateAndCondition(client.ControlViewCondition,
                                      client.CreatePropertyCondition(names.UIA_IsOffscreenPropertyId, False))
    controls = []
    for window in of[:MAX_WINDOWS]:
        browser = window.key == desktop_browser.KEY
        found = client.ElementFromHandle(window.handle).FindAllBuildCache(names.TreeScope_Descendants, shown, cache)
        for index in range(found.Length):
            element = found.GetElement(index)
            kind = KINDS.get(element.CachedControlType)
            # Another process inside the window is not the program that was allowed: a web page, for example.
            if kind is None or element.CachedProcessId != window.pid:
                continue
            secret = bool(element.CachedIsPassword)
            value = bool(element.GetCachedPropertyValue(names.UIA_IsValuePatternAvailablePropertyId))
            enabled = bool(element.CachedIsEnabled)
            try:
                text = "(a password box)" if secret else \
                    str(element.GetCurrentPropertyValue(names.UIA_ValueValuePropertyId) or "")[:MAX_TEXT] if value else ""
            except comtypes.COMError:
                continue  # it is gone: the window was still changing
            name = (element.CachedName or "")[:MAX_NAME]
            controls.append(Control(
                kind, name, "" if text == name else text, window.title,
                # A link opens another program, usually the browser. Text that can be pressed is nearly always a display.
                enabled and (kind != "link" or browser) and kind != "text" and any(element.GetCachedPropertyValue(number) for number in press),
                enabled and value and not secret and not (browser and name == desktop_browser.ADDRESS_BAR) and kind in ("text box", "document", "combo box")
                and not element.GetCachedPropertyValue(names.UIA_ValueIsReadOnlyPropertyId),
                window.pid, element))
            if len(controls) == MAX_CONTROLS:
                return controls
    return controls


def operate(control: Control, text: str | None) -> bool:
    """
    Press the control, or replace what stands in it with `text`. Raises Gone when it is not the same control any more.
    False when the program did not answer in time: it may have done it, for example when it opened a question.
    """
    return _in_thread(_operate, control, text)


def _operate(control: Control, text: str | None) -> bool:
    import comtypes

    _, names = _client()
    element = control.element
    try:
        name = (element.CurrentName or "")[:MAX_NAME]
        # What would be replaced, or where a link leads, must still be what the user saw.
        matters = text is not None or control.kind == "link"
        now = str(element.GetCurrentPropertyValue(names.UIA_ValueValuePropertyId) or "")[:MAX_TEXT] if matters else ""
        same = ((not matters or now == control.text or not control.text and now == name) and element.CurrentProcessId == control.pid and name == control.name
                and KINDS.get(element.CurrentControlType) == control.kind and element.CurrentIsEnabled
                and not (text is not None and element.CurrentIsPassword))
    except comtypes.COMError:
        same = False
    if not same:
        raise Gone

    def pattern(number: int, interface):
        found = element.GetCurrentPattern(number)
        return found.QueryInterface(interface) if found else None

    try:
        if text is not None:
            pattern(names.UIA_ValuePatternId, names.IUIAutomationValuePattern).SetValue(text)
        elif found := pattern(names.UIA_InvokePatternId, names.IUIAutomationInvokePattern):
            found.Invoke()
        elif found := pattern(names.UIA_TogglePatternId, names.IUIAutomationTogglePattern):
            found.Toggle()
        elif found := pattern(names.UIA_SelectionItemPatternId, names.IUIAutomationSelectionItemPattern):
            found.Select()
        elif found := pattern(names.UIA_ExpandCollapsePatternId, names.IUIAutomationExpandCollapsePattern):
            found.Collapse() if found.CurrentExpandCollapseState else found.Expand()
        else:
            raise Gone
    except comtypes.COMError:
        return False
    return True

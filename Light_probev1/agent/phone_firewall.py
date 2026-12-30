"""The Windows firewall for the phone page: is it open, and open it in one click.

Reading the rules needs no rights. Adding one does: Windows itself asks "Yes / No" (UAC), and no program can answer for the user.
The rule is as narrow as it can be: this program only, the ports of phone_server.py only, and only devices of the local
network or of Tailscale (100.64.0.0/10). It counts on every kind of network, because Windows calls most home Wi-Fi "public".
"""
from __future__ import annotations

import ctypes
import os
import sys
from ctypes import wintypes

RULE = "LightAI-Phone"
PORTS = (8790, 8799)
TAILSCALE = "100.64.0.0"
RULES_KEY = r"SYSTEM\CurrentControlSet\Services\SharedAccess\Parameters\FirewallPolicy\FirewallRules"
WAIT_MS = 120_000
CANCELLED = 1223                      # Windows: the user answered No


def program() -> str:
    """The program Windows sees listening (in a venv, sys.executable is only a launcher of it)."""
    buf = ctypes.create_unicode_buffer(32768)
    ctypes.windll.kernel32.GetModuleFileNameW(None, buf, len(buf))
    return buf.value or sys.executable


def read_rules() -> list[str]:
    import winreg
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, RULES_KEY) as key:
        return [str(winreg.EnumValue(key, i)[1]) for i in range(winreg.QueryInfoKey(key)[1])]


def _same(a: str, b: str) -> bool:
    return os.path.normcase(os.path.expandvars(a)) == os.path.normcase(b)


def _covers(ports: list[str], port: int) -> bool:
    for p in ports:
        lo, _, hi = p.partition("-")
        if lo.isdigit() and int(lo) <= port <= int(hi if hi.isdigit() else lo):
            return True
    return not ports


def state(rules: list[str], exe: str, port: int) -> str:
    """"open", "closed" (no rule yet) or "blocked" (a rule forbids it: "Cancel" in the question Windows asks by itself)."""
    allowed = False
    for rule in rules:
        f: dict[str, list[str]] = {}
        for part in rule.split("|"):
            k, eq, v = part.partition("=")
            if eq:
                f.setdefault("LPort" if k.startswith("LPort") else k, []).append(v)
        one = {k: v[0] for k, v in f.items()}
        if one.get("Active") != "TRUE" or one.get("Dir") != "In" or one.get("Protocol", "6") != "6" or not _covers(f.get("LPort", []), port):
            continue
        app = one.get("App")
        if app is not None and not _same(app, exe):
            continue
        if one.get("Action") == "Block" and app is not None:
            return "blocked"
        if one.get("Action") != "Allow" or not {"Private", "Public"} <= set(f.get("Profile", ["Private", "Public"])):
            continue
        limits = {k for k in f if k not in ("Action", "Active", "Dir", "Protocol", "Profile", "App", "LPort", "Name", "Desc",
                                            "EmbedCtxt", "Edge", "Defer", "RA4", "RA6")}
        far = f.get("RA4", []) + f.get("RA6", [])
        if not limits and (not far or ("LocalSubnet" in far and any(r.startswith(TAILSCALE) for r in far))):
            allowed = True
    return "open" if allowed else "closed"


def now(port: int) -> str:
    try:
        return state(read_rules(), program(), port)
    except OSError:
        return ""                     # not readable here: say nothing


def script(exe: str) -> str:
    """What runs with the user's Yes: switch off the rules that forbid this program, then (re)create ours."""
    exe = "'" + exe.replace("'", "''") + "'"
    return ("$ErrorActionPreference='Stop'; try { "
            f"Get-NetFirewallApplicationFilter -Program {exe} -ErrorAction SilentlyContinue | Get-NetFirewallRule | "
            "Where-Object { $_.Direction -eq 'Inbound' -and $_.Action -eq 'Block' -and $_.Enabled -eq 'True' } | Disable-NetFirewallRule; "
            f"Get-NetFirewallRule -Name '{RULE}' -ErrorAction SilentlyContinue | Remove-NetFirewallRule; "
            f"New-NetFirewallRule -Name '{RULE}' -DisplayName 'Light AI (phone)' -Direction Inbound -Action Allow -Protocol TCP "
            f"-LocalPort {PORTS[0]}-{PORTS[1]} -Program {exe} -RemoteAddress LocalSubnet,{TAILSCALE}/10 -Profile Any | Out-Null; "
            "exit 0 } catch { exit 1 }")


class _Info(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("fMask", wintypes.ULONG), ("hwnd", wintypes.HWND), ("lpVerb", wintypes.LPCWSTR),
                ("lpFile", wintypes.LPCWSTR), ("lpParameters", wintypes.LPCWSTR), ("lpDirectory", wintypes.LPCWSTR),
                ("nShow", ctypes.c_int), ("hInstApp", wintypes.HINSTANCE), ("lpIDList", ctypes.c_void_p),
                ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY), ("dwHotKey", wintypes.DWORD),
                ("hIcon", wintypes.HANDLE), ("hProcess", wintypes.HANDLE)]


def run_as_admin(command: str, verb: str = "runas") -> str:
    """Windows asks the user; "" when it ran well, else "cancelled", "slow" or "failed"."""
    system = ctypes.create_unicode_buffer(260)
    ctypes.windll.kernel32.GetSystemDirectoryW(system, 260)      # never a powershell.exe found somewhere else
    info = _Info(fMask=0x40 | 0x400, hwnd=ctypes.windll.user32.GetForegroundWindow(), lpVerb=verb,
                 lpFile=system.value + r"\WindowsPowerShell\v1.0\powershell.exe",
                 lpParameters=f'-NoProfile -NonInteractive -WindowStyle Hidden -Command "{command}"', lpDirectory=system.value, nShow=0)
    info.cbSize = ctypes.sizeof(info)
    shell = ctypes.WinDLL("shell32", use_last_error=True)
    if not shell.ShellExecuteExW(ctypes.byref(info)):
        return "cancelled" if ctypes.get_last_error() == CANCELLED else "failed"
    k = ctypes.WinDLL("kernel32")
    k.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    try:
        if k.WaitForSingleObject(info.hProcess, WAIT_MS) != 0:
            return "slow"
        code = wintypes.DWORD(1)
        k.GetExitCodeProcess(info.hProcess, ctypes.byref(code))
        return "" if code.value == 0 else "failed"
    finally:
        k.CloseHandle(info.hProcess)


def open_it(port: int, run=run_as_admin, check=now) -> dict:
    why = run(script(program()))
    after = check(port)
    if not why and after in ("closed", "blocked"):
        why = "failed"                # said done, but the rule is not there (a company's policy, another antivirus)
    return {"ok": not why, "why": why, "firewall": after}

"""The Windows firewall for the phone page: is it open, and open it in one click.

Reading the rules needs no rights. Adding one does: Windows itself asks "Yes / No" (UAC), and no program can answer for the user.
The rule is as narrow as it can be: this program only, the ports of phone_server.py only, and only Tailscale (100.64.0.0/10),
plus the devices of the local network when the player allows the home Wi-Fi. It counts on every kind of network, because
Windows calls most home Wi-Fi "public". Windows' own question ("Allow access") makes much wider rules, every port and every
address: they are found ("wide") and switched off by the same click.
"""
from __future__ import annotations

import ctypes
import os
import re
import sys

WINDOWS = sys.platform == "win32"     # this file is imported everywhere, and only works here
if WINDOWS:
    from ctypes import wintypes

RULE = "LightAI-Phone"
PORTS = (8790, 8799)
TAILSCALE = "100.64.0.0"
POLICY_KEY = r"SYSTEM\CurrentControlSet\Services\SharedAccess\Parameters\FirewallPolicy"
RULES_KEY = POLICY_KEY + r"\FirewallRules"
GROUP_RULES_KEY = r"SOFTWARE\Policies\Microsoft\WindowsFirewall\FirewallRules"      # rules set by a company
HOME_PROFILES = ("StandardProfile", "PublicProfile")       # Windows' names for "private" and "public" networks
WAIT_MS = 120_000
CANCELLED = 1223                      # Windows: the user answered No


def program() -> str:
    """The program Windows sees listening (in a venv, sys.executable is only a launcher of it)."""
    if not WINDOWS:
        return sys.executable
    buf = ctypes.create_unicode_buffer(32768)
    ctypes.windll.kernel32.GetModuleFileNameW(None, buf, len(buf))
    return buf.value or sys.executable


def read_rules() -> list[str]:
    import winreg
    rules = []
    for path in (RULES_KEY, GROUP_RULES_KEY):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as key:
                rules += [str(winreg.EnumValue(key, i)[1]) for i in range(winreg.QueryInfoKey(key)[1])]
        except FileNotFoundError:
            if path == RULES_KEY:
                raise
    return rules


def read_switches() -> dict[str, tuple[int, int]]:
    """For each kind of network: (the firewall is on, "block all incoming connections" is ticked)."""
    import winreg
    out = {}
    for name in HOME_PROFILES:
        on, strict = 1, 0
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, POLICY_KEY + "\\" + name) as key:
                for value in ("EnableFirewall", "DoNotAllowExceptions"):
                    try:
                        got = int(winreg.QueryValueEx(key, value)[0])
                    except (OSError, TypeError, ValueError):
                        continue
                    on, strict = (got, strict) if value == "EnableFirewall" else (on, got)
        except OSError:
            pass
        out[name] = (on, strict)
    return out


def _same(a: str, b: str) -> bool:
    return os.path.normcase(os.path.expandvars(a)) == os.path.normcase(b)


def _covers(ports: list[str], port: int) -> bool:
    for p in ports:
        lo, _, hi = p.partition("-")
        if lo.isdigit() and int(lo) <= port <= int(hi if hi.isdigit() else lo):
            return True
    return not ports


def only_light(exe: str) -> bool:
    """The rules of this program are about Light AI alone. From the source code the program is Python itself, whose rules
    may serve something else on this PC: they are left as they are."""
    return re.split(r"[\\/]", exe)[-1].lower() == "lightai.exe"


def state(rules: list[str], exe: str, port: int, switches: dict | None = None, wifi: bool = False) -> str:
    """"open", "closed" (no rule yet), "blocked" (a rule forbids it: "Cancel" in the question Windows asks by itself) or
    "wide" (a rule lets in more devices than the player chose: "Allow access" in that same question)."""
    switches = switches or {}
    if switches and not any(on for on, _strict in switches.values()):
        return "open"                 # the firewall is switched off for home and public networks
    if switches and all(strict for on, strict in switches.values() if on):
        return "blocked"              # "block all incoming connections" on every kind of network: no rule can open it
    needed = ["LocalSubnet", TAILSCALE] if wifi else [TAILSCALE]
    allowed = wide = False
    for rule in rules:
        f: dict[str, list[str]] = {}
        for part in rule.split("|"):
            k, eq, v = part.partition("=")
            if eq:
                f.setdefault("LPort" if k.startswith("LPort") else k, []).append(v)
        one = {k: v[0] for k, v in f.items()}
        if (one.get("Active"), one.get("Dir"), one.get("Action")) == ("TRUE", "In", "Allow") and _same(one.get("App", ""), exe):
            far = f.get("RA4", []) + f.get("RA6", [])
            wide = wide or not far or ("LocalSubnet" in far and not wifi)
        if one.get("Active") != "TRUE" or one.get("Dir") != "In" or one.get("Protocol", "6") != "6" or not _covers(f.get("LPort", []), port):
            continue
        app = one.get("App")
        if app is not None and not _same(app, exe):
            continue
        limits = {k for k in f if k not in ("Action", "Active", "Dir", "Protocol", "Profile", "App", "LPort", "Name", "Desc",
                                            "EmbedCtxt", "Edge", "Defer", "RA4", "RA6")}
        if one.get("Action") == "Block":
            # ours by name, or one for every program with nothing else narrowing it. Not one for company networks only.
            far = f.get("RA4", []) + f.get("RA6", [])
            if app is None and far and not any(r.startswith(n) for r in far for n in needed):
                continue              # it only bans some other addresses: the phone is not among them
            if (app is not None or not limits) and set(f.get("Profile", ["Private"])) != {"Domain"}:
                return "blocked"
            continue
        if one.get("Action") != "Allow" or not {"Private", "Public"} <= set(f.get("Profile", ["Private", "Public"])):
            continue
        far = f.get("RA4", []) + f.get("RA6", [])
        if not limits and (not far or all(any(r.startswith(n) for r in far) for n in needed)):
            allowed = True
    return "wide" if wide and only_light(exe) else "open" if allowed else "closed"


def now(port: int, wifi: bool = False) -> str:
    if not WINDOWS:
        return ""                     # macOS asks by itself the first time, and has no rule to read
    try:
        return state(read_rules(), program(), port, read_switches(), wifi)
    except OSError:
        return ""                     # not readable here: say nothing


def script(exe: str, wifi: bool = False) -> str:
    """What runs with the user's Yes: (re)create our rule, then switch off the TCP rules that forbid this program and the ones
    that let in more than was chosen (Windows makes them when "Cancel" or "Allow access" is answered to its own question).
    In that order: if the rule cannot be made, nothing else changes."""
    far = "LocalSubnet," if wifi else ""
    too_wide = "$_.RemoteAddress -contains 'Any'" + ("" if wifi else " -or $_.RemoteAddress -contains 'LocalSubnet'")
    tighten = "" if not only_light(exe) else (
        f"Get-NetFirewallApplicationFilter -Program {{exe}} -ErrorAction SilentlyContinue | Get-NetFirewallRule | "
        f"Where-Object {{{{ $_.Name -ne '{RULE}' -and $_.Direction -eq 'Inbound' -and $_.Action -eq 'Allow' -and $_.Enabled -eq 'True' -and "
        f"($_ | Get-NetFirewallAddressFilter | Where-Object {{{{ {too_wide} }}}}) }}}} | Disable-NetFirewallRule; ")
    # PowerShell also ends a text at the curly apostrophes: all of them are doubled
    exe = "'" + re.sub("(['\u2018\u2019\u201a\u201b])", r"\1\1", exe) + "'"
    return ("$ErrorActionPreference='Stop'; try { "
            f"Get-NetFirewallRule -Name '{RULE}' -ErrorAction SilentlyContinue | Remove-NetFirewallRule; "
            f"New-NetFirewallRule -Name '{RULE}' -DisplayName 'Light AI (phone)' -Direction Inbound -Action Allow -Protocol TCP "
            f"-LocalPort {PORTS[0]}-{PORTS[1]} -Program {exe} -RemoteAddress {far}{TAILSCALE}/10 -Profile Any | Out-Null; "
            f"Get-NetFirewallApplicationFilter -Program {exe} -ErrorAction SilentlyContinue | Get-NetFirewallRule | "
            "Where-Object { $_.Direction -eq 'Inbound' -and $_.Action -eq 'Block' -and $_.Enabled -eq 'True' -and "
            "($_ | Get-NetFirewallPortFilter).Protocol -in 'TCP','Any' } | Disable-NetFirewallRule; "
            + tighten.format(exe=exe) + "exit 0 } catch { exit 1 }")


if WINDOWS:
    class _Info(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("fMask", wintypes.ULONG), ("hwnd", wintypes.HWND), ("lpVerb", wintypes.LPCWSTR),
                    ("lpFile", wintypes.LPCWSTR), ("lpParameters", wintypes.LPCWSTR), ("lpDirectory", wintypes.LPCWSTR),
                    ("nShow", ctypes.c_int), ("hInstApp", wintypes.HINSTANCE), ("lpIDList", ctypes.c_void_p),
                    ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY), ("dwHotKey", wintypes.DWORD),
                    ("hIcon", wintypes.HANDLE), ("hProcess", wintypes.HANDLE)]


def run_as_admin(command: str, verb: str = "runas") -> str:
    """Windows asks the user; "" when it ran well, else "cancelled", "slow" or "failed"."""
    if not WINDOWS:
        return "failed"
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


def open_it(port: int, wifi: bool = False, run=run_as_admin, check=now) -> dict:
    why = run(script(program(), wifi))
    after = check(port, wifi)
    if not why and after in ("closed", "blocked"):
        why = "failed"                # said done, but the rule is not there (a company's policy, another antivirus)
    return {"ok": not why, "why": why, "firewall": after}

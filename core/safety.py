"""Infinity 3-Tier Safety Gate & Global Esc Kill-Switch.

Tiers:
  * ``TIER_ALLOW``   (Tier 1) — Read-only or safe reversible actions: auto-run.
  * ``TIER_APPROVE`` (Tier 2) — Mutating/destructive shell, Git, process, or file ops:
                                renders an inline Approve / Deny preview card in chat.
  * ``TIER_BLOCK``   (Tier 3) — Sensitive Windows system paths, critical OS processes,
                                disk wipes, credential dumps, or obfuscated RCE:
                                hard-blocked unconditionally.
"""
from __future__ import annotations

import ctypes
from dataclasses import dataclass
import os
import re
import sys
import threading
import time
from typing import Any, Optional

# Make coordinates match real screen pixels on 125% / 150% scaled displays
if sys.platform == "win32":
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass

KILL = threading.Event()


def _watch_esc() -> None:
    """Background thread: any press of Esc raises the kill flag."""
    if sys.platform != "win32":
        return
    try:
        user32 = ctypes.windll.user32
    except Exception:
        return
    while True:
        try:
            if user32.GetAsyncKeyState(0x1B) & 0x8000:
                KILL.set()
        except Exception:
            pass
        time.sleep(0.02)


if sys.platform == "win32":
    threading.Thread(target=_watch_esc, name="infinity-esc-watch", daemon=True).start()


def killed() -> bool:
    return KILL.is_set()


def clear_kill() -> None:
    KILL.clear()


# ----------------------------------------------------------------- 3-Tier Policy
TIER_ALLOW = "allow"
TIER_APPROVE = "approve"
TIER_BLOCK = "block"


@dataclass
class SafetyDecision:
    tier: str
    title: str
    reason: str
    preview: str = ""
    risk: str = "medium"   # "low" | "medium" | "high" | "blocked"
    details: str = ""

    def to_approval_payload(self) -> dict[str, str]:
        return {
            "title": self.title,
            "reason": self.reason,
            "preview": self.preview,
            "risk": self.risk,
            "details": self.details,
        }


# ----------------------------------------------------------------- Protected Paths
_BLOCKED_PATH_PREFIXES_WIN = (
    "c:\\windows",
    "c:\\program files",
    "c:\\program files (x86)",
    "c:\\programdata\\microsoft",
    "c:\\recovery",
    "c:\\$recycle.bin",
    "c:\\system volume information",
    "c:\\boot",
    "c:\\perflogs",
)

_BLOCKED_PATH_SEGMENTS = (
    "\\windows\\system32",
    "\\windows\\syswow64",
    "\\windows\\winsxs",
    "\\appdata\\local\\microsoft\\credentials",
    "\\appdata\\roaming\\microsoft\\credentials",
    "\\appdata\\roaming\\microsoft\\protect",
    "\\.ssh\\",
    "\\.aws\\",
    "\\.gnupg\\",
)

_DRIVE_ROOT_RE = re.compile(r"^[a-z]:\\?$", re.IGNORECASE)


def _norm_win_path(raw_path: str) -> str:
    s = (raw_path or "").strip().strip('"').strip("'")
    if not s:
        return ""
    s = os.path.expandvars(os.path.expanduser(s))
    s = s.replace("/", "\\")
    # Collapse duplicate slashes (except leading UNC \\)
    if s.startswith("\\\\"):
        body = re.sub(r"\\{2,}", r"\\", s[2:])
        s = "\\\\" + body
    else:
        s = re.sub(r"\\{2,}", r"\\", s)
    return s.rstrip("\\").lower() if len(s) > 3 else s.lower()


def is_blocked_path(raw_path: str) -> tuple[bool, str]:
    """Return ``(True, reason)`` if ``raw_path`` points to a hard-blocked Windows system or credential path."""
    norm = _norm_win_path(raw_path)
    if not norm:
        return False, ""

    if _DRIVE_ROOT_RE.match(norm):
        return True, f"Drive root '{raw_path}' is hard-blocked for destructive/write operations."

    for pref in _BLOCKED_PATH_PREFIXES_WIN:
        if norm == pref or norm.startswith(pref + "\\"):
            return True, f"System path '{raw_path}' is hard-blocked by Infinity's Tier-3 safety policy."

    norm_padded = norm + "\\"
    for seg in _BLOCKED_PATH_SEGMENTS:
        if seg in norm_padded:
            return True, f"Sensitive path '{raw_path}' is hard-blocked by Infinity's Tier-3 safety policy."

    # Protect critical Windows system root files
    base = os.path.basename(norm)
    if norm.startswith("c:\\") and base in ("bootmgr", "pagefile.sys", "hiberfil.sys", "swapfile.sys", "ntldr"):
        return True, f"Critical OS file '{raw_path}' is hard-blocked."

    return False, ""


def check_path_write(raw_path: str, action: str = "modify") -> SafetyDecision:
    """Evaluate a file/folder write, move, rename, or delete against Tier-3 path guards."""
    blocked, why = is_blocked_path(raw_path)
    if blocked:
        return SafetyDecision(
            tier=TIER_BLOCK,
            title=f"Blocked: {action.title()}",
            reason=why,
            preview=str(raw_path),
            risk="blocked",
        )
    return SafetyDecision(
        tier=TIER_ALLOW,
        title=action.title(),
        reason="Path is outside protected system directories.",
        preview=str(raw_path),
        risk="low",
    )


# ----------------------------------------------------------------- Protected Processes
PROTECTED_PROCESSES = {
    "system",
    "idle",
    "system idle process",
    "smss",
    "csrss",
    "wininit",
    "winlogon",
    "services",
    "lsass",
    "lsaiso",
    "svchost",
    "dwm",
    "explorer",
    "ntoskrnl",
    "registry",
    "memory compression",
    "fontdrvhost",
    "sihost",
    "taskhostw",
    "conhost",
    "securityhealthservice",
    "msmpeng",
    "nissrv",
    "sgrmbroker",
    "spoolsv",
    "audiodg",
    "ctfmon",
    "startmenuexperiencehost",
    "shellexperiencehost",
}


def classify_process_kill(
    target: str,
    resolved_names: Optional[list[str]] = None,
    resolved_pids: Optional[list[int]] = None,
    force: bool = False,
) -> SafetyDecision:
    """Classify terminating a process by name or PID (Tier-3 block on OS processes, Tier-2 approve otherwise)."""
    own_pid = os.getpid()
    pids = list(resolved_pids or [])
    names = [n.strip().lower().removesuffix(".exe") for n in (resolved_names or []) if n]
    raw_clean = (target or "").strip().lower().removesuffix(".exe")
    if raw_clean and not raw_clean.isdigit():
        names.append(raw_clean)

    if raw_clean.isdigit() and int(raw_clean) in (0, 4, own_pid):
        return SafetyDecision(
            tier=TIER_BLOCK,
            title="Blocked: Terminate Process",
            reason=f"Cannot terminate protected/self PID {raw_clean}.",
            preview=f"kill_process(target={target!r})",
            risk="blocked",
        )
    if own_pid in pids or 0 in pids or 4 in pids:
        return SafetyDecision(
            tier=TIER_BLOCK,
            title="Blocked: Terminate Process",
            reason="Cannot terminate Windows kernel/idle process or Infinity itself.",
            preview=f"kill_process(target={target!r})",
            risk="blocked",
        )

    for nm in names:
        if nm in PROTECTED_PROCESSES:
            return SafetyDecision(
                tier=TIER_BLOCK,
                title="Blocked: Critical Windows Process",
                reason=f"Process '{nm}' is a protected Windows system process and cannot be terminated.",
                preview=f"kill_process(target={target!r})",
                risk="blocked",
            )

    summary_parts = []
    if resolved_names:
        summary_parts.append("Process: " + ", ".join(sorted(set(resolved_names))))
    if pids:
        summary_parts.append("PID(s): " + ", ".join(str(p) for p in pids[:10]))
    if not summary_parts:
        summary_parts.append(f"Target: {target}")
    cmd_hint = f"taskkill {'/F ' if force else ''}{'/PID ' + target if target.strip().isdigit() else '/IM ' + target}"
    return SafetyDecision(
        tier=TIER_APPROVE,
        title="Terminate Process",
        reason="Stopping a running process can cause unsaved data loss in that app.",
        preview=cmd_hint,
        risk="high" if force else "medium",
        details=" · ".join(summary_parts),
    )


# ----------------------------------------------------------------- PowerShell 3-Tier Classifier
_PS_HARD_BLOCK_PATTERNS: tuple[tuple[re.Pattern, str], ...] = (
    (re.compile(r"\b(?:format-volume|clear-disk|initialize-disk|remove-partition|diskpart|bcdedit|bootrec)\b", re.I),
     "Disk/partition/boot modification commands are hard-blocked."),
    (re.compile(r"\bformat\s+[a-z]:", re.I),
     "Drive formatting commands are hard-blocked."),
    (re.compile(r"\b(?:stop-computer|restart-computer|shutdown(?:\.exe)?)\b", re.I),
     "System shutdown and reboot commands are hard-blocked."),
    (re.compile(r"\b(?:set-mppreference|add-mppreference|remove-mppreference|set-executionpolicy\s+bypass\s+-scope\s+localmachine)\b", re.I),
     "Modifying Windows Defender or machine-wide security policy is hard-blocked."),
    (re.compile(r"\b(?:invoke-expression|iex)\b", re.I),
     "Dynamic code execution (Invoke-Expression / iex) is hard-blocked."),
    (re.compile(r"(?:^|\s)-(?:enc|encodedcommand|ec)\b", re.I),
     "Base64-encoded PowerShell commands are hard-blocked."),
    (re.compile(r"\b(?:downloadstring|downloadfile|frombase64string)\b", re.I),
     "Remote download-and-execute / obfuscated decode patterns are hard-blocked."),
    (re.compile(r"\b(?:mimikatz|sekurlsa|lsass|ntds\.dit)\b|reg(?:\.exe)?\s+save\s+hklm\\(?:sam|system|security)", re.I),
     "Credential/SAM dumping commands are hard-blocked."),
    (re.compile(r"\b(?:reg(?:\.exe)?\s+delete|remove-itemproperty|remove-item)\b.*\b(?:hklm:?|hkey_local_machine:?)\\(?:system|software\\microsoft\\windows|sam|security)", re.I),
     "Deleting HKLM Windows registry keys is hard-blocked."),
    (re.compile(r"\b(?:takeown|icacls|cipher\s+/w|sdelete)\b", re.I),
     "Ownership/ACL tampering and secure-wipe commands are hard-blocked."),
    (re.compile(r"\b(?:remove-item|rm|del|erase|ri|rd|rmdir)\b[^\n;]*?(?:\b[a-z]:\\(?:\*|\s|$|\"|')|c:\\windows|system32|syswow64|program\s+files)", re.I),
     "Deleting drive roots or Windows system directories is hard-blocked."),
)

_PS_PROTECTED_PATH_REF_RE = re.compile(
    r"(?:c:\\windows|c:\\program\s+files|system32|syswow64|c:\\recovery|c:\\\$recycle\.bin|\\\.ssh\\|\\\.aws\\|\\\.gnupg\\)",
    re.I,
)

_PS_READ_ONLY_CMDS = {
    # Navigation & listing
    "get-childitem", "gci", "dir", "ls",
    "get-location", "gl", "pwd",
    "get-item", "gi", "get-itemproperty", "gp", "get-itempropertyvalue", "gpv",
    "test-path", "resolve-path", "rvpa", "split-path", "join-path",
    # Reading & searching
    "get-content", "gc", "cat", "type",
    "select-string", "sls", "findstr",
    # System / hardware / processes / services / network inspection
    "get-process", "gps", "ps", "tasklist",
    "get-service", "gsv",
    "get-date", "get-host", "get-history", "get-command", "gcm", "get-help", "help",
    "get-executionpolicy", "get-culture", "get-timezone", "get-uptime",
    "get-computerinfo", "get-volume", "get-psdrive", "gdr", "get-disk", "get-partition",
    "get-ciminstance", "gcim", "get-wmiobject", "gwmi",
    "get-netipaddress", "get-netipconfiguration", "get-netadapter",
    "get-dnsclientserveraddress", "resolve-dnsname", "test-netconnection", "tnc",
    "test-connection", "ping", "ipconfig", "netstat", "arp", "route", "nslookup",
    "whoami", "hostname", "systeminfo", "ver", "where.exe", "where",
    "get-clipboard", "gcb", "get-variable", "gv", "get-alias", "gal",
    # Pipeline formatting / filtering / conversion (pure transforms)
    "where-object", "?",
    "select-object", "select",
    "sort-object", "sort",
    "group-object", "group",
    "measure-object", "measure",
    "format-table", "ft",
    "format-list", "fl",
    "format-wide", "fw",
    "out-string", "out-null",
    "convertto-json", "convertfrom-json", "convertto-csv", "convertfrom-csv",
    "write-output", "echo", "write-host",
    # Safe version/info utilities
    "nvidia-smi",
}

_PS_WRITE_OPERATORS_RE = re.compile(r"(?:>>|(?<![2-9])>|2>|&>|\*\>|\$\()")


def _split_ps_segments(cmd: str) -> list[str]:
    """Split a PowerShell command into pipeline/statement segments while respecting quotes."""
    segs: list[str] = []
    buf: list[str] = []
    in_sq = False
    in_dq = False
    i = 0
    n = len(cmd)
    while i < n:
        ch = cmd[i]
        if ch == "`" and in_dq and i + 1 < n:
            buf.append(ch)
            buf.append(cmd[i + 1])
            i += 2
            continue
        if ch == "'" and not in_dq:
            in_sq = not in_sq
            buf.append(ch)
        elif ch == '"' and not in_sq:
            in_dq = not in_dq
            buf.append(ch)
        elif not in_sq and not in_dq:
            if ch in ("|", ";", "\n"):
                s = "".join(buf).strip()
                if s:
                    segs.append(s)
                buf = []
                # Skip || or &&
                if i + 1 < n and cmd[i + 1] == ch:
                    i += 1
            elif ch == "&" and i + 1 < n and cmd[i + 1] == "&":
                s = "".join(buf).strip()
                if s:
                    segs.append(s)
                buf = []
                i += 1
            else:
                buf.append(ch)
        else:
            buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        segs.append(tail)
    return segs


def _strip_quoted_strings(cmd: str) -> str:
    """Replace quoted literals with empty quotes so operator regexes don't trip on literal text."""
    out: list[str] = []
    in_sq = False
    in_dq = False
    i = 0
    n = len(cmd)
    while i < n:
        ch = cmd[i]
        if ch == "'" and not in_dq:
            in_sq = not in_sq
            out.append("'")
        elif ch == '"' and not in_sq:
            in_dq = not in_dq
            out.append('"')
        elif not in_sq and not in_dq:
            out.append(ch)
        i += 1
    return "".join(out)


def _is_segment_readonly(seg: str) -> bool:
    """Return True only if a single PowerShell segment is provably read-only."""
    s = seg.strip()
    if not s:
        return True
    # Assignment ($x = ...), call operator (& ...), dot-sourcing (. ...) -> require approval
    if s.startswith(("&", ".", "$")):
        return False

    unquoted = _strip_quoted_strings(s)
    if _PS_WRITE_OPERATORS_RE.search(unquoted):
        return False
    # Backticks outside quotes can obfuscate cmdlet names
    if "`" in unquoted:
        return False

    parts = s.split()
    if not parts:
        return True
    verb = parts[0].strip().lower()

    if verb in _PS_READ_ONLY_CMDS:
        return True

    # Allow read-only git/python/node/pip inspection commands inside PowerShell
    if verb in ("git", "git.exe"):
        gd = classify_git(parts[1:])
        return gd.tier == TIER_ALLOW
    if verb in ("python", "python.exe", "py", "node", "npm", "pip", "ollama"):
        rest = [p.lower() for p in parts[1:]]
        if rest in (["--version"], ["-v"], ["-V"], ["list"], ["ps"], ["--help"]):
            return True
    return False


def classify_powershell(command: str, cwd: str = "") -> SafetyDecision:
    """Classify a PowerShell command into Tier 1 (allow), Tier 2 (approve), or Tier 3 (block)."""
    cmd = (command or "").strip()
    if not cmd:
        return SafetyDecision(
            tier=TIER_BLOCK,
            title="Blocked: Empty Command",
            reason="No PowerShell command was provided.",
            preview="",
            risk="blocked",
        )

    # Check cwd against blocked system paths for any mutating work
    cwd_blocked, cwd_why = is_blocked_path(cwd) if cwd else (False, "")

    # 1. Tier-3 hard-block checks
    for pat, why in _PS_HARD_BLOCK_PATTERNS:
        if pat.search(cmd):
            return SafetyDecision(
                tier=TIER_BLOCK,
                title="Blocked PowerShell Command",
                reason=why,
                preview=cmd,
                risk="blocked",
                details=f"Working dir: {cwd}" if cwd else "",
            )

    # 2. Tier-1 pure read-only check across every pipeline/statement segment
    segments = _split_ps_segments(cmd)
    if segments and all(_is_segment_readonly(seg) for seg in segments):
        return SafetyDecision(
            tier=TIER_ALLOW,
            title="Run PowerShell (Read-Only)",
            reason="All commands in pipeline are read-only.",
            preview=cmd,
            risk="low",
            details=f"Working dir: {cwd}" if cwd else "",
        )

    # 3. Any non-read-only command touching a protected system path or cwd -> Tier-3 hard-block!
    if cwd_blocked:
        return SafetyDecision(
            tier=TIER_BLOCK,
            title="Blocked PowerShell Command",
            reason=f"Cannot run mutating command inside protected path: {cwd_why}",
            preview=cmd,
            risk="blocked",
            details=f"Working dir: {cwd}",
        )
    if _PS_PROTECTED_PATH_REF_RE.search(cmd):
        return SafetyDecision(
            tier=TIER_BLOCK,
            title="Blocked PowerShell Command",
            reason="Mutating PowerShell commands targeting protected Windows or credential directories are hard-blocked.",
            preview=cmd,
            risk="blocked",
            details=f"Working dir: {cwd}" if cwd else "",
        )

    # 4. Tier-2 inline Approve / Deny card
    high_risk = bool(re.search(r"\b(remove-item|rm|del|erase|rd|rmdir|stop-process|kill|taskkill|clear-content|set-content|move-item|rename-item|git\s+(?:push|reset|clean|rebase))\b", cmd, re.I))
    return SafetyDecision(
        tier=TIER_APPROVE,
        title="Run PowerShell Command",
        reason="This command can modify files, settings, or processes. Review before running.",
        preview=cmd,
        risk="high" if high_risk else "medium",
        details=f"Working dir: {cwd}" if cwd else "",
    )


# ----------------------------------------------------------------- Git 3-Tier Classifier
_GIT_READ_ONLY_SUBS = {
    "status", "log", "diff", "show", "rev-parse", "ls-files", "shortlog",
    "blame", "describe", "reflog", "ls-remote", "ls-tree", "cat-file",
    "merge-base", "rev-list", "grep",
}


def classify_git(argv: list[str], repo_path: str = "") -> SafetyDecision:
    """Classify a Git CLI invocation into Tier 1 (allow), Tier 2 (approve), or Tier 3 (block)."""
    args = [str(a) for a in argv if str(a).strip()]
    cmd_str = "git " + " ".join(args)

    if not args:
        return SafetyDecision(
            tier=TIER_BLOCK,
            title="Blocked Git Command",
            reason="Empty git arguments.",
            preview="git",
            risk="blocked",
        )

    if repo_path:
        blocked, why = is_blocked_path(repo_path)
        if blocked:
            return SafetyDecision(
                tier=TIER_BLOCK,
                title="Blocked Git Command",
                reason=f"Protected directory: {why}",
                preview=cmd_str,
                risk="blocked",
                details=f"Repo: {repo_path}",
            )

    # Skip leading global options like -C <dir> or --no-pager to find the actual git subcommand
    sub = ""
    sub_idx = 0
    i = 0
    while i < len(args):
        tok = args[i]
        if tok in ("-C", "-c", "--git-dir", "--work-tree"):
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        sub = tok.lower()
        sub_idx = i
        break

    rest = [a.lower() for a in args[sub_idx + 1:]]

    # Tier-3 hard-blocks
    if sub == "push" and any(f in rest for f in ("-f", "--force", "--force-with-lease")):
        if any(b in rest for b in ("main", "master", "origin/main", "origin/master")):
            return SafetyDecision(
                tier=TIER_BLOCK,
                title="Blocked: Force-Push to Main",
                reason="Force-pushing directly to main/master is hard-blocked to prevent history loss.",
                preview=cmd_str,
                risk="blocked",
                details=f"Repo: {repo_path}" if repo_path else "",
            )
    if sub == "config" and "--global" in rest and any(f in rest for f in ("--unset-all", "--remove-section")):
        return SafetyDecision(
            tier=TIER_BLOCK,
            title="Blocked Git Config Change",
            reason="Removing global Git config sections is hard-blocked.",
            preview=cmd_str,
            risk="blocked",
        )

    # Tier-1 read-only git commands
    if sub in _GIT_READ_ONLY_SUBS:
        return SafetyDecision(
            tier=TIER_ALLOW,
            title=f"Git {sub.title()} (Read-Only)",
            reason="Read-only Git inspection command.",
            preview=cmd_str,
            risk="low",
        )
    if sub == "branch":
        mutating_flags = {"-d", "-D", "-m", "-M", "-c", "-C", "--delete", "--move", "--copy", "-f", "--force"}
        pos_args = [a for a in args[sub_idx + 1:] if not a.startswith("-")]
        if not any(f in mutating_flags for f in args[sub_idx + 1:]) and not pos_args:
            return SafetyDecision(tier=TIER_ALLOW, title="Git Branch (List)", reason="Read-only branch list.", preview=cmd_str, risk="low")
    if sub == "tag":
        pos_args = [a for a in args[sub_idx + 1:] if not a.startswith("-")]
        if not any(f in ("-d", "--delete", "-a", "-s", "-f") for f in rest) and not pos_args:
            return SafetyDecision(tier=TIER_ALLOW, title="Git Tag (List)", reason="Read-only tag list.", preview=cmd_str, risk="low")
    if sub == "remote":
        if not rest or rest in (["-v"], ["--verbose"]):
            return SafetyDecision(tier=TIER_ALLOW, title="Git Remote (List)", reason="Read-only remote list.", preview=cmd_str, risk="low")
    if sub == "stash" and rest[:1] in (["list"], ["show"]):
        return SafetyDecision(tier=TIER_ALLOW, title="Git Stash (Inspect)", reason="Read-only stash inspection.", preview=cmd_str, risk="low")
    if sub == "config" and any(f in rest for f in ("--list", "-l", "--get", "--get-all")):
        return SafetyDecision(tier=TIER_ALLOW, title="Git Config (Read)", reason="Read-only Git config query.", preview=cmd_str, risk="low")

    # Tier-2 mutating git commands -> inline Approve / Deny card
    high_risk_subs = {"push", "reset", "clean", "rebase", "revert", "rm", "filter-branch"}
    return SafetyDecision(
        tier=TIER_APPROVE,
        title=f"Git {sub.title() if sub else 'Command'}",
        reason="This Git command modifies your working tree, repository history, or remote.",
        preview=cmd_str,
        risk="high" if sub in high_risk_subs else "medium",
        details=f"Repo: {repo_path}" if repo_path else "",
    )

"""Zero-dependency Windows Media Detection & Transport Control bridge for Infinity.

Detects what you are watching or listening to (Prime Video, Spotify, YouTube, Netflix,
browsers, VLC, etc.) using Windows' built-in Global System Media Transport Controls (SMTC)
via a single lightweight persistent hidden PowerShell WinRT worker, enriched with Win32
browser/app window titles and hardware media-key fallbacks.

Zero extra pip packages required on Windows 10 / 11.
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import subprocess
import sys
import threading
import time
from typing import Any, Optional

# Win32 virtual key codes for universal media key fallback
_VK_MEDIA_NEXT_TRACK = 0xB0
_VK_MEDIA_PREV_TRACK = 0xB1
_VK_MEDIA_PLAY_PAUSE = 0xB3
_KEYEVENTF_KEYUP = 0x0002

_PS_WORKER_SCRIPT = r"""
$ErrorActionPreference = 'SilentlyContinue'
[Console]::InputEncoding = New-Object System.Text.UTF8Encoding($false)
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)

Add-Type -AssemblyName System.Runtime.WindowsRuntime
[Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager, Windows.Media.Control, ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties, Windows.Media.Control, ContentType=WindowsRuntime] | Out-Null

$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and
    $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
}) | Select-Object -First 1

function Await-WinRt($WinRtTask, $ResultType) {
    if ($null -eq $WinRtTask) { return $null }
    try {
        $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
        $netTask = $asTask.Invoke($null, @($WinRtTask))
        if ($netTask.Wait(2500)) {
            return $netTask.Result
        }
    } catch {}
    return $null
}

$mgr = $null
function Ensure-Manager {
    if ($null -eq $script:mgr) {
        $script:mgr = Await-WinRt ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager]::RequestAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager])
    }
    return $script:mgr
}

function Get-BestSession {
    $m = Ensure-Manager
    if ($null -eq $m) { return $null }
    try {
        $sessions = $m.GetSessions()
        if ($null -ne $sessions -and $sessions.Count -gt 0) {
            foreach ($s in $sessions) {
                try {
                    $pi = $s.GetPlaybackInfo()
                    if ($null -ne $pi -and $pi.PlaybackStatus.ToString() -eq 'Playing') {
                        return $s
                    }
                } catch {}
            }
        }
    } catch {}
    try {
        $cur = $m.GetCurrentSession()
        if ($null -ne $cur) { return $cur }
    } catch {}
    try {
        $sessions = $m.GetSessions()
        if ($null -ne $sessions -and $sessions.Count -gt 0) {
            return $sessions[0]
        }
    } catch {}
    return $null
}

[Console]::Out.WriteLine('{"ready":true}')
[Console]::Out.Flush()

while ($true) {
    $cmd = [Console]::In.ReadLine()
    if ($null -eq $cmd) { break }
    $cmd = $cmd.Trim().ToUpperInvariant()
    if ($cmd -eq 'QUIT') { break }

    if ($cmd -eq 'POLL') {
        $out = @{
            active = $false
            status = 'none'
            title = ''
            artist = ''
            subtitle = ''
            album = ''
            app_id = ''
            can_next = $false
            can_prev = $false
            can_toggle = $false
        }
        $s = Get-BestSession
        if ($null -ne $s) {
            $status = 'stopped'
            $canNext = $false
            $canPrev = $false
            $canToggle = $true
            try {
                $pi = $s.GetPlaybackInfo()
                if ($null -ne $pi) {
                    $status = $pi.PlaybackStatus.ToString().ToLowerInvariant()
                    $ctrl = $pi.Controls
                    if ($null -ne $ctrl) {
                        $canNext = [bool]$ctrl.IsNextEnabled
                        $canPrev = [bool]$ctrl.IsPreviousEnabled
                        $canToggle = [bool]($ctrl.IsPlayPauseToggleEnabled -or $ctrl.IsPlayEnabled -or $ctrl.IsPauseEnabled)
                    }
                }
            } catch {}

            $title = ''
            $artist = ''
            $subtitle = ''
            $album = ''
            try {
                $props = Await-WinRt ($s.TryGetMediaPropertiesAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties])
                if ($null -ne $props) {
                    if ($props.Title) { $title = [string]$props.Title }
                    if ($props.Artist) { $artist = [string]$props.Artist }
                    if ($props.Subtitle) { $subtitle = [string]$props.Subtitle }
                    if ($props.AlbumTitle) { $album = [string]$props.AlbumTitle }
                }
            } catch {}

            $appId = ''
            try { $appId = [string]$s.SourceAppUserModelId } catch {}

            $isActive = ($status -eq 'playing' -or $status -eq 'paused') -and ($title -ne '' -or $artist -ne '' -or $appId -ne '')
            $out = @{
                active = $isActive
                status = $status
                title = $title
                artist = $artist
                subtitle = $subtitle
                album = $album
                app_id = $appId
                can_next = $canNext
                can_prev = $canPrev
                can_toggle = $canToggle
            }
        }
        [Console]::Out.WriteLine(($out | ConvertTo-Json -Compress))
        [Console]::Out.Flush()
    }
    elseif ($cmd -eq 'TOGGLE') {
        $ok = $false
        $s = Get-BestSession
        if ($null -ne $s) {
            try {
                $ok = [bool](Await-WinRt ($s.TryTogglePlayPauseAsync()) ([bool]))
                if (-not $ok) {
                    $pi = $s.GetPlaybackInfo()
                    if ($null -ne $pi -and $pi.PlaybackStatus.ToString() -eq 'Playing') {
                        $ok = [bool](Await-WinRt ($s.TryPauseAsync()) ([bool]))
                    } else {
                        $ok = [bool](Await-WinRt ($s.TryPlayAsync()) ([bool]))
                    }
                }
            } catch {}
        }
        [Console]::Out.WriteLine((@{ ok = $ok } | ConvertTo-Json -Compress))
        [Console]::Out.Flush()
    }
    elseif ($cmd -eq 'NEXT') {
        $ok = $false
        $s = Get-BestSession
        if ($null -ne $s) {
            try { $ok = [bool](Await-WinRt ($s.TrySkipNextAsync()) ([bool])) } catch {}
        }
        [Console]::Out.WriteLine((@{ ok = $ok } | ConvertTo-Json -Compress))
        [Console]::Out.Flush()
    }
    elseif ($cmd -eq 'PREV') {
        $ok = $false
        $s = Get-BestSession
        if ($null -ne $s) {
            try { $ok = [bool](Await-WinRt ($s.TrySkipPreviousAsync()) ([bool])) } catch {}
        }
        [Console]::Out.WriteLine((@{ ok = $ok } | ConvertTo-Json -Compress))
        [Console]::Out.Flush()
    }
}
"""

_BROWSER_SUFFIX_RE = re.compile(
    r"\s*[-–—|]\s*(Google Chrome|Microsoft Edge|Brave|Mozilla Firefox|Opera GX|Opera|Vivaldi|Arc|Chromium).*$",
    re.IGNORECASE,
)
_NOTIF_PREFIX_RE = re.compile(r"^\(\d+\)\s*")

_BROWSER_HINTS = ("chrome", "msedge", "edge", "brave", "firefox", "opera", "vivaldi", "arc", "chromium")

_PLATFORM_PATTERNS: tuple[tuple[str, re.Pattern], ...] = (
    ("Prime Video", re.compile(r"\b(?:amazon\s+)?prime\s*video\b", re.IGNORECASE)),
    ("Netflix", re.compile(r"\bnetflix\b", re.IGNORECASE)),
    ("YouTube Music", re.compile(r"\byoutube\s*music\b", re.IGNORECASE)),
    ("YouTube", re.compile(r"\byoutube\b", re.IGNORECASE)),
    ("Spotify", re.compile(r"\bspotify\b", re.IGNORECASE)),
    ("Hotstar", re.compile(r"\b(?:jio)?hotstar\b|\bdisney\+", re.IGNORECASE)),
    ("Crunchyroll", re.compile(r"\bcrunchyroll\b", re.IGNORECASE)),
    ("Twitch", re.compile(r"\btwitch\b", re.IGNORECASE)),
    ("Apple Music", re.compile(r"\bapple\s*music\b", re.IGNORECASE)),
    ("SoundCloud", re.compile(r"\bsoundcloud\b", re.IGNORECASE)),
    ("JioSaavn", re.compile(r"\bjiosaavn\b", re.IGNORECASE)),
)


def empty_media_state() -> dict[str, Any]:
    return {
        "active": False,
        "playing": False,
        "status": "none",
        "title": "",
        "subtitle": "",
        "source": "",
        "app_id": "",
        "is_spotify": False,
        "can_next": False,
        "can_prev": False,
        "can_toggle": True,
    }


def _send_media_key(vk_code: int) -> bool:
    """Universal Windows hardware media key fallback."""
    if sys.platform != "win32":
        return False
    try:
        user32 = ctypes.windll.user32
        user32.keybd_event(vk_code, 0, 0, 0)
        user32.keybd_event(vk_code, 0, _KEYEVENTF_KEYUP, 0)
        return True
    except Exception:
        return False


def _enum_visible_window_titles() -> list[str]:
    """Return titles of all visible top-level Windows windows (zero dependencies)."""
    if sys.platform != "win32":
        return []
    titles: list[str] = []
    try:
        user32 = ctypes.windll.user32
        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def _cb(hwnd, _lparam):
            try:
                if user32.IsWindowVisible(hwnd):
                    length = user32.GetWindowTextLengthW(hwnd)
                    if 0 < length < 512:
                        buf = ctypes.create_unicode_buffer(length + 1)
                        user32.GetWindowTextW(hwnd, buf, length + 1)
                        t = buf.value.strip()
                        if t:
                            titles.append(t)
            except Exception:
                pass
            return True

        user32.EnumWindows(WNDENUMPROC(_cb), 0)
    except Exception:
        pass
    return titles


def clean_browser_media_title(raw_title: str) -> tuple[str, str]:
    """Extract (clean_title, detected_platform) from a browser window title."""
    s = _BROWSER_SUFFIX_RE.sub("", (raw_title or "").strip()).strip()
    s = _NOTIF_PREFIX_RE.sub("", s).strip()
    platform = ""
    for pname, pat in _PLATFORM_PATTERNS:
        if pat.search(s):
            platform = pname
            break

    if not platform:
        return s, ""

    # Clean common platform prefixes/suffixes (e.g. "Prime Video: The Mentalist - Season 5",
    # "Watch The Mentalist | Prime Video", "Song - YouTube", "Show | Netflix")
    cleaned = s
    if platform == "Prime Video":
        cleaned = re.sub(r"^(?:amazon\s+)?prime\s*video\s*[:|\-–—]\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*[:|\-–—]\s*(?:amazon\s+)?prime\s*video$", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"^watch\s+", "", cleaned, flags=re.IGNORECASE)
    elif platform == "YouTube Music":
        cleaned = re.sub(r"\s*[-–—|]\s*youtube\s*music$", "", cleaned, flags=re.IGNORECASE)
    elif platform == "YouTube":
        cleaned = re.sub(r"\s*[-–—|]\s*youtube$", "", cleaned, flags=re.IGNORECASE)
    elif platform == "Netflix":
        cleaned = re.sub(r"\s*[-–—|]\s*netflix$", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"^watch\s+", "", cleaned, flags=re.IGNORECASE)
    elif platform == "Spotify":
        cleaned = re.sub(r"\s*[-–—|]\s*spotify(?:\s*[-–—]\s*web\s*player.*)?$", "", cleaned, flags=re.IGNORECASE)
    elif platform == "Hotstar":
        cleaned = re.sub(r"\s*[-–—|]\s*(?:jio)?hotstar.*$", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*[-–—|]\s*disney\+.*$", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"^watch\s+", "", cleaned, flags=re.IGNORECASE)
    elif platform == "Crunchyroll":
        cleaned = re.sub(r"\s*[-–—|]\s*crunchyroll.*$", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"^watch\s+", "", cleaned, flags=re.IGNORECASE)
    elif platform == "Twitch":
        cleaned = re.sub(r"\s*[-–—|]\s*twitch$", "", cleaned, flags=re.IGNORECASE)

    cleaned = cleaned.strip(" -–—|:")
    return cleaned or platform, platform


def friendly_source_name(app_id: str, title: str = "", artist: str = "") -> str:
    """Resolve a human-friendly media app/platform badge."""
    aid = (app_id or "").lower()
    combo = f"{title} {artist}"

    if "spotify" in aid:
        return "Spotify"
    if "vlc" in aid:
        return "VLC"
    if "zune" in aid or "mediaplayer" in aid or "wmplayer" in aid:
        return "Media Player"
    if "applemusic" in aid or "itunes" in aid:
        return "Apple Music"
    if "netflix" in aid:
        return "Netflix"
    if "primevideo" in aid or "amazonvideo" in aid:
        return "Prime Video"

    # Check if title/artist already mentions a streaming platform
    for pname, pat in _PLATFORM_PATTERNS:
        if pat.search(combo):
            return pname

    if "chrome" in aid:
        return "Chrome"
    if "msedge" in aid or "edge" in aid:
        return "Edge"
    if "brave" in aid:
        return "Brave"
    if "firefox" in aid:
        return "Firefox"
    if "opera" in aid:
        return "Opera"

    if app_id:
        base = os.path.basename(app_id.split("!")[0])
        base = re.sub(r"\.exe$", "", base, flags=re.IGNORECASE)
        if base and len(base) <= 18:
            return base
    return "Media"


def normalize_media_state(raw: dict[str, Any], window_titles: Optional[list[str]] = None) -> dict[str, Any]:
    """Combine SMTC payload + optional browser window titles into a clean UI state dict."""
    st = empty_media_state()
    if not isinstance(raw, dict):
        return st

    status = str(raw.get("status", "none")).strip().lower()
    app_id = str(raw.get("app_id", "")).strip()
    title = str(raw.get("title", "")).strip()
    artist = str(raw.get("artist", "")).strip()
    subtitle = str(raw.get("subtitle", "")).strip()
    album = str(raw.get("album", "")).strip()
    active = bool(raw.get("active", False))

    aid_low = app_id.lower()
    is_browser = any(b in aid_low for b in _BROWSER_HINTS)

    source = friendly_source_name(app_id, title, artist)

    # Enrich browser sessions (Prime Video / Netflix / YouTube / Hotstar) from visible browser tab title
    if active and is_browser:
        win_list = window_titles if window_titles is not None else _enum_visible_window_titles()
        for wt in win_list:
            if not _BROWSER_SUFFIX_RE.search(wt):
                continue
            cleaned_t, plat = clean_browser_media_title(wt)
            if plat:
                # Prefer browser platform name (e.g. "Prime Video" instead of generic "Chrome")
                if source in ("Chrome", "Edge", "Brave", "Firefox", "Opera", "Media"):
                    source = plat
                # If SMTC title is missing or just the generic site name, use the richer tab title
                if not title or title.lower() in (plat.lower(), "prime video", "amazon prime video", "netflix", "youtube"):
                    if cleaned_t and cleaned_t.lower() != plat.lower():
                        title = cleaned_t
                break

    # Clean redundant platform suffixes out of title if present
    if title:
        cleaned_t, detected_p = clean_browser_media_title(title)
        if detected_p and source in ("Chrome", "Edge", "Brave", "Firefox", "Opera", "Media", ""):
            source = detected_p
        if cleaned_t:
            title = cleaned_t

    is_spotify = (source == "Spotify") or ("spotify" in aid_low)

    # Build clean subtitle (episode/season/artist)
    sub_parts = []
    if subtitle and subtitle.lower() not in title.lower():
        sub_parts.append(subtitle)
    elif artist and artist.lower() not in (title.lower(), source.lower(), "prime video", "amazon prime video"):
        sub_parts.append(artist)
    elif album and album.lower() not in title.lower():
        sub_parts.append(album)

    if source:
        sub_parts.append(source)
    sub_text = " · ".join(p for p in sub_parts if p)

    can_next = bool(raw.get("can_next", False)) or is_spotify
    can_prev = bool(raw.get("can_prev", False)) or is_spotify
    can_toggle = bool(raw.get("can_toggle", True))

    st.update({
        "active": bool(active and (title or artist or source)),
        "playing": status == "playing",
        "status": status,
        "title": title or artist or source,
        "subtitle": sub_text,
        "source": source,
        "app_id": app_id,
        "is_spotify": is_spotify,
        "can_next": can_next,
        "can_prev": can_prev,
        "can_toggle": can_toggle,
    })
    return st


class MediaController:
    """Thread-safe controller wrapping the persistent hidden PowerShell WinRT SMTC bridge."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen] = None
        self._closed = False
        self._failed_until = 0.0

    def _ensure_proc(self) -> Optional[subprocess.Popen]:
        if sys.platform != "win32" or self._closed:
            return None
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        if time.monotonic() < self._failed_until:
            return None

        self._kill_proc()
        try:
            creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            proc = subprocess.Popen(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-NoLogo",
                    "-NonInteractive",
                    "-WindowStyle",
                    "Hidden",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-Command",
                    _PS_WORKER_SCRIPT,
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=creation_flags,
            )
            # Wait for ready handshake line
            ready_line = self._readline_timeout(proc, timeout=5.0)
            if not ready_line or "ready" not in ready_line:
                self._kill_proc(proc)
                self._failed_until = time.monotonic() + 15.0
                return None
            self._proc = proc
            return proc
        except Exception:
            self._failed_until = time.monotonic() + 15.0
            return None

    @staticmethod
    def _readline_timeout(proc: subprocess.Popen, timeout: float = 2.5) -> Optional[str]:
        out: list[Optional[str]] = [None]

        def _read():
            try:
                if proc.stdout is not None:
                    out[0] = proc.stdout.readline()
            except Exception:
                out[0] = None

        t = threading.Thread(target=_read, daemon=True)
        t.start()
        t.join(timeout)
        if t.is_alive():
            return None
        return out[0]

    def _send_cmd(self, cmd: str, timeout: float = 2.5) -> Optional[dict[str, Any]]:
        with self._lock:
            proc = self._ensure_proc()
            if proc is None or proc.stdin is None:
                return None
            try:
                proc.stdin.write(cmd + "\n")
                proc.stdin.flush()
                line = self._readline_timeout(proc, timeout=timeout)
                if not line:
                    self._kill_proc()
                    return None
                data = json.loads(line.strip())
                return data if isinstance(data, dict) else None
            except Exception:
                self._kill_proc()
                return None

    def poll(self) -> dict[str, Any]:
        raw = self._send_cmd("POLL", timeout=2.5)
        if raw is None:
            return empty_media_state()
        return normalize_media_state(raw)

    def toggle_play_pause(self) -> bool:
        res = self._send_cmd("TOGGLE", timeout=2.5)
        if res and res.get("ok"):
            return True
        return _send_media_key(_VK_MEDIA_PLAY_PAUSE)

    def next_track(self) -> bool:
        res = self._send_cmd("NEXT", timeout=2.5)
        if res and res.get("ok"):
            return True
        return _send_media_key(_VK_MEDIA_NEXT_TRACK)

    def prev_track(self) -> bool:
        res = self._send_cmd("PREV", timeout=2.5)
        if res and res.get("ok"):
            return True
        return _send_media_key(_VK_MEDIA_PREV_TRACK)

    def _kill_proc(self, proc: Optional[subprocess.Popen] = None) -> None:
        p = proc or self._proc
        if proc is None:
            self._proc = None
        if p is None:
            return
        try:
            if p.stdin:
                try:
                    p.stdin.write("QUIT\n")
                    p.stdin.flush()
                except Exception:
                    pass
                p.stdin.close()
        except Exception:
            pass
        try:
            if p.poll() is None:
                p.terminate()
                p.wait(timeout=1.0)
        except Exception:
            try:
                p.kill()
            except Exception:
                pass

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._kill_proc()

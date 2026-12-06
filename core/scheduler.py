"""Background Scheduler & Folder Watchers for Infinity.

100% local, zero extra dependencies:
  * Natural-language reminders (one-off and recurring) that pop up on the Dynamic Edge Dock.
  * Scheduled tasks that run Infinity prompts on schedule without interrupting active turns.
  * Safe folder watchers (hard-blocked on Tier-3 system paths) with browser download settle
    detection (.crdownload/.part/.tmp), collision-safe auto-organization, reversible move
    logging, and automatic local Ollama PDF/document summarization.

State is persisted atomically in ``data/automations.json``.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import fnmatch
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import uuid
from typing import Any, Callable, Optional

import config
from core import safety

AUTOMATIONS_FILE = os.path.join(config.DATA_DIR, "automations.json")
WATCHER_MOVES_LOG = os.path.join(config.DATA_DIR, "watcher_moves.log")

# ----------------------------------------------------------------- File Categorization
FILE_CATEGORIES: dict[str, tuple[str, ...]] = {
    "Documents": (
        ".pdf", ".docx", ".doc", ".txt", ".md", ".rtf", ".odt",
        ".xlsx", ".xls", ".csv", ".pptx", ".ppt", ".epub",
    ),
    "Images": (
        ".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".svg",
        ".ico", ".tif", ".tiff", ".heic", ".avif",
    ),
    "Videos": (".mp4", ".mkv", ".avi", ".mov", ".webm", ".wmv", ".flv", ".m4v"),
    "Audio": (".mp3", ".wav", ".flac", ".aac", ".ogg", ".m4a", ".wma", ".opus"),
    "Archives": (".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".iso"),
    "Code": (
        ".py", ".js", ".ts", ".tsx", ".jsx", ".html", ".htm", ".css", ".scss",
        ".json", ".yaml", ".yml", ".toml", ".xml", ".sql", ".c", ".cpp", ".h",
        ".hpp", ".java", ".go", ".rs", ".ipynb", ".sh", ".bat", ".ps1",
    ),
    "Installers": (".exe", ".msi", ".msix", ".apk", ".appx", ".deb", ".dmg"),
}

_EXT_TO_CATEGORY: dict[str, str] = {
    ext: cat for cat, exts in FILE_CATEGORIES.items() for ext in exts
}

_TEMP_SUFFIXES = (
    ".crdownload", ".part", ".tmp", ".download", ".opdownload", ".partial", ".!ut",
)
_IGNORED_FILENAMES = {"desktop.ini", "thumbs.db", ".ds_store"}
_SUMMARIZABLE_EXTS = {".pdf", ".docx", ".txt", ".md", ".csv", ".json"}


def categorize_extension(filename: str) -> str:
    ext = os.path.splitext(filename or "")[1].lower()
    return _EXT_TO_CATEGORY.get(ext, "Other")


def is_ignored_watch_file(filename: str) -> bool:
    """Ignore temp browser downloads, Office lock files, hidden files, and our own summaries."""
    name = (filename or "").strip()
    low = name.lower()
    if not name or name.startswith(".") or name.startswith("~$"):
        return True
    if low in _IGNORED_FILENAMES:
        return True
    if low.endswith(_TEMP_SUFFIXES):
        return True
    if low.endswith(".summary.md"):
        return True
    return False


def resolve_user_folder(raw_folder: str) -> str:
    """Expand shortcuts like 'Downloads', 'Desktop', 'Documents', 'workspace' to real paths."""
    s = (raw_folder or "").strip().strip('"').strip("'")
    low = s.lower()
    home = os.path.expanduser("~")
    aliases = {
        "downloads": os.path.join(home, "Downloads"),
        "download": os.path.join(home, "Downloads"),
        "desktop": os.path.join(home, "Desktop"),
        "documents": os.path.join(home, "Documents"),
        "docs": os.path.join(home, "Documents"),
        "pictures": os.path.join(home, "Pictures"),
        "workspace": config.WORKSPACE_DIR,
    }
    if low in aliases:
        return os.path.abspath(aliases[low])
    expanded = os.path.expandvars(os.path.expanduser(s))
    if not os.path.isabs(expanded):
        # Check relative to project base, workspace/, then home
        cand = os.path.abspath(os.path.join(config.BASE_DIR, expanded))
        if os.path.isdir(cand):
            return cand
        cand_ws = os.path.abspath(os.path.join(config.WORKSPACE_DIR, expanded))
        if os.path.isdir(cand_ws):
            return cand_ws
        cand_home = os.path.abspath(os.path.join(home, expanded))
        if os.path.isdir(cand_home):
            return cand_home
        return cand
    return os.path.abspath(expanded)


def _unique_dest_path(dest_dir: str, filename: str) -> str:
    """Return a collision-safe file path inside ``dest_dir`` (never overwrites existing files)."""
    candidate = os.path.join(dest_dir, filename)
    if not os.path.exists(candidate):
        return candidate
    stem, ext = os.path.splitext(filename)
    n = 2
    while True:
        cand = os.path.join(dest_dir, f"{stem}-{n}{ext}")
        if not os.path.exists(cand):
            return cand
        n += 1


def _log_watcher_move(src: str, dst: str) -> None:
    try:
        os.makedirs(os.path.dirname(WATCHER_MOVES_LOG), exist_ok=True)
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with open(WATCHER_MOVES_LOG, "a", encoding="utf-8") as f:
            f.write(f"{ts}\t{src}\t{dst}\n")
    except Exception:
        pass


def normalize_watcher_action(action: str) -> str:
    """Normalize natural LLM action aliases into canonical watcher actions."""
    raw = (action or "organize").strip().lower().replace("-", "_").replace(" ", "_")
    aliases = {
        "organize": "organize",
        "auto_organize": "organize",
        "autoorganize": "organize",
        "organise": "organize",
        "auto_organise": "organize",
        "sort": "organize",
        "auto_sort": "organize",
        "autosort": "organize",
        "categorize": "organize",
        "categorise": "organize",
        "move": "organize",
        "summarize_pdf": "summarize_pdf",
        "summarize": "summarize_pdf",
        "summarise": "summarize_pdf",
        "auto_summarize": "summarize_pdf",
        "summary": "summarize_pdf",
        "summarize_docs": "summarize_pdf",
        "summarize_document": "summarize_pdf",
        "pdf": "summarize_pdf",
        "notify": "notify",
        "alert": "notify",
        "notification": "notify",
        "run_prompt": "run_prompt",
        "prompt": "run_prompt",
        "custom": "run_prompt",
    }
    if raw in aliases:
        return aliases[raw]
    if "organi" in raw or "sort" in raw:
        return "organize"
    if "summar" in raw:
        return "summarize_pdf"
    if "notif" in raw or "alert" in raw:
        return "notify"
    if "prompt" in raw:
        return "run_prompt"
    raise ValueError("Invalid watcher action. Choose: organize, summarize_pdf, notify, or run_prompt.")


def normalize_watcher_pattern(pattern: str, action: str) -> str:
    """Sanitize LLM-supplied glob patterns so values like 'all' or 'new files' never block matching."""
    raw = (pattern or "").strip()
    low = raw.lower()
    catch_all = {
        "", "*", "*.*", "all", "any", "new", "new files", "all files",
        "incoming", "everything", "none", "null", "default",
    }
    if low in catch_all:
        return "*.pdf" if action == "summarize_pdf" else "*"

    parts = [p.strip() for p in re.split(r"[,;|]+", raw) if p.strip()]
    cleaned: list[str] = []
    for p in parts:
        pl = p.lower()
        if pl in catch_all:
            return "*"
        # Convert bare extensions like ".pdf" or "pdf" into "*.pdf"
        if re.fullmatch(r"\.?[a-z0-9]{1,6}", pl):
            cleaned.append(f"*.{pl.lstrip('.')}")
        elif "*" in p or "?" in p or "." in p:
            cleaned.append(p)
        else:
            # Non-glob English phrase from LLM (e.g. "incoming files") -> match all
            return "*.pdf" if action == "summarize_pdf" else "*"
    return ",".join(cleaned) if cleaned else ("*.pdf" if action == "summarize_pdf" else "*")


def matches_watcher_pattern(filename: str, pattern: str) -> bool:
    """Return True if ``filename`` matches ``pattern`` (supports '*' and comma-separated globs)."""
    pat = (pattern or "*").strip()
    if not pat or pat in ("*", "*.*"):
        return True
    fl = (filename or "").lower()
    for part in pat.split(","):
        p = part.strip().lower()
        if not p or p in ("*", "*.*") or fnmatch.fnmatch(fl, p):
            return True
    return False


def organize_single_file(filepath: str, base_folder: str) -> tuple[bool, str, str]:
    """Move one top-level file into its category subfolder safely. Returns (ok, category, dest_or_err)."""
    if not os.path.isfile(filepath):
        return False, "", "Not a regular file"
    fname = os.path.basename(filepath)
    if is_ignored_watch_file(fname):
        return False, "", "Ignored temporary/system file"

    cat = categorize_extension(fname)
    dest_dir = os.path.join(base_folder, cat)
    os.makedirs(dest_dir, exist_ok=True)
    dest = _unique_dest_path(dest_dir, fname)
    try:
        shutil.move(filepath, dest)
        _log_watcher_move(filepath, dest)
        return True, cat, dest
    except Exception as e:
        return False, cat, str(e)


# ----------------------------------------------------------------- Natural-Language Schedule Parser
_WEEKDAYS = {
    "monday": 0, "mon": 0,
    "tuesday": 1, "tue": 1, "tues": 1,
    "wednesday": 2, "wed": 2,
    "thursday": 3, "thu": 3, "thur": 3, "thurs": 3,
    "friday": 4, "fri": 4,
    "saturday": 5, "sat": 5,
    "sunday": 6, "sun": 6,
}

_WEEKDAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

_TIME_RE = re.compile(
    r"(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?\b",
    re.IGNORECASE,
)

_UNIT_MULT = {
    "s": 1, "sec": 1, "secs": 1, "second": 1, "seconds": 1,
    "m": 60, "min": 60, "mins": 60, "minute": 60, "minutes": 60,
    "h": 3600, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600,
    "d": 86400, "day": 86400, "days": 86400,
}

_DURATION_TOKEN_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(seconds?|secs?|s|minutes?|mins?|m|hours?|hrs?|h|days?|d)\b",
    re.IGNORECASE,
)


@dataclass
class ParsedSchedule:
    next_run_ts: float
    recurrence: Optional[dict[str, Any]]
    label: str

    def formatted_next(self) -> str:
        dt = datetime.fromtimestamp(self.next_run_ts)
        now = datetime.now()
        if dt.date() == now.date():
            return dt.strftime("Today %I:%M %p").replace(" 0", " ")
        if dt.date() == (now + timedelta(days=1)).date():
            return dt.strftime("Tomorrow %I:%M %p").replace(" 0", " ")
        return dt.strftime("%a %b %d, %I:%M %p").replace(" 0", " ")


def _parse_clock_time(text: str) -> Optional[tuple[int, int]]:
    """Extract (hour_24, minute) from a time fragment like '6:30 pm', '18:45', '9am', 'noon', 'midnight'."""
    low = (text or "").strip().lower()
    if "noon" in low:
        return 12, 0
    if "midnight" in low:
        return 0, 0
    m = _TIME_RE.search(low)
    if not m:
        return None
    h = int(m.group(1))
    minute = int(m.group(2) or 0)
    ampm = (m.group(3) or "").replace(".", "").lower()
    if minute > 59:
        return None
    if ampm:
        if h < 1 or h > 12:
            return None
        if ampm == "pm" and h != 12:
            h += 12
        elif ampm == "am" and h == 12:
            h = 0
    else:
        if h > 23:
            return None
    return h, minute


def _parse_duration_seconds(text: str) -> Optional[int]:
    tokens = _DURATION_TOKEN_RE.findall(text or "")
    if not tokens:
        return None
    total = 0.0
    for val, unit in tokens:
        mult = _UNIT_MULT.get(unit.lower())
        if mult is None:
            return None
        total += float(val) * mult
    sec = int(round(total))
    return sec if sec >= 1 else None


def compute_next_occurrence(recurrence: dict[str, Any], after_dt: Optional[datetime] = None) -> float:
    """Compute the next local UNIX timestamp strictly after ``after_dt`` for a recurrence dict."""
    now = after_dt or datetime.now()
    kind = str(recurrence.get("kind", "")).lower()

    if kind == "interval":
        sec = max(5, int(recurrence.get("seconds", 60)))
        return (now + timedelta(seconds=sec)).timestamp()

    hour = int(recurrence.get("hour", 9))
    minute = int(recurrence.get("minute", 0))

    if kind == "daily":
        cand = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if cand <= now:
            cand += timedelta(days=1)
        return cand.timestamp()

    if kind == "weekdays":
        cand = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if cand <= now:
            cand += timedelta(days=1)
        while cand.weekday() >= 5:
            cand += timedelta(days=1)
        return cand.timestamp()

    if kind == "weekly":
        target_wd = int(recurrence.get("weekday", 0)) % 7
        cand = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        days_ahead = (target_wd - cand.weekday()) % 7
        cand += timedelta(days=days_ahead)
        if cand <= now:
            cand += timedelta(days=7)
        return cand.timestamp()

    return (now + timedelta(hours=1)).timestamp()


def parse_schedule_spec(when: str, now: Optional[datetime] = None) -> ParsedSchedule:
    """Parse natural-language schedule/reminder time into a ``ParsedSchedule``.

    Examples:
      * "in 10 minutes", "in 1h 30m", "in 30 seconds"
      * "at 6:30 pm", "at 18:45", "tomorrow at 9am", "2026-12-08 14:30"
      * "every 30 minutes", "every 2 hours"
      * "every day at 9am", "daily at 21:00", "every weekday at 8:30 am"
      * "every monday at 10am", "weekly on sunday at 9am"
    """
    raw = (when or "").strip()
    if not raw:
        raise ValueError("Please specify when (e.g. 'in 10 minutes', 'at 6:30 pm', or 'every day at 9am').")

    ref = now or datetime.now()
    low = re.sub(r"\s+", " ", raw.lower()).strip()

    # 1. Explicit ISO date-time: YYYY-MM-DD HH:MM(:SS)
    m_iso = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})[ T](\d{1,2}):(\d{2})(?::(\d{2}))?", raw)
    if m_iso:
        dt = datetime(
            int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3)),
            int(m_iso.group(4)), int(m_iso.group(5)), int(m_iso.group(6) or 0),
        )
        if dt <= ref:
            raise ValueError(f"The time '{raw}' is in the past.")
        return ParsedSchedule(dt.timestamp(), None, raw)

    # 2. Recurring: "every weekday at ..."
    if re.search(r"\b(?:every\s+weekday|weekdays)\b", low):
        tm = _parse_clock_time(re.sub(r"\b(?:every\s+weekday|weekdays)\b", "", low))
        h, m = tm if tm is not None else (9, 0)
        rec = {"kind": "weekdays", "hour": h, "minute": m}
        ts = compute_next_occurrence(rec, ref)
        return ParsedSchedule(ts, rec, f"Every weekday at {datetime(2000,1,1,h,m).strftime('%I:%M %p').lstrip('0')}")

    # 3. Recurring: "every day / daily / every morning / every night"
    if re.search(r"\b(?:every\s+day|daily|every\s+morning|every\s+evening|every\s+night)\b", low):
        default_hm = (9, 0)
        if "evening" in low:
            default_hm = (18, 0)
        elif "night" in low:
            default_hm = (21, 0)
        elif "morning" in low:
            default_hm = (8, 0)
        cleaned = re.sub(r"\b(?:every\s+day|daily|every\s+morning|every\s+evening|every\s+night)\b", "", low)
        tm = _parse_clock_time(cleaned)
        h, m = tm if tm is not None else default_hm
        rec = {"kind": "daily", "hour": h, "minute": m}
        ts = compute_next_occurrence(rec, ref)
        return ParsedSchedule(ts, rec, f"Daily at {datetime(2000,1,1,h,m).strftime('%I:%M %p').lstrip('0')}")

    # 4. Recurring: "every <weekday> [at ...]" or "weekly on <weekday> ..."
    if low.startswith(("every ", "weekly")):
        for wd_tok, wd_idx in _WEEKDAYS.items():
            if re.search(rf"\b{wd_tok}\b", low):
                cleaned = re.sub(rf"\b(?:every|weekly|on|{wd_tok})\b", "", low)
                tm = _parse_clock_time(cleaned)
                h, m = tm if tm is not None else (9, 0)
                rec = {"kind": "weekly", "weekday": wd_idx, "hour": h, "minute": m}
                ts = compute_next_occurrence(rec, ref)
                t_lbl = datetime(2000, 1, 1, h, m).strftime("%I:%M %p").lstrip("0")
                return ParsedSchedule(ts, rec, f"Every {_WEEKDAY_NAMES[wd_idx]} at {t_lbl}")

        # Recurring interval: "every 30 minutes", "every 2 hours", "every hour", "every minute"
        norm_iv = re.sub(r"\bevery\s+(?:an?\s+)?(hour|minute|min|day)\b", r"every 1 \1", low)
        sec = _parse_duration_seconds(norm_iv)
        if sec is not None:
            sec = max(5, sec)
            rec = {"kind": "interval", "seconds": sec}
            ts = compute_next_occurrence(rec, ref)
            return ParsedSchedule(ts, rec, f"Every {raw[6:].strip()}" if low.startswith("every ") else raw)

    # 5. Relative one-off: "in 10 minutes", "after 2 hours", "in 1h 30m", or bare "15 mins"
    if low.startswith(("in ", "after ")) or _DURATION_TOKEN_RE.search(low) and ":" not in low and not any(x in low for x in ("am", "pm", "tomorrow", "today")):
        norm_rel = re.sub(r"\b(?:in|after)\s+(?:an?|half\s+an)\s+hour\b", lambda m: "in 30 minutes" if "half" in m.group(0) else "in 1 hour", low)
        norm_rel = re.sub(r"\b(?:in|after)\s+a\s+minute\b", "in 1 minute", norm_rel)
        sec = _parse_duration_seconds(norm_rel)
        if sec is not None:
            target = ref + timedelta(seconds=sec)
            return ParsedSchedule(target.timestamp(), None, raw)

    # 6. "tomorrow [at ...]"
    if "tomorrow" in low:
        cleaned = re.sub(r"\btomorrow\b", "", low)
        tm = _parse_clock_time(cleaned)
        h, m = tm if tm is not None else (9, 0)
        target = (ref + timedelta(days=1)).replace(hour=h, minute=m, second=0, microsecond=0)
        return ParsedSchedule(target.timestamp(), None, raw)

    # 7. One-off weekday: "monday at 10am", "next friday 3pm"
    for wd_tok, wd_idx in _WEEKDAYS.items():
        if re.search(rf"\b{wd_tok}\b", low):
            cleaned = re.sub(rf"\b(?:next|on|this|{wd_tok})\b", "", low)
            tm = _parse_clock_time(cleaned)
            h, m = tm if tm is not None else (9, 0)
            cand = ref.replace(hour=h, minute=m, second=0, microsecond=0)
            days_ahead = (wd_idx - cand.weekday()) % 7
            cand += timedelta(days=days_ahead)
            if cand <= ref:
                cand += timedelta(days=7)
            return ParsedSchedule(cand.timestamp(), None, raw)

    # 8. Clock time today/tomorrow: "at 6:30 pm", "18:45", "today at 9pm", "9am"
    cleaned = re.sub(r"\btoday\b", "", low)
    tm = _parse_clock_time(cleaned)
    if tm is not None:
        h, m = tm
        cand = ref.replace(hour=h, minute=m, second=0, microsecond=0)
        if cand <= ref:
            cand += timedelta(days=1)
        return ParsedSchedule(cand.timestamp(), None, raw)

    raise ValueError(
        f"Could not understand schedule time '{raw}'. Try: 'in 10 minutes', 'at 6:30 pm', "
        "'tomorrow at 9am', 'every 30 minutes', or 'every day at 8am'."
    )


# ----------------------------------------------------------------- Background Scheduler
class BackgroundScheduler:
    """Thread-safe daemon scheduler managing reminders, scheduled tasks, and folder watchers."""

    def __init__(self, store_path: str = AUTOMATIONS_FILE) -> None:
        self.store_path = store_path
        self._lock = threading.RLock()
        self._stop_ev = threading.Event()
        self._thread: Optional[threading.Thread] = None

        self._on_notify: Optional[Callable[[dict[str, Any]], None]] = None
        self._on_run_prompt: Optional[Callable[[str, dict[str, Any]], None]] = None

        self._data: dict[str, list[dict[str, Any]]] = {"reminders": [], "tasks": [], "watchers": []}
        # In-memory folder watcher snapshots: watcher_id -> {filename: (size, mtime_ns, stable_ticks, processed)}
        self._watch_state: dict[str, dict[str, tuple[int, int, int, bool]]] = {}
        self._last_watch_poll = 0.0
        self._load()

    def set_callbacks(
        self,
        on_notify: Optional[Callable[[dict[str, Any]], None]] = None,
        on_run_prompt: Optional[Callable[[str, dict[str, Any]], None]] = None,
    ) -> None:
        with self._lock:
            if on_notify is not None:
                self._on_notify = on_notify
            if on_run_prompt is not None:
                self._on_run_prompt = on_run_prompt

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_ev.clear()
            self._seed_watcher_baselines()
            self._thread = threading.Thread(target=self._loop, name="infinity-scheduler", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop_ev.set()
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=1.5)
        self._thread = None

    # ---- Persistence -----------------------------------------------------
    def _load(self) -> None:
        with self._lock:
            self._data = {"reminders": [], "tasks": [], "watchers": []}
            if not os.path.isfile(self.store_path):
                return
            try:
                with open(self.store_path, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                if isinstance(raw, dict):
                    for key in ("reminders", "tasks", "watchers"):
                        val = raw.get(key)
                        if isinstance(val, list):
                            self._data[key] = [x for x in val if isinstance(x, dict)]
            except Exception:
                pass

    def _save(self) -> None:
        with self._lock:
            parent = os.path.dirname(os.path.abspath(self.store_path))
            os.makedirs(parent, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".auto_", suffix=".tmp", dir=parent)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(self._data, f, indent=2, ensure_ascii=False)
                    f.write("\n")
                os.replace(tmp, self.store_path)
            except Exception:
                if os.path.exists(tmp):
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass

    def _new_id(self, prefix: str) -> str:
        return f"{prefix}_{uuid.uuid4().hex[:6]}"

    # ---- CRUD Operations -------------------------------------------------
    def add_reminder(self, message: str, when: str) -> dict[str, Any]:
        parsed = parse_schedule_spec(when)
        item = {
            "id": self._new_id("rem"),
            "type": "reminder",
            "message": message.strip(),
            "when_text": parsed.label,
            "next_run": parsed.next_run_ts,
            "recurrence": parsed.recurrence,
            "enabled": True,
            "created_at": time.time(),
            "last_run": None,
        }
        with self._lock:
            self._data["reminders"].append(item)
            self._save()
        return dict(item)

    def snooze_reminder(self, message: str, minutes: int = 5) -> dict[str, Any]:
        return self.add_reminder(message, f"in {max(1, int(minutes))} minutes")

    def add_task(self, name: str, prompt: str, when: str) -> dict[str, Any]:
        parsed = parse_schedule_spec(when)
        item = {
            "id": self._new_id("tsk"),
            "type": "task",
            "name": name.strip() or prompt.strip()[:36],
            "prompt": prompt.strip(),
            "when_text": parsed.label,
            "next_run": parsed.next_run_ts,
            "recurrence": parsed.recurrence,
            "enabled": True,
            "created_at": time.time(),
            "last_run": None,
        }
        with self._lock:
            self._data["tasks"].append(item)
            self._save()
        return dict(item)

    def add_watcher(
        self,
        folder: str,
        action: str = "organize",
        pattern: str = "*",
        prompt: str = "",
        include_existing: bool = False,
    ) -> dict[str, Any]:
        abs_folder = resolve_user_folder(folder)
        if not os.path.isdir(abs_folder):
            raise ValueError(f"Folder does not exist: {abs_folder}")
        dec = safety.check_path_write(abs_folder, action="watch folder")
        if dec.tier == safety.TIER_BLOCK:
            raise PermissionError(dec.reason)

        act = normalize_watcher_action(action)
        if act == "run_prompt" and not (prompt or "").strip():
            raise ValueError("Watcher action 'run_prompt' requires a prompt (use {file} for the new file path).")

        pat = normalize_watcher_pattern(pattern, act)
        norm_key = os.path.normcase(os.path.normpath(abs_folder))

        with self._lock:
            # Update existing watcher on same folder + action instead of duplicating
            existing_item = None
            for w in self._data["watchers"]:
                if os.path.normcase(os.path.normpath(w.get("folder", ""))) == norm_key and w.get("action") == act:
                    existing_item = w
                    break

            if existing_item is not None:
                existing_item["pattern"] = pat
                existing_item["prompt"] = (prompt or "").strip()
                existing_item["enabled"] = True
                item = existing_item
            else:
                item = {
                    "id": self._new_id("wch"),
                    "type": "watcher",
                    "folder": abs_folder,
                    "action": act,
                    "pattern": pat,
                    "prompt": (prompt or "").strip(),
                    "enabled": True,
                    "created_at": time.time(),
                    "handled_count": 0,
                }
                self._data["watchers"].append(item)
            self._save()
            # Baseline existing files so we only react to newly dropped files unless include_existing=True
            if not include_existing:
                self._watch_state[item["id"]] = self._scan_folder_snapshot(abs_folder, mark_processed=True)
            else:
                self._watch_state[item["id"]] = {}
        return dict(item)

    def list_items(self) -> dict[str, list[dict[str, Any]]]:
        with self._lock:
            return {
                "reminders": [dict(x) for x in self._data["reminders"]],
                "tasks": [dict(x) for x in self._data["tasks"]],
                "watchers": [dict(x) for x in self._data["watchers"]],
            }

    def delete_item(self, query: str) -> Optional[dict[str, Any]]:
        q = (query or "").strip().lower()
        if not q:
            return None
        with self._lock:
            for key in ("reminders", "tasks", "watchers"):
                items = self._data[key]
                for idx, it in enumerate(items):
                    iid = str(it.get("id", "")).lower()
                    label = str(it.get("message") or it.get("name") or it.get("folder") or "").lower()
                    if q == iid or q in label:
                        removed = items.pop(idx)
                        self._watch_state.pop(removed.get("id", ""), None)
                        self._save()
                        return dict(removed)
        return None

    def toggle_item(self, query: str, enabled: bool) -> Optional[dict[str, Any]]:
        q = (query or "").strip().lower()
        if not q:
            return None
        with self._lock:
            for key in ("reminders", "tasks", "watchers"):
                for it in self._data[key]:
                    iid = str(it.get("id", "")).lower()
                    label = str(it.get("message") or it.get("name") or it.get("folder") or "").lower()
                    if q == iid or q in label:
                        it["enabled"] = bool(enabled)
                        if key == "watchers" and enabled:
                            self._watch_state[it["id"]] = self._scan_folder_snapshot(it["folder"], mark_processed=True)
                        self._save()
                        return dict(it)
        return None

    def get_summary_snapshot(self) -> dict[str, Any]:
        """Compact summary for the Mini-HUD AutomationsWidget."""
        with self._lock:
            rems = [r for r in self._data["reminders"] if r.get("enabled", True)]
            tsks = [t for t in self._data["tasks"] if t.get("enabled", True)]
            wchs = [w for w in self._data["watchers"] if w.get("enabled", True)]

        upcoming = sorted(
            [(*[(r.get("next_run") or 0.0)], "reminder", r.get("message", ""), r) for r in rems]
            + [(*[(t.get("next_run") or 0.0)], "task", t.get("name", ""), t) for t in tsks],
            key=lambda x: x[0],
        )
        next_info = None
        if upcoming:
            ts, kind, title, _ = upcoming[0]
            dt = datetime.fromtimestamp(ts)
            now = datetime.now()
            if dt.date() == now.date():
                tstr = dt.strftime("%I:%M %p").lstrip("0")
            else:
                tstr = dt.strftime("%b %d %I:%M %p").replace(" 0", " ")
            next_info = {"kind": kind, "title": title, "time_str": tstr, "ts": ts}

        return {
            "reminder_count": len(rems),
            "task_count": len(tsks),
            "watcher_count": len(wchs),
            "next_item": next_info,
        }

    # ---- Background Loop -------------------------------------------------
    def _loop(self) -> None:
        while not self._stop_ev.is_set():
            try:
                self._tick_schedules()
                now_m = time.monotonic()
                if now_m - self._last_watch_poll >= 1.5:
                    self._last_watch_poll = now_m
                    self._tick_watchers()
            except Exception as err:
                try:
                    from core.logger import log
                    log(f"[scheduler] background tick error: {err}")
                except Exception:
                    pass
            self._stop_ev.wait(1.0)

    def _emit_notify(self, payload: dict[str, Any]) -> None:
        cb = self._on_notify
        if cb is not None:
            try:
                cb(payload)
            except Exception:
                pass

    def _emit_prompt(self, prompt: str, meta: dict[str, Any]) -> None:
        cb = self._on_run_prompt
        if cb is not None:
            try:
                cb(prompt, meta)
            except Exception:
                pass

    def _tick_schedules(self) -> None:
        now_ts = time.time()
        now_dt = datetime.fromtimestamp(now_ts)
        due_reminders: list[dict[str, Any]] = []
        due_tasks: list[dict[str, Any]] = []
        dirty = False

        with self._lock:
            # Reminders
            kept_rems = []
            for r in self._data["reminders"]:
                if not r.get("enabled", True):
                    kept_rems.append(r)
                    continue
                if float(r.get("next_run", 0)) <= now_ts:
                    due_reminders.append(dict(r))
                    r["last_run"] = now_ts
                    dirty = True
                    if r.get("recurrence"):
                        r["next_run"] = compute_next_occurrence(r["recurrence"], now_dt)
                        kept_rems.append(r)
                    # One-off reminder is removed after firing
                else:
                    kept_rems.append(r)
            self._data["reminders"] = kept_rems

            # Scheduled tasks
            kept_tasks = []
            for t in self._data["tasks"]:
                if not t.get("enabled", True):
                    kept_tasks.append(t)
                    continue
                if float(t.get("next_run", 0)) <= now_ts:
                    due_tasks.append(dict(t))
                    t["last_run"] = now_ts
                    dirty = True
                    if t.get("recurrence"):
                        t["next_run"] = compute_next_occurrence(t["recurrence"], now_dt)
                        kept_tasks.append(t)
                else:
                    kept_tasks.append(t)
            self._data["tasks"] = kept_tasks

            if dirty:
                self._save()

        for r in due_reminders:
            self._emit_notify({
                "id": f"alert_{uuid.uuid4().hex[:6]}",
                "kind": "reminder",
                "title": "Reminder",
                "body": r.get("message", "Scheduled reminder"),
                "snooze_allowed": True,
                "source_id": r.get("id", ""),
                "timestamp": now_ts,
            })

        for t in due_tasks:
            self._emit_notify({
                "id": f"alert_{uuid.uuid4().hex[:6]}",
                "kind": "task",
                "title": f"Running Task: {t.get('name', 'Scheduled')}",
                "body": t.get("prompt", ""),
                "snooze_allowed": False,
                "source_id": t.get("id", ""),
                "timestamp": now_ts,
            })
            self._emit_prompt(t.get("prompt", ""), {"source": "scheduled_task", "name": t.get("name", "")})

    # ---- Folder Watcher Engine -------------------------------------------
    @staticmethod
    def _scan_folder_snapshot(folder: str, mark_processed: bool = False) -> dict[str, tuple[int, int, int, bool]]:
        snap: dict[str, tuple[int, int, int, bool]] = {}
        if not os.path.isdir(folder):
            return snap
        try:
            with os.scandir(folder) as it:
                for entry in it:
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    if is_ignored_watch_file(entry.name):
                        continue
                    try:
                        st = entry.stat(follow_symlinks=False)
                        snap[entry.name] = (st.st_size, st.st_mtime_ns, 2 if mark_processed else 0, mark_processed)
                    except OSError:
                        pass
        except OSError:
            pass
        return snap

    def _seed_watcher_baselines(self) -> None:
        with self._lock:
            for w in self._data["watchers"]:
                wid = w.get("id", "")
                if wid and wid not in self._watch_state:
                    self._watch_state[wid] = self._scan_folder_snapshot(w.get("folder", ""), mark_processed=True)

    def _tick_watchers(self) -> None:
        with self._lock:
            watchers = [dict(w) for w in self._data["watchers"] if w.get("enabled", True)]

        for w in watchers:
            wid = w.get("id", "")
            folder = w.get("folder", "")
            pattern = w.get("pattern", "*") or "*"
            action = w.get("action", "organize")
            if not folder or not os.path.isdir(folder):
                continue

            prev = self._watch_state.get(wid)
            if prev is None:
                self._watch_state[wid] = self._scan_folder_snapshot(folder, mark_processed=True)
                continue

            current_names: set[str] = set()
            ready_files: list[str] = []

            try:
                with os.scandir(folder) as it:
                    for entry in it:
                        if not entry.is_file(follow_symlinks=False):
                            continue
                        fname = entry.name
                        if is_ignored_watch_file(fname):
                            continue
                        if not matches_watcher_pattern(fname, pattern):
                            continue
                        current_names.add(fname)
                        try:
                            st = entry.stat(follow_symlinks=False)
                        except OSError:
                            continue

                        old = prev.get(fname)
                        if old is None:
                            # First time seeing this file -> wait for size & mtime to settle
                            prev[fname] = (st.st_size, st.st_mtime_ns, 0, False)
                        else:
                            o_size, o_mtime, stable, processed = old
                            if processed:
                                if st.st_size != o_size or st.st_mtime_ns != o_mtime:
                                    prev[fname] = (st.st_size, st.st_mtime_ns, 0, False)
                                continue
                            if st.st_size == o_size and st.st_mtime_ns == o_mtime:
                                stable += 1
                                if stable >= 1:
                                    # Check file isn't still exclusively locked by browser/app
                                    try:
                                        with open(entry.path, "rb"):
                                            pass
                                        prev[fname] = (st.st_size, st.st_mtime_ns, stable, True)
                                        ready_files.append(entry.path)
                                    except OSError:
                                        prev[fname] = (st.st_size, st.st_mtime_ns, 0, False)
                                else:
                                    prev[fname] = (st.st_size, st.st_mtime_ns, stable, False)
                            else:
                                prev[fname] = (st.st_size, st.st_mtime_ns, 0, False)
            except OSError:
                continue

            # Drop entries that were deleted or moved out
            for gone in list(prev.keys()):
                if gone not in current_names:
                    prev.pop(gone, None)

            for fpath in ready_files:
                self._handle_watched_file(w, fpath)

    def _increment_watcher_count(self, wid: str) -> None:
        with self._lock:
            for item in self._data["watchers"]:
                if item.get("id") == wid:
                    item["handled_count"] = int(item.get("handled_count", 0)) + 1
                    self._save()
                    break

    def _handle_watched_file(self, watcher: dict[str, Any], filepath: str) -> None:
        wid = watcher.get("id", "")
        folder = watcher.get("folder", "")
        action = watcher.get("action", "organize")
        fname = os.path.basename(filepath)

        if action == "organize":
            ok, cat, dest = organize_single_file(filepath, folder)
            if ok:
                with self._lock:
                    st_map = self._watch_state.get(wid)
                    if st_map is not None:
                        st_map.pop(fname, None)
                self._increment_watcher_count(wid)
                self._emit_notify({
                    "id": f"alert_{uuid.uuid4().hex[:6]}",
                    "kind": "watcher",
                    "title": f"Auto-Organized → {cat}/",
                    "body": f"{fname} moved to {cat}/{os.path.basename(dest)}",
                    "snooze_allowed": False,
                    "source_id": wid,
                    "timestamp": time.time(),
                })
        elif action == "notify":
            self._increment_watcher_count(wid)
            self._emit_notify({
                "id": f"alert_{uuid.uuid4().hex[:6]}",
                "kind": "watcher",
                "title": f"New File in {os.path.basename(folder)}",
                "body": fname,
                "snooze_allowed": False,
                "source_id": wid,
                "timestamp": time.time(),
            })
        elif action == "summarize_pdf":
            self._increment_watcher_count(wid)
            threading.Thread(
                target=self._summarize_file_worker,
                args=(wid, filepath),
                name="infinity-watch-summarize",
                daemon=True,
            ).start()
        elif action == "run_prompt":
            self._increment_watcher_count(wid)
            tmpl = watcher.get("prompt") or "Inspect the new file {file}"
            prompt = tmpl.replace("{file}", filepath)
            self._emit_notify({
                "id": f"alert_{uuid.uuid4().hex[:6]}",
                "kind": "watcher",
                "title": f"Watcher Triggered ({fname})",
                "body": prompt[:140],
                "snooze_allowed": False,
                "source_id": wid,
                "timestamp": time.time(),
            })
            self._emit_prompt(prompt, {"source": "folder_watcher", "file": filepath})

    def _summarize_file_worker(self, wid: str, filepath: str) -> None:
        fname = os.path.basename(filepath)
        ext = os.path.splitext(fname)[1].lower()
        if ext not in _SUMMARIZABLE_EXTS:
            return
        try:
            from tools import files as _files
            from core.llm import LLM

            extracted = _files.read_file(filepath)
            if not extracted or extracted.startswith(("Error", "File not found")):
                self._emit_notify({
                    "id": f"alert_{uuid.uuid4().hex[:6]}",
                    "kind": "watcher",
                    "title": f"Could Not Read {fname}",
                    "body": str(extracted)[:140],
                    "snooze_allowed": False,
                    "source_id": wid,
                    "timestamp": time.time(),
                })
                return

            snippet = extracted[:9000]
            llm = LLM()
            resp = llm.chat([
                {
                    "role": "system",
                    "content": "Summarize the provided document concisely in 4-6 crisp bullet points covering key facts, dates, and action items.",
                },
                {
                    "role": "user",
                    "content": f"File: {fname}\n\n{snippet}",
                },
            ])
            summary = re.sub(r"<think>.*?</think>", "", getattr(resp.message, "content", "") or "", flags=re.S).strip()
            if not summary:
                summary = snippet[:300]

            stem = os.path.splitext(filepath)[0]
            out_md = f"{stem}.summary.md"
            with open(out_md, "w", encoding="utf-8") as f:
                f.write(f"# Summary: {fname}\n\n{summary}\n")

            first_lines = " ".join(ln.strip("-•* ") for ln in summary.splitlines() if ln.strip())[:160]
            self._emit_notify({
                "id": f"alert_{uuid.uuid4().hex[:6]}",
                "kind": "watcher",
                "title": f"Summarized: {fname}",
                "body": f"{first_lines}… (saved {os.path.basename(out_md)})",
                "full_body": f"Auto-summary of `{fname}` (saved to `{out_md}`):\n\n{summary}",
                "snooze_allowed": False,
                "source_id": wid,
                "timestamp": time.time(),
            })
        except Exception as e:
            self._emit_notify({
                "id": f"alert_{uuid.uuid4().hex[:6]}",
                "kind": "watcher",
                "title": f"Summary Failed: {fname}",
                "body": str(e)[:140],
                "snooze_allowed": False,
                "source_id": wid,
                "timestamp": time.time(),
            })


_SINGLETON: Optional[BackgroundScheduler] = None
_SINGLETON_LOCK = threading.Lock()


def get_scheduler() -> BackgroundScheduler:
    global _SINGLETON
    with _SINGLETON_LOCK:
        if _SINGLETON is None:
            _SINGLETON = BackgroundScheduler()
        return _SINGLETON

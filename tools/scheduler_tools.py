"""Proactive Background Scheduler & Folder Watcher tools for Infinity."""
from __future__ import annotations

from datetime import datetime
import os

from core import safety
from core import scheduler as _sched
from . import control, tool


def _fmt_ts(ts: float) -> str:
    try:
        dt = datetime.fromtimestamp(float(ts))
        return dt.strftime("%a %b %d, %I:%M %p").replace(" 0", " ")
    except Exception:
        return "unknown"


@tool(
    description=(
        "Set a natural-language reminder that pops up on Infinity's Dynamic Edge Dock with a chime "
        "and Snooze/Dismiss buttons. Examples for 'when': 'in 15 minutes', 'at 6:30 pm', "
        "'tomorrow at 9am', 'every 2 hours', 'every day at 8am', 'every weekday at 8:30 am'."
    ),
    category="automation",
)
def set_reminder(message: str, when: str) -> str:
    msg = (message or "").strip()
    if not msg:
        return "Error: reminder message cannot be empty."
    try:
        sch = _sched.get_scheduler()
        sch.start()
        item = sch.add_reminder(msg, when)
        rec_note = f" (recurring: {item['when_text']})" if item.get("recurrence") else ""
        return (
            f"Reminder set [{item['id']}]: \"{item['message']}\"\n"
            f"Scheduled for: {_fmt_ts(item['next_run'])}{rec_note}"
        )
    except ValueError as e:
        return f"Error: {e}"
    except Exception as e:
        return f"Error creating reminder: {e}"


@tool(
    description=(
        "Schedule a recurring or one-off Infinity prompt/task to run automatically in the background "
        "(e.g. name='Morning Weather', prompt='Check weather in Kolkata', when='every day at 8am')."
    ),
    category="automation",
)
def schedule_task(name: str, prompt: str, when: str) -> str:
    pr = (prompt or "").strip()
    if not pr:
        return "Error: task prompt cannot be empty."
    try:
        sch = _sched.get_scheduler()
        sch.start()
        item = sch.add_task(name or pr[:36], pr, when)
        rec_note = f" (recurring: {item['when_text']})" if item.get("recurrence") else ""
        return (
            f"Scheduled task [{item['id']}]: \"{item['name']}\"\n"
            f"Next run: {_fmt_ts(item['next_run'])}{rec_note}\n"
            f"Prompt: {item['prompt']}"
        )
    except ValueError as e:
        return f"Error: {e}"
    except Exception as e:
        return f"Error scheduling task: {e}"


@tool(
    description=(
        "Watch a folder automatically for new files. Supports shortcuts like 'Downloads', 'Desktop', "
        "'Documents', 'workspace', or any full path (protected Windows system folders are hard-blocked). "
        "Actions: 'organize' (auto-sort new files into Documents/Images/Videos/Audio/Archives/Code/Installers), "
        "'summarize_pdf' (auto-summarize new PDFs/docs via local Ollama and save .summary.md), "
        "'notify' (alert on Dock), or 'run_prompt' (run custom prompt using {file})."
    ),
    category="automation",
)
def watch_folder(
    folder: str,
    action: str = "organize",
    pattern: str = "*",
    prompt: str = "",
    include_existing: bool = False,
) -> str:
    """Start watching a folder for newly added files.

    Args:
        folder: Folder path or shortcut (e.g. 'Downloads', 'Desktop', 'workspace/watcher_test').
        action: One of 'organize', 'summarize_pdf', 'notify', or 'run_prompt'. Default is 'organize'.
        pattern: Optional filename glob like '*.pdf' or '*' for all files. Keep '*' for auto-organize.
        prompt: Only needed when action is 'run_prompt' (use {file} for the new file path).
        include_existing: False (default) watches only new files; True also processes existing files.
    """
    abs_folder = _sched.resolve_user_folder(folder)
    dec = safety.check_path_write(abs_folder, action="watch folder")
    if dec.tier == safety.TIER_BLOCK:
        return f"Blocked by safety policy: {dec.reason}"
    if not os.path.isdir(abs_folder):
        return f"Error: folder not found: {abs_folder}"

    try:
        act = _sched.normalize_watcher_action(action)
    except ValueError as e:
        return f"Error: {e}"
    if act == "organize" and include_existing:
        try:
            existing = [
                e.name for e in os.scandir(abs_folder)
                if e.is_file(follow_symlinks=False) and not _sched.is_ignored_watch_file(e.name)
            ]
        except OSError:
            existing = []
        if existing:
            approved = control.confirm_action({
                "title": "Auto-Organize Existing Files",
                "reason": f"Move {len(existing)} existing file(s) into category subfolders (Documents, Images, Archives, etc.). No files will be overwritten.",
                "details": f"Folder: {abs_folder}",
                "preview": ", ".join(existing[:8]) + (f" … (+{len(existing) - 8} more)" if len(existing) > 8 else ""),
                "risk": "medium",
            })
            if not approved:
                include_existing = False

    try:
        sch = _sched.get_scheduler()
        sch.start()
        item = sch.add_watcher(
            folder=abs_folder,
            action=act,
            pattern=pattern,
            prompt=prompt,
            include_existing=include_existing,
        )
        scope = "existing + new files" if include_existing else "new files only"
        return (
            f"Folder watcher active [{item['id']}]:\n"
            f"  Folder : {item['folder']}\n"
            f"  Action : {item['action']} (pattern: {item['pattern']}, scope: {scope})"
        )
    except (ValueError, PermissionError) as e:
        return f"Error: {e}"
    except Exception as e:
        return f"Error creating folder watcher: {e}"


@tool(
    description="List all active and paused reminders, scheduled tasks, and folder watchers with their IDs.",
    category="automation",
)
def list_automations() -> str:
    sch = _sched.get_scheduler()
    data = sch.list_items()
    lines: list[str] = []

    rems = data.get("reminders", [])
    tasks = data.get("tasks", [])
    watchers = data.get("watchers", [])

    if not (rems or tasks or watchers):
        return "No active reminders, scheduled tasks, or folder watchers."

    if rems:
        lines.append("Reminders:")
        for r in rems:
            st = "ON" if r.get("enabled", True) else "PAUSED"
            rec = f" · {r['when_text']}" if r.get("recurrence") else ""
            lines.append(f"  - [{r['id']}] ({st}) \"{r['message']}\" -> {_fmt_ts(r['next_run'])}{rec}")

    if tasks:
        lines.append("Scheduled Tasks:")
        for t in tasks:
            st = "ON" if t.get("enabled", True) else "PAUSED"
            rec = f" · {t['when_text']}" if t.get("recurrence") else ""
            lines.append(f"  - [{t['id']}] ({st}) {t['name']} -> {_fmt_ts(t['next_run'])}{rec}")

    if watchers:
        lines.append("Folder Watchers:")
        for w in watchers:
            st = "ON" if w.get("enabled", True) else "PAUSED"
            cnt = int(w.get("handled_count", 0))
            lines.append(
                f"  - [{w['id']}] ({st}) {w['folder']} -> {w['action']} ({w['pattern']}, handled: {cnt})"
            )

    return "\n".join(lines)


@tool(
    description="Delete a reminder, scheduled task, or folder watcher by its ID (e.g. 'rem_a1b2c3') or matching name/folder.",
    category="automation",
)
def delete_automation(item_id: str) -> str:
    sch = _sched.get_scheduler()
    removed = sch.delete_item(item_id)
    if not removed:
        return f"No automation matched '{item_id}'. Call list_automations() to see active IDs."
    label = removed.get("message") or removed.get("name") or removed.get("folder") or removed.get("id")
    return f"Removed {removed.get('type', 'automation')} [{removed.get('id')}]: {label}"


@tool(
    description="Pause or resume a reminder, scheduled task, or folder watcher by ID or name.",
    category="automation",
)
def toggle_automation(item_id: str, enabled: bool) -> str:
    sch = _sched.get_scheduler()
    updated = sch.toggle_item(item_id, enabled=bool(enabled))
    if not updated:
        return f"No automation matched '{item_id}'. Call list_automations() to see active IDs."
    state = "resumed" if updated.get("enabled") else "paused"
    label = updated.get("message") or updated.get("name") or updated.get("folder") or updated.get("id")
    return f"Automation [{updated.get('id')}] ({label}) is now {state}."

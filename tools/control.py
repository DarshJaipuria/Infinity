import json
from . import tool
from core import memory

try:
    from core import desktop
except Exception:
    desktop = None


def _default_ask(question):
    if desktop:
        desktop.return_to_terminal()
    return input(f"\n? {question}\n   > ").strip()


def _format_cli_confirm(payload) -> str:
    if isinstance(payload, dict):
        title = str(payload.get("title") or "Approval Required")
        risk = str(payload.get("risk") or "medium").upper()
        reason = str(payload.get("reason") or "")
        details = str(payload.get("details") or "")
        preview = str(payload.get("preview") or "")
        lines = [
            "",
            "=" * 60,
            f"!  [{risk}] {title}",
        ]
        if reason:
            lines.append(f"   Reason : {reason}")
        if details:
            lines.append(f"   Details: {details}")
        if preview:
            lines.append("   Preview:")
            for pl in preview.splitlines()[:12]:
                lines.append(f"     {pl}")
        lines.append("=" * 60)
        return "\n".join(lines) + "\n   Approve? [y/N]: "
    return f"\n!  {payload} [y/N]: "


def _default_confirm(message):
    if desktop:
        desktop.return_to_terminal()
    return input(_format_cli_confirm(message)).strip().lower() in ("y", "yes")


_handlers = {"ask": _default_ask, "confirm": _default_confirm}


def set_handlers(ask=None, confirm=None):
    """The GUI calls this to show inline approval cards / dialogs instead of terminal prompts."""
    if ask:
        _handlers["ask"] = ask
    if confirm:
        _handlers["confirm"] = confirm


def confirm_action(message):
    """Request user approval (accepts a plain string OR a structured approval dict).
    Returns True only if the user explicitly clicks Approve / types y.
    """
    handler = _handlers["confirm"]
    if handler is _default_confirm:
        return handler(message)
    if isinstance(message, dict):
        return bool(handler(json.dumps(message, ensure_ascii=False)))
    return bool(handler(str(message)))


@tool(
    "Call this when the task is completely done. Give a one-line summary.",
    parameters={
        "summary": {"type": "string", "description": "One-line summary of what was done"}
    },
    required=["summary"],
)
def finish(summary):
    return summary


@tool(
    "Ask the user a question and wait for their typed answer. Use when the request is "
    "unclear or there are several possible matches.",
    parameters={"question": {"type": "string", "description": "A short, clear question"}},
    required=["question"],
)
def ask_user(question):
    answer = _handlers["ask"](str(question))
    return answer or "(no answer)"


@tool(
    "Update the user identity and long-term memory. Use when the user asks to remember or forget personal facts.",
    parameters={
        "memory": {"type": "string", "description": "Complete markdown text for system memory"}
    },
    required=["memory"],
)
def update_system_memory(memory_text: str):
    try:
        memory.write_memory(memory_text)
        return "Successfully updated system memory."
    except Exception as e:
        return f"Error updating memory: {e}"


@tool(
    "Update your working scratchpad notes, checklist, and intermediate steps.",
    parameters={
        "notes": {"type": "string", "description": "Updated markdown scratchpad notes"}
    },
    required=["notes"],
)
def update_scratchpad(notes: str):
    try:
        memory.write_scratchpad(notes)
        return "Successfully saved scratchpad notes."
    except Exception as e:
        return f"Error saving scratchpad: {e}"

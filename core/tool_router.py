"""Dynamic Tool Pruning & Intent Router for Infinity.

Eliminates sending 45+ JSON tool schemas on every prompt by matching user intent
to compact, targeted tool groups in <1 ms with zero extra LLM calls.

For pure conversational/knowledge prompts (e.g. "explain gravity", "hi"), it sends
0 tool schemas so local 4B models respond dramatically faster with zero spurious
tool hallucinations. Multi-intent prompts (e.g. "weather in Kolkata and read my
PDF in E:\\notes") automatically receive the union of every matched group.
"""
from __future__ import annotations
from difflib import get_close_matches

import re
from typing import Iterable, Optional

TOOL_GROUPS: dict[str, tuple[str, ...]] = {
    "files_read": (
        "file_manager",
        "find_item",
        "list_folder",
        "path_exists",
        "read_file",
        "read_pdf",
        "read_docx",
        "read_image",
        "read_csv",
        "read_json",
    ),
    "files_write": (
        "file_manager",
        "create_file",
        "write_file",
        "patch_file",
        "create_folder",
        "copy_item",
        "move_item",
        "rename_item",
        "delete_item",
        "find_item",
        "list_folder",
        "path_exists",
        "read_file",
    ),
    "uia_desktop": (
        "list_windows",
        "focus_window",
        "get_active_window",
        "inspect_ui",
        "click_ui",
        "type_ui",
        "read_ui_text",
        "search_shortcut",
        "hotkey",
        "press_key",
        "wait",
    ),
    "vision_hands": (
        "take_screenshot",
        "describe_screen",
        "read_screen_text",
        "find_text_on_screen",
        "click_text",
        "verify_screen",
        "get_mouse_position",
        "get_screen_size",
        "get_active_window",
        "mouse_move",
        "click",
        "double_click",
        "right_click",
        "scroll",
        "type_text",
        "press_key",
        "hotkey",
        "wait",
    ),
    "web": (
        "get_weather",
        "web_search",
        "read_webpage",
        "wiki_summary",
        "web_research",
        "get_time",
    ),
    "code": (
        "write_code",
        "read_file",
        "write_file",
        "patch_file",
        "find_item",
        "list_folder",
    ),
    "gmail": (
        "gmail_list_messages",
        "gmail_read_message",
        "gmail_send_email",
        "gmail_open_draft",
        "ask_user",
    ),
    "os_control": (
        "run_powershell",
        "git_command",
        "get_clipboard",
        "set_clipboard",
        "list_processes",
        "kill_process",
        "snap_window",
        "list_windows",
        "focus_window",
    ),
    "automation": (
        "set_reminder",
        "schedule_task",
        "watch_folder",
        "list_automations",
        "delete_automation",
        "toggle_automation",
        "get_time",
    ),
    "memory": (
        "update_system_memory",
        "update_scratchpad",
    ),
}

_PATH_OR_EXT_RE = re.compile(
    r"(?:[a-zA-Z]:[\\/]|\\\\|\b[\w\-]+\.(?:pdf|docx|doc|txt|csv|json|py|md|xlsx|png|jpg|jpeg|webp|ipynb|html|css|js|ts|log|zip)\b)",
    re.IGNORECASE,
)

_FILES_READ_RE = re.compile(
    r"\b(file|files|folder|folders|directory|directories|desktop|downloads|documents|assignment|assignments|"
    r"homework|pdf|docx|word\s+doc|spreadsheet|csv|json|read\s+(?:the|this|my|a)|find\s+(?:the|my|a)|"
    r"search\s+(?:in|my)\s+(?:folder|files|drive|pc|computer)|list\s+(?:the\s+)?(?:files|folder|dir)|"
    r"solve\s+(?:the|my|this)|open\s+(?:the\s+)?(?:file|pdf|doc|folder)|path_exists|find_item|list_folder)\b",
    re.IGNORECASE,
)

_FILES_WRITE_RE = re.compile(
    r"\b(create\s+(?:a\s+)?(?:file|folder|dir|directory)|make\s+(?:a\s+)?(?:folder|directory|file)|"
    r"copy|rename|move|delete|remove|erase|patch|overwrite|save\s+(?:it\s+)?(?:to|as|in)\s+(?:a\s+)?file|"
    r"write\s+(?:to|into)\s+(?:a\s+)?file|edit\s+(?:the\s+)?file|modify\s+(?:the\s+)?file)\b",
    re.IGNORECASE,
)

_UIA_DESKTOP_RE = re.compile(
    r"\b(chrome|browser|edge|brave|firefox|vs\s*code|vscode|spotify|notepad|explorer|file\s+explorer|"
    r"prime\s+video|youtube|netflix|discord|whatsapp|calculator|settings|window|windows|open\s+apps?|"
    r"switch\s+to|focus\s+(?:on\s+)?|bring\s+.+\s+to\s+front|click\s+(?:on\s+)?|press\s+(?:the\s+)?|"
    r"hotkey|shortcut|tab|tabs|button|buttons|menu|toolbar|search\s+bar|address\s+bar|input\s+box|"
    r"type\s+(?:into|in)|ui\s+elements?|controls?|inspect\s+ui|click_ui|type_ui|read_ui|list_windows|"
    r"active\s+window|current\s+window|what(?:'s|\s+is)\s+open|pause|resume|next\s+track|play\s+button)\b",
    re.IGNORECASE,
)

_VISION_HANDS_RE = re.compile(
    r"\b(screenshot|screen\s*shot|capture\s+(?:the\s+)?screen|look\s+at\s+(?:my\s+|the\s+)?screen|"
    r"what(?:'s|\s+is)\s+on\s+(?:my\s+|the\s+)?screen|describe\s+(?:the\s+)?screen|ocr|read\s+screen|"
    r"mouse|cursor|pointer|coordinates?|screen\s+size|resolution|double\s*click|right\s*click|"
    r"drag|scroll\s+(?:up|down)|click_text|find_text_on_screen|verify_screen|take_screenshot|"
    r"get_mouse_position|mouse_move)\b",
    re.IGNORECASE,
)

_WEB_RE = re.compile(
    r"(?:https?://|\b(?:weather|temperature|forecast|rain|wind|humidity|"
    r"search\s+(?:the\s+)?(?:web|online|internet|google|for)|look\s+up|google\s+|"
    r"web_search|web_research|research\s+|wikipedia|wiki|webpage|website|url|"
    r"latest\s+news|current\s+news|news\s+about|today(?:'s)?\s+|live\s+|"
    r"price\s+of|stock\s+price|bitcoin|btc|eth|crypto|exchange\s+rate|usd\s+to\s+inr|"
    r"score\s+of|match\s+score|what\s+time\s+is\s+it|current\s+time|time\s+now|date\s+today|"
    r"who\s+is\s+the\s+current|won\s+the\s+latest)\b)",
    re.IGNORECASE,
)

_CODE_RE = re.compile(
    r"\b(write\s+(?:a\s+|me\s+a\s+)?(?:python\s+|gui\s+)?(?:program|script|game|app|application|code|tool|calculator|snake|tic\s*tac\s*toe)|"
    r"build\s+(?:a\s+|me\s+a\s+)?(?:python\s+|gui\s+)?(?:program|script|game|app|application|tool)|"
    r"create\s+(?:a\s+|me\s+a\s+)?(?:python\s+|gui\s+)?(?:program|script|game|app|application)|"
    r"make\s+(?:a\s+|me\s+a\s+)?(?:python\s+|gui\s+)?(?:game|app|script|program)|"
    r"code\s+and\s+run|run\s+(?:a|the)\s+script|write_code)\b",
    re.IGNORECASE,
)

_GMAIL_RE = re.compile(
    r"\b(gmail|e-?mail|compose\s+(?:an?\s+)?(?:mail|email)|draft\s+(?:an?\s+)?(?:mail|email)|"
    r"send\s+(?:an?\s+)?(?:mail|email)\s+to|write\s+(?:an?\s+)?(?:mail|email)\s+to|gmail_compose)\b",
    re.IGNORECASE,
)

_OS_CONTROL_RE = re.compile(
    r"\b(powershell|pwsh|terminal|shell|command\s+line|cmd|run\s+(?:the\s+)?command|execute\s+|"
    r"git|commit|push|pull|git\s+status|git\s+diff|git\s+log|branch|repository|repo|"
    r"clipboard|copied\s+text|copy\s+(?:this|that|it)\s+to\s+clipboard|paste\s+from\s+clipboard|"
    r"process|processes|task\s+manager|running\s+apps|kill\s+|terminate\s+|stop\s+process|end\s+task|pid\b|"
    r"snap\s+|split\s+screen|left\s+half|right\s+half|top\s+left|top\s+right|bottom\s+left|bottom\s+right|"
    r"maximize|minimize|restore\s+window|arrange\s+window|side\s+by\s+side|"
    r"ipconfig|ping|netstat|whoami|hostname|systeminfo|disk\s+space|free\s+space|volume|env\s+var|environment\s+variable|"
    r"pip\s+list|pip\s+install|npm\s+|nvidia-smi)\b",
    re.IGNORECASE,
)

_AUTOMATION_RE = re.compile(
    r"\b(remind(?:er|ers)?|alarm|notify\s+me|alert\s+me|schedule(?:d)?|cron|"
    r"every\s+(?:day|morning|evening|night|weekday|hour|minute|min|monday|tuesday|wednesday|thursday|friday|saturday|sunday|\d+)|"
    r"daily\s+at|weekly\s+on|snooze|"
    r"watch(?:er|ers)?|watch\s+(?:the\s+|my\s+)?(?:folder|downloads|desktop|documents|directory)|"
    r"auto[- ]?organi[sz]e|auto[- ]?sort|auto[- ]?summari[sz]e|"
    r"automations?|list_automations|delete_automation|toggle_automation|set_reminder|schedule_task|watch_folder)\b",
    re.IGNORECASE,
)

_MEMORY_RE = re.compile(
    r"\b(remember\s+(?:that|my|this)|don'?t\s+forget|save\s+(?:to\s+|in\s+)?(?:my\s+)?memory|"
    r"forget\s+(?:that|my|about)|update\s+(?:my\s+|system\s+)?memory|scratchpad|"
    r"note\s+(?:this\s+)?down|keep\s+in\s+mind|my\s+name\s+is)\b",
    re.IGNORECASE,
)

_FOLLOWUP_RE = re.compile(
    r"^(?:yes|yeah|yep|ok|okay|sure|do\s+it|go\s+ahead|proceed|continue|try\s+again|retry|"
    r"click\s+(?:it|that|there)|open\s+(?:it|that)|read\s+(?:it|that)|close\s+(?:it|that)|"
    r"delete\s+(?:it|that)|rename\s+(?:it|that)|now\s+.{1,40}|also\s+.{1,40}|and\s+.{1,40})$",
    re.IGNORECASE,
)


def classify_intent_groups(
    user_text: str,
    prev_groups: Optional[Iterable[str]] = None,
) -> list[str]:
    """Return ordered list of matched tool group names (empty list -> pure chat)."""
    text = (user_text or "").strip()
    if not text:
        return []

    groups: list[str] = []

    def _add(g: str) -> None:
        if g not in groups:
            groups.append(g)

    is_automation = bool(_AUTOMATION_RE.search(text))
    has_path = bool(_PATH_OR_EXT_RE.search(text))

    if is_automation:
        _add("automation")

    # Avoid flooding pure watch_folder / reminder prompts with 10+ file_manager tools
    explicit_file_read = bool(re.search(
        r"\b(read|find|list|solve|open|pdf|docx|csv|json|assignment|homework)\b",
        text,
        re.IGNORECASE,
    ))
    if (has_path or _FILES_READ_RE.search(text)) and (not is_automation or explicit_file_read):
        _add("files_read")
    if _FILES_WRITE_RE.search(text):
        _add("files_write")
        _add("files_read")
    if _UIA_DESKTOP_RE.search(text):
        _add("uia_desktop")
    if _VISION_HANDS_RE.search(text):
        _add("vision_hands")
        _add("uia_desktop")
    if _WEB_RE.search(text):
        _add("web")
    if _CODE_RE.search(text):
        _add("code")
    if _GMAIL_RE.search(text):
        _add("gmail")
    if _OS_CONTROL_RE.search(text):
        _add("os_control")
    if _MEMORY_RE.search(text):
        _add("memory")

    if not groups and prev_groups and len(text) <= 65 and _FOLLOWUP_RE.match(text):
        for g in prev_groups:
            if g in TOOL_GROUPS:
                _add(g)

    return groups


def _match_plugin_schemas(user_text: str, plugin_schemas: list[dict], include_all: bool) -> list[dict]:
    if not plugin_schemas:
        return []
    if include_all:
        return list(plugin_schemas)

    q_tokens = {t for t in re.findall(r"[a-z0-9_]{3,}", (user_text or "").lower())}
    if not q_tokens:
        return []

    matched = []
    for sch in plugin_schemas:
        fn = sch.get("function", {})
        blob = f"{fn.get('name', '')} {fn.get('description', '')}".lower()
        p_tokens = set(re.findall(r"[a-z0-9_]{3,}", blob))
        if (q_tokens & p_tokens) or any(get_close_matches(qt, p_tokens, n=1, cutoff=0.8) for qt in q_tokens):
            matched.append(sch)
    return matched


def select_schemas(
    user_text: str,
    skill_schemas: list[dict],
    tool_schemas: list[dict],
    plugin_schemas: Optional[list[dict]] = None,
    prev_groups: Optional[Iterable[str]] = None,
    force_all: bool = False,
) -> tuple[list[dict], list[str]]:
    """Select only the relevant tool + skill schemas for this prompt.

    Returns ``(selected_schemas, matched_groups)``.
    When ``matched_groups`` is empty and no plugin matched, returns ``([], [])``
    so Ollama runs in pure fast chat mode with zero tool-schema token overhead.
    """
    plugins = list(plugin_schemas or [])

    if force_all:
        combined = list(skill_schemas) + list(tool_schemas) + plugins
        return combined, ["all"]

    groups = classify_intent_groups(user_text, prev_groups=prev_groups)
    if not groups:
        matched_plugins = _match_plugin_schemas(user_text, plugins, include_all=False)
        if matched_plugins:
            return matched_plugins, ["plugins"]
        return [], []

    allowed_names: set[str] = set()
    for g in groups:
        allowed_names.update(TOOL_GROUPS.get(g, ()))
    allowed_names.add("ask_user")

    selected: list[dict] = []
    seen: set[str] = set()

    for sch in skill_schemas:
        name = sch.get("function", {}).get("name", "")
        if name in allowed_names and name not in seen:
            selected.append(sch)
            seen.add(name)

    for sch in tool_schemas:
        name = sch.get("function", {}).get("name", "")
        if name in allowed_names and name not in seen:
            selected.append(sch)
            seen.add(name)

    for sch in _match_plugin_schemas(user_text, plugins, include_all=True):
        name = sch.get("function", {}).get("name", "")
        if name and name not in seen:
            selected.append(sch)
            seen.add(name)

    return selected, groups

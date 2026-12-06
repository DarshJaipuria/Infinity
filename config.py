import json
import os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_JSON_PATH = os.path.join(BASE_DIR, "config.json")

# Runtime JSON configuration defaults (Infinity)
_json_cfg = {}
if os.path.isfile(CONFIG_JSON_PATH):
    try:
        with open(CONFIG_JSON_PATH, "r", encoding="utf-8") as _f:
            _json_cfg = json.load(_f)
    except Exception:
        _json_cfg = {}

# Model and Engine Settings (Ollama Base)
MODEL = _json_cfg.get("model_id", "qwen3.5:4b")
OLLAMA_HOST = _json_cfg.get("ollama_host", os.getenv("OLLAMA_HOST", "http://localhost:11434"))
THINK = False
STREAMING = bool(_json_cfg.get("streaming", True))
TOOL_PRUNING = bool(_json_cfg.get("tool_pruning", True))

# Context and Token Limits
NUM_CTX = int(_json_cfg.get("context_length", 12288))
CTX_TOKEN = NUM_CTX
BUFFER_TOKEN = int(_json_cfg.get("buffer_token", 2048))
N_RETRY = int(_json_cfg.get("n_retry", 3))
MAX_CHARACTERS = int(_json_cfg.get("max_characters", 10000))
KEEP_IMAGES = int(_json_cfg.get("keep_images", 1))

# Screen and Monitor settings
_res = _json_cfg.get("screen_resolution", {"x": 1920, "y": 1080})
RES_X = int(_res.get("x", 1920))
RES_Y = int(_res.get("y", 1080))
PRIMARY_MONITOR = int(_json_cfg.get("primary_monitor", 1))

# Agent Execution Limits
MAX_STEPS = 8            # router: max main-tool calls per request
MAX_SKILL_STEPS = 10     # inside one main tool: max sub-tool calls
RUN_TIMEOUT = 10         # seconds a test run of generated code may take
WORKSPACE_DIR = os.path.join(BASE_DIR, "workspace")

# Typing & Automation Timing
VISIBLE_TYPING = True          # False = save silently without opening Notepad
TYPE_DELAY = 0.03              # seconds per character (higher = slower typing)
SHOW_CODE_IN_TERMINAL = False  # True = also print the full code in the terminal
EDITOR_HOLD = 2.0              # seconds the editor stays open after saving
ACTION_DELAY = 0.4             # pause after every hand action, so you can follow it
MOVE_DURATION = 0.4            # seconds the pointer takes to glide to a spot
DRAG_STEP = 0.15               # seconds per segment while dragging
DRAG_POINT_STEP = 8            # pixels between mouse events while dragging
DRAG_EVENT_DELAY = 0.02        # seconds between those events (higher = slower, smoother)

# Vision and Screen Monitoring
SCREENS_DIR = os.path.join(BASE_DIR, "screens")
KEEP_SCREENSHOTS = 15          # older screenshots are deleted automatically
MASK_TERMINAL = True           # black out the Infinity terminal in screenshots
VISION_MAX_WIDTH = 1280        # screenshots are shrunk to this width for the vision model
OCR_MIN_CONFIDENCE = 0.5       # ignore text the OCR is unsure about

# File Explorer Automation
EXPLORER_NAV_PX = 165
EXPLORER_TOP_PX = 165
FILEOP_TIMEOUT = 120

# Gmail Automation
GMAIL_ACCOUNT_INDEX = 0
GMAIL_TITLE_HINTS = ["gmail", "compose mail"]
GMAIL_TYPE_DELAY = 0.02
GMAIL_RETURN_TO_TERMINAL = True

# Code Lab & Generation
CODE_MODEL = None
CODE_THINK = False
CODE_TEMPERATURE = 0.3
CODE_MAX_TOKENS = 7000
CODE_MAX_REPAIRS = 3
SMOKE_SECONDS = 7
CODE_IDLE_TIMEOUT = 240

# Web Research & Scraping
RESEARCH_DIR = os.path.join(os.path.expanduser("~"), "Documents", "Infinity Research")
RESEARCH_SOURCES = 4
RESEARCH_CHARS_PER_SOURCE = 4000
RESEARCH_WORDS = 600
RESEARCH_MODEL = None
RESEARCH_MINIMIZE_TERMINAL = True
NOTEPAD_TYPE_DELAY = 0.012
NOTEPAD_SETTLE = 2.0
WEB_RETRIES = 2
WEB_TIMEOUT = 20

# History & Storage Paths
DATA_DIR = os.path.join(BASE_DIR, "data")
CHAT_HISTORY_FILE = os.path.join(DATA_DIR, "history.json")
MEMORY_FILE = os.path.join(DATA_DIR, "memory.md")
SCRATCHPAD_FILE = os.path.join(DATA_DIR, "agent_scratchpad.md")
SHORTCUTS_FILE = os.path.join(DATA_DIR, "Shortcuts.md")
WORKFLOWS_DIR = os.path.join(BASE_DIR, "workflows")
LOGS_FILE = os.path.join(DATA_DIR, "logs.log")

# --- Tool registry + MCP (core/tool_registry.py, core/mcp_client.py) ---------
MCP_CONFIG_PATH = os.path.join(BASE_DIR, "mcp_servers.json")   # MCP servers to connect to
PLUGINS_DIR = os.path.join(BASE_DIR, "plugins")                # drop-in tool modules (optional)
# Hide tools from the model: names, globs ("mcp_*") or categories ("coding", "notebook", ...).
# Set them in config.json as "disabled_tools": [...] and "disabled_tool_categories": [...]
DISABLED_TOOLS = list(_json_cfg.get("disabled_tools", []))
DISABLED_TOOL_CATEGORIES = list(_json_cfg.get("disabled_tool_categories", []))
MAX_HISTORY_MESSAGES = 10

# Base System Prompt
SYSTEM_PROMPT = """You are Infinity, a helpful AI agent running locally on the user's computer.

You have access to specialized skills and direct tools:
- File, Document & Assignment Tools:
  - find_item(name, root), list_folder(path), path_exists(path): search for files by name/keywords or list folder contents (e.g. in E:\\assignments).
  - read_file(path), read_pdf(path), read_docx(path), read_image(path), read_csv(path), read_json(path): read text, PDFs (all pages), Word documents, images, CSVs, or JSON files.
  - create_file, write_file, patch_file, create_folder, copy_item, move_item, rename_item, delete_item: create, modify, copy, move, rename, or delete files and folders.
- Windows UI Automation (UIA) — FASTEST & PREFERRED for Apps (Chrome, VS Code, Spotify, File Explorer, Notepad):
  - list_windows(): list all open desktop windows.
  - focus_window(app_name): bring an open window to the front.
  - inspect_ui(app_name, filter_text): read live interactive buttons, tabs, menus, links, and text fields with [#id] refs in milliseconds.
  - click_ui(target, app_name): click any button, tab, menu, or icon-only control by accessibility label or #id (auto-falls back to OCR if needed).
  - type_ui(target, text, app_name, press_enter): focus an input box/search bar by label or #id and type into it.
  - read_ui_text(app_name): read visible text directly from a window's accessibility tree (faster and cleaner than OCR).
  - search_shortcut(query): look up Windows/app keyboard shortcuts.
- Screen, Vision & Mouse/Keyboard Fallback Tools (use for games, images, or custom canvases):
  - get_mouse_position: get the current X and Y coordinates of the user's mouse cursor immediately.
  - get_screen_size, get_active_window: get screen dimensions or active window title.
  - take_screenshot: capture a screenshot of the screen and save it to a file.
  - describe_screen, read_screen_text, find_text_on_screen, click_text, verify_screen: inspect or read what is on the screen.
  - mouse_move, click, double_click, right_click, scroll, type_text, press_key, hotkey, wait: control mouse and keyboard.
- Web & Live Information Tools:
  - get_weather: get current weather for any city.
  - web_search, read_webpage, wiki_summary: search the web, fetch live prices/news/facts, or read Wikipedia.
  - web_research: research a topic in depth or type organized research notes into Notepad.
- Safe PowerShell & Windows OS Control (3-Tier Safety Gate):
  - run_powershell(command, cwd): run PowerShell commands (read-only auto-runs; mutating prompts inline Approve/Deny; critical OS/system paths are hard-blocked).
  - git_command(args, repo_path): run Git commands (status/log/diff/branch auto-run; commit/push/reset/checkout prompt inline Approve/Deny).
  - get_clipboard(), set_clipboard(text): read or write Windows clipboard text.
  - list_processes(filter_name, sort_by, top_n), kill_process(target, force): inspect running processes or terminate a user app (critical OS processes hard-blocked; user apps prompt inline Approve/Deny).
  - snap_window(app_name, position): snap any window cleanly to left, right, top, bottom, top_left, top_right, bottom_left, bottom_right, center, maximize, minimize, or restore.
- Background Scheduler & Folder Watchers (Proactive Automations):
  - set_reminder(message, when): set one-off or recurring natural-language reminders (e.g. 'in 15 minutes', 'at 6:30 pm', 'tomorrow at 9am', 'every day at 8am') that pop up on the Dynamic Edge Dock with chime + Snooze/Dismiss.
  - schedule_task(name, prompt, when): schedule any Infinity prompt to run automatically in the background.
  - watch_folder(folder, action, pattern, prompt, include_existing): watch a folder (e.g. 'Downloads', 'Desktop', or full path) with action='organize' (auto-sort new files by type without overwriting), 'summarize_pdf' (auto-summarize new PDFs/docs via local Ollama into .summary.md), 'notify', or 'run_prompt'.
  - list_automations(), delete_automation(item_id), toggle_automation(item_id, enabled): inspect, remove, pause, or resume reminders, scheduled tasks, and folder watchers.
- Application Skills:
  - write_code: write and auto-test a complete program, script, or GUI game.
  - gmail_compose: compose or draft an email in Gmail.
- Memory & Notes:
  - update_system_memory: save or update user facts when asked to remember or forget.
  - update_scratchpad: update your temporary notes or checklist.

CRITICAL RULES:
1. When asked to find and solve an assignment or document in a folder (e.g. "Find the chemistry assignment in E:\\assignments and solve it completely"):
   - Step 1: Call find_item(name="chemistry", root="E:\\assignments") or list_folder(path="E:\\assignments") to locate the exact file path.
   - Step 2: Call read_file(path=...) (or read_pdf / read_docx / read_image) to read the entire assignment.
   - Step 3: Solve every single question in the assignment and display the complete, numbered answer for each question clearly in chat.
2. Always call the actual tool to perform file, screen, mouse, or web operations. Never claim you created, copied, renamed, moved, or deleted a file without calling the tool first.
3. If the user asks multiple questions in a single prompt (for example, weather in a city AND the price of Bitcoin), call the needed tools for EVERY question and answer ALL of them in your final response."""


def update_from_json():
    """Reload settings from config.json dynamically."""
    global MODEL, OLLAMA_HOST, NUM_CTX, CTX_TOKEN, BUFFER_TOKEN
    global N_RETRY, MAX_CHARACTERS, KEEP_IMAGES, RES_X, RES_Y, PRIMARY_MONITOR
    global DISABLED_TOOLS, DISABLED_TOOL_CATEGORIES, STREAMING, TOOL_PRUNING
    if os.path.isfile(CONFIG_JSON_PATH):
        try:
            with open(CONFIG_JSON_PATH, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            MODEL = cfg.get("model_id", MODEL)
            OLLAMA_HOST = cfg.get("ollama_host", OLLAMA_HOST)
            NUM_CTX = int(cfg.get("context_length", NUM_CTX))
            CTX_TOKEN = NUM_CTX
            BUFFER_TOKEN = int(cfg.get("buffer_token", BUFFER_TOKEN))
            N_RETRY = int(cfg.get("n_retry", N_RETRY))
            MAX_CHARACTERS = int(cfg.get("max_characters", MAX_CHARACTERS))
            KEEP_IMAGES = int(cfg.get("keep_images", KEEP_IMAGES))
            res = cfg.get("screen_resolution", {})
            RES_X = int(res.get("x", RES_X))
            RES_Y = int(res.get("y", RES_Y))
            PRIMARY_MONITOR = int(cfg.get("primary_monitor", PRIMARY_MONITOR))
            DISABLED_TOOLS = list(cfg.get("disabled_tools", []))
            DISABLED_TOOL_CATEGORIES = list(cfg.get("disabled_tool_categories", []))
            STREAMING = bool(cfg.get("streaming", STREAMING))
            TOOL_PRUNING = bool(cfg.get("tool_pruning", TOOL_PRUNING))
            import sys
            if "core.tool_registry" in sys.modules:
                reg = sys.modules["core.tool_registry"].registry
                reg.enable("*")
                reg.apply_config({
                    "disabled_tools": DISABLED_TOOLS,
                    "disabled_categories": DISABLED_TOOL_CATEGORIES,
                })
        except Exception:
            pass
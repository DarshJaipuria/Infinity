# Infinity

A local-first AI agent for Windows powered by [Ollama](https://ollama.com).
Infinity combines an opaque **Dynamic Edge Dock & Mini-HUD**, **true real-time token streaming**,
**dynamic tool pruning**, a **Windows UI Automation (UIA)** engine, **3-tier guarded OS & PowerShell control**
with inline **Approve / Deny** chat cards, and a **background scheduler & folder watcher**—all running
100% free and privately on your own PC.

## Features

| Capability | What It Does |
|---|---|
| **Dynamic Edge Dock & Mini-HUD** | Tucks into a slim, draggable edge pill (Top, Left, or Right with bezel-push hover protection for browser tabs) and expands into a solid-opacity Mini-HUD carousel: **Ask Infinity**, **Media Player & Plays-Only Audio Visualizer** (Prime Video, Spotify, YouTube, Netflix), **Reminders & Watchers**, editable **Timer** (`±5m` + direct time entry), **Stopwatch**, **Live Weather**, **Battery**, **CPU/RAM/GPU**, and **2 Pinned Apps** |
| **True Token Streaming** | Streams responses live from Ollama token-by-token in both the Glass GUI and CLI, with instant HTTP-socket Stop abort (`■` or `Esc`) |
| **Dynamic Tool Pruning** | Matches user intent in <1 ms (zero extra LLM calls) to send 0 tools for pure chat and only the relevant tool group(s) for action turns—faster inference and fewer wrong tool calls on local 4B models |
| **Background Scheduler & Folder Watchers** | Natural-language one-off & recurring reminders that pop up on the Dynamic Edge Dock (with chime + **Snooze 5m / Dismiss**), queued background tasks, and safe folder watchers that auto-organize `Downloads/` (ignoring `.crdownload`/`.part`/`.tmp` partial downloads, collision-safe renaming) or auto-summarize new PDFs via local Ollama |
| **Safe PowerShell, OS Control & Inline Approve/Deny** | Run PowerShell, Git, clipboard, process management, and flush multi-monitor window snapping behind a 3-tier safety gate: read-only commands auto-run, mutating actions render an inline **✓ Approve / ✕ Deny** preview card inside chat, and critical Windows paths/processes stay hard-blocked |
| **Windows UI Automation (UIA)** | Uses native Windows accessibility trees (`pywinauto`) to inspect, click (even icon-only buttons), type into, and read live Chrome, VS Code, Spotify, and File Explorer windows—surviving UI redesigns with automatic OCR fallback |
| **File & Document Tools** | Finds, lists, reads (PDF, DOCX, CSV, JSON, images, text), creates, patches, copies, moves, renames, and deletes files and folders |
| **Coding & Web Skills** | `write_code` (auto-tests & repairs scripts/GUI apps), `web_research`, `gmail_compose` (drafts only—never clicks Send), live weather, web search, and Wikipedia |
| **Unified `@tool` Registry & Plugins** | Auto-generates OpenAI/Ollama JSON schemas from Python type hints + docstrings with Pydantic validation; drop custom tools into `plugins/` |


## Video Demo


https://github.com/user-attachments/assets/74f07172-c9f1-4e78-b28c-04bc3f4b26d0


## Requirements

- **Windows 10 / 11 (64-bit)**
- **Python 3.11, 3.12, or 3.13 (64-bit)** with `tkinter` (**3.12 recommended**)
- **[Ollama](https://ollama.com/download)** installed and running with a local model (default: `qwen3.5:4b`)

## Quick Install & Run

```bat
git clone https://github.com/DarshJaipuria/Infinity.git
cd Infinity
setup.bat
```

*(In PowerShell, run `.\setup.bat` and `.\run.bat`.)*

If you are updating an existing `.venv`, sync dependencies once:

```bat
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Verify everything and launch:

```bat
.venv\Scripts\python.exe test_registry.py
.venv\Scripts\python.exe doctor.py
run.bat
```

For classic terminal mode (with live token streaming and background notifications):

```bat
run.bat --cli
```

## Configuration (`config.json`)

| Key | Description | Default |
|---|---|---|
| `ollama_host` | Ollama server URL | `http://localhost:11434` |
| `model_id` | Local Ollama model | `qwen3.5:4b` |
| `context_length` | Context window size in tokens | `32768` |
| `buffer_token` | Tokens reserved for model replies | `4096` |
| `streaming` | Stream tokens live from Ollama (`true` / `false`) | `true` |
| `tool_pruning` | Dynamically prune irrelevant tool schemas per turn | `true` |
| `screen_resolution` | Display dimensions (`x`, `y`) | `1920 x 1080` |
| `disabled_tools` | Optional tool names or globs to hide from the model | `[]` |
| `disabled_tool_categories` | Optional tool categories to disable | `[]` |

Run `/update` in chat to reload `config.json` without restarting, or `/automations` to view active reminders, scheduled tasks, and folder watchers. UI Dock & widget preferences live in the in-app **⚙ Settings** menu (`data/ui_settings.json`).

## Project Structure

```text
main.py             entry point (Glass GUI + streaming CLI)
setup.bat           one-step Windows installer
run.bat             launches Infinity inside .venv
doctor.py           environment and setup health checker
test_registry.py    automated verification suite (registry, pruning, streaming, UIA, safety, scheduler)
requirements.txt    Python dependencies
config.py           runtime settings and system prompt
config.json         user-editable runtime configuration
core/               agent loop, streaming LLM, dynamic tool router, Windows UIA engine, 3-tier safety gate, background scheduler & watchers, tool registry, memory, OCR, desktop, web, code lab
skills/             high-level skills (write_code, file_manager, gmail_compose, web_research)
tools/              unified @tool modules (desktop/UIA, os_control, scheduler_tools, files, coding, web, hands, eyes, gmail, control, aliases)
plugins/            drop-in custom @tool modules
ui/                 PyQt6 Glass GUI, inline Approve/Deny cards, Dynamic Edge Dock, Mini-HUD widgets, Media Visualizer bridge, embedded Settings
workflows/          reusable Markdown workflows
data/Shortcuts.md   keyboard-shortcut reference
```

## Safety & Privacy

- Everything runs 100% locally via Ollama; chat history, logs, memory, automations, watcher move logs, UI settings, screenshots, and generated code stay on your machine and are excluded by `.gitignore`.
- Destructive PowerShell, Git, process-kill, and file-delete operations require explicit approval via an inline **✓ Approve / ✕ Deny** preview card; critical Windows system paths, OS processes, and force-pushes to `main`/`master` are hard-blocked.
- Click the red **`■` Stop** button or press **`Esc`** at any time to abort generation, shell commands, or desktop automation immediately.

## License

MIT License — see [LICENSE](LICENSE).

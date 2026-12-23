# Infinity — Local-First Desktop AI Agent

**Infinity** is a 100% local-first Windows desktop AI agent by **Darsh Jaipuria**, powered by [Ollama](https://ollama.com). It combines local LLM inference tuned for 6 GB VRAM GPUs with a PyQt6 Liquid-Glass GUI, a Dynamic Edge Dock, a Rich-powered CLI, Windows UI Automation, in-memory OCR, CPU voice I/O, direct Google Workspace Desktop OAuth integration, a self-testing Code Lab, and a 3-tier safety gate—all running privately on your PC.

## Architecture & Key Capabilities

| Layer | Implementation |
|---|---|
| **Local LLM Inference** | Connects to local Ollama (`core/llm.py`, default `qwen3.5:4b`, `context_length: 8192`, `buffer_token: 1024`, `keep_alive: "15m"` tuned for 6 GB VRAM) with real-time token streaming and instant HTTP abort (`■` Stop / `Esc`). |
| **Desktop UI & CLI** | PyQt6 **Liquid-Glass GUI** (`ui/glass_gui.py`), collapsible **Dynamic Edge Dock** (`ui/dock_bar.py`) with Mini-HUD widgets (Media Player & audio visualizer, Reminders & Watchers, Timer, Stopwatch, Weather, Battery, CPU/RAM/GPU, Pinned Apps), plus a **Rich CLI** (`main.py --cli`). |
| **0-LLM Quick Actions & Tool Router** | Instant zero-LLM dispatch for common app launches, closes, and web shortcuts (`plugins/quick_actions.py`), paired with a `<1 ms` regex/intent **Dynamic Tool Router** (`core/tool_router.py`) that sends only relevant tool schemas per turn. |
| **Windows UIA & In-Memory Screen Reading** | Native Windows accessibility-tree control via `pywinauto` (`core/uia_engine.py`) for Chrome, VS Code, Spotify, and Explorer, backed by fast in-memory `mss` capture and `RapidOCR` (`core/screen.py`). |
| **CPU Voice Engine** | Standalone CPU-only `int8` `faster-whisper` (`base.en`) speech-to-text paired with `edge-tts` + `pygame` playback and an offline `pyttsx3` fallback (`plugins/voice.py`). |
| **Google Workspace (Desktop OAuth)** | Direct local OAuth2 integration (`plugins/google_workspace.py`) for Gmail, Google Calendar, Google Drive (read-only), and Google Tasks. |
| **Self-Testing Code Lab** | `core/code_lab.py` and the `write_code` skill validate syntax/imports (`pyflakes`), execute generated scripts/GUIs in isolation, and repair errors automatically. |
| **3-Tier Safety Gate & Scheduler** | `core/safety.py` auto-runs read-only commands, prompts with inline **✓ Approve / ✕ Deny** cards for mutating actions, and hard-blocks critical system paths/processes. `core/scheduler.py` handles reminders, scheduled tasks, and safe folder watchers. |

## Requirements

- **OS:** Windows 10 / 11 (64-bit)
- **Python:** 3.11 or 3.12 (64-bit, with `tkinter`)
- **Ollama:** [Install Ollama](https://ollama.com/download) and pull a local model (default: `qwen3.5:4b`)

## Local Setup

1. **Clone and create a virtual environment:**

   ```bat
   git clone https://github.com/DarshJaipuria/Infinity.git
   cd Infinity
   python -m venv .venv
   .venv\Scripts\python.exe -m pip install --upgrade pip
   .venv\Scripts\python.exe -m pip install -r requirements.txt
   ```

   *(Or run `setup.bat` to automate `.venv` creation and dependency installation.)*

2. **Pull the default local model in Ollama:**

   ```bat
   ollama pull qwen3.5:4b
   ```

3. **Verify the environment and launch Infinity:**

   ```bat
   .venv\Scripts\python.exe test_registry.py
   .venv\Scripts\python.exe doctor.py
   run.bat
   ```

   To launch in terminal mode instead of the PyQt6 GUI:

   ```bat
   run.bat --cli
   ```

## Optional: Google Workspace OAuth Setup

1. In Google Cloud Console, enable the **Gmail**, **Calendar**, **Drive**, and **Tasks** APIs.
2. Create an **OAuth 2.0 Client ID** of type **Desktop app** and download the JSON file.
3. Save it locally as `data/google_credentials.json` (git-ignored).
4. Run the one-time login and self-test:

   ```bat
   .venv\Scripts\python.exe plugins\google_workspace.py
   ```

   Your OAuth token is cached locally in `data/google_token.json` (git-ignored).

## Configuration (`config.json`)

| Key | Description | Default |
|---|---|---|
| `ollama_host` | Local Ollama server URL | `http://localhost:11434` |
| `model_id` | Local Ollama model | `qwen3.5:4b` |
| `context_length` | Context window size in tokens | `8192` |
| `buffer_token` | Tokens reserved for model replies | `1024` |
| `keep_alive` | Ollama model keep-alive duration | `15m` |
| `streaming` | Stream tokens live from Ollama | `true` |
| `tool_pruning` | Dynamically prune irrelevant tool schemas per turn | `true` |
| `screen_resolution` | Display dimensions (`x`, `y`) | `1920 x 1080` |

Run `/update` in chat to reload `config.json` without restarting, or `/automations` to inspect active reminders and folder watchers.

## Project Structure

```text
main.py             Entry point (PyQt6 Glass GUI + Rich CLI)
setup.bat           Windows .venv setup script
run.bat             Launches Infinity inside .venv
doctor.py           Environment and dependency health checker
test_registry.py    Verification suite (registry, router, UIA, safety, scheduler)
config.py           Runtime settings and system prompt
config.json         User-editable runtime configuration
core/               Agent loop, Ollama LLM client, dynamic tool router, UIA, OCR, safety gate, scheduler, Code Lab
skills/             High-level skills (write_code, file_manager, gmail_compose, web_research)
tools/              Unified @tool modules (desktop, os_control, scheduler_tools, files, coding, web, hands, eyes, gmail)
plugins/            Drop-in plugins (quick_actions, voice, google_workspace)
ui/                 PyQt6 Liquid-Glass GUI, Dynamic Edge Dock, Mini-HUD widgets, media bridge, settings
workflows/          Reusable Markdown workflows
data/Shortcuts.md   Keyboard-shortcut reference
```

## License

MIT License — see [LICENSE](LICENSE).

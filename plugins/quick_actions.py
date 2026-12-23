# plugins/quick_actions.py
import os
import re
import shutil
import subprocess
import webbrowser
from urllib.parse import quote_plus

from core.tool_registry import tool

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# alias -> (method, target)
#   "startfile": os.startfile(target)
#   "popen":     subprocess.Popen(target list, creationflags=CREATE_NO_WINDOW)
_APPS = {
    "chrome": ("popen", ["cmd", "/c", "start", "", "chrome"]),
    "google chrome": ("popen", ["cmd", "/c", "start", "", "chrome"]),
    "edge": ("popen", ["cmd", "/c", "start", "", "msedge"]),
    "microsoft edge": ("popen", ["cmd", "/c", "start", "", "msedge"]),
    "vscode": ("popen", ["cmd", "/c", "start", "", "code"]),
    "vs code": ("popen", ["cmd", "/c", "start", "", "code"]),
    "visual studio code": ("popen", ["cmd", "/c", "start", "", "code"]),
    "spotify": ("startfile", "spotify:"),
    "notepad": ("popen", ["notepad.exe"]),
    "calculator": ("popen", ["calc.exe"]),
    "calc": ("popen", ["calc.exe"]),
    "explorer": ("popen", ["explorer.exe"]),
    "file explorer": ("popen", ["explorer.exe"]),
    "files": ("popen", ["explorer.exe"]),
    "terminal": ("terminal", None),
    "windows terminal": ("terminal", None),
    "cmd": ("popen", ["cmd", "/c", "start", "", "cmd"]),
    "command prompt": ("popen", ["cmd", "/c", "start", "", "cmd"]),
    "powershell": ("popen", ["cmd", "/c", "start", "", "powershell"]),
    "paint": ("popen", ["mspaint.exe"]),
    "whatsapp": ("startfile", "whatsapp:"),
    "discord": ("startfile", "discord://"),
    "settings": ("startfile", "ms-settings:"),
}

# alias -> Windows process image name (used by taskkill /IM)
CLOSE_APP_MAP = {
    "calculator": "CalculatorApp.exe",
    "calc": "CalculatorApp.exe",
    "notepad": "Notepad.exe",
    "chrome": "chrome.exe",
    "google chrome": "chrome.exe",
    "edge": "msedge.exe",
    "microsoft edge": "msedge.exe",
    "vscode": "Code.exe",
    "vs code": "Code.exe",
    "visual studio code": "Code.exe",
    "spotify": "Spotify.exe",
    "paint": "mspaint.exe",
    "discord": "Discord.exe",
    "whatsapp": "WhatsApp.exe",
    "terminal": "WindowsTerminal.exe",
    "windows terminal": "WindowsTerminal.exe",
    "cmd": "WindowsTerminal.exe",
}


def _open_url(url: str) -> bool:
    try:
        return bool(webbrowser.open(url))
    except Exception:
        return False


def _maps_route(destination: str, origin: str = "") -> str:
    destination = (destination or "").strip()
    origin = (origin or "").strip()
    if not destination:
        return "No destination provided."
    url = "https://www.google.com/maps/dir/?api=1&destination=" + quote_plus(destination)
    if origin:
        url += "&origin=" + quote_plus(origin)
    if not _open_url(url):
        return "Could not open the browser for Google Maps."
    if origin:
        return f"Opened Google Maps route from {origin} to {destination}."
    return f"Opened Google Maps route to {destination}."


def _amazon(query: str) -> str:
    query = (query or "").strip()
    if not query:
        return "No search query provided."
    if not _open_url("https://www.amazon.in/s?k=" + quote_plus(query)):
        return "Could not open the browser for Amazon."
    return f"Searching Amazon.in for {query}."


def _youtube(query: str) -> str:
    query = (query or "").strip()
    if not query:
        return "No search query provided."
    if not _open_url("https://www.youtube.com/results?search_query=" + quote_plus(query)):
        return "Could not open the browser for YouTube."
    return f"Searching YouTube for {query}."


def _normalize_app(name: str) -> str:
    return re.sub(r"\s+", " ", (name or "").strip().lower().rstrip(".!?"))


def _launch(app_name: str) -> str:
    key = _normalize_app(app_name)
    entry = _APPS.get(key)
    if entry is None:
        return f"Unknown app '{app_name}'. Known apps: {', '.join(sorted(_APPS))}."
    method, target = entry
    try:
        if method == "startfile":
            os.startfile(target)  # type: ignore[attr-defined]
        elif method == "terminal":
            if shutil.which("wt"):
                subprocess.Popen(["wt.exe"], creationflags=_NO_WINDOW)
            else:
                subprocess.Popen(
                    ["cmd", "/c", "start", "", "cmd"], creationflags=_NO_WINDOW
                )
        else:
            subprocess.Popen(target, creationflags=_NO_WINDOW)
        return f"Launched {key}."
    except Exception as exc:
        return f"Failed to launch {key}: {exc}"


def _close(app_name: str) -> str:
    try:
        key = _normalize_app(app_name)
        exe = CLOSE_APP_MAP.get(key)
        if exe is None:
            return (
                f"Unknown app '{app_name}'. Closable apps: "
                f"{', '.join(sorted(CLOSE_APP_MAP))}."
            )
        result = subprocess.run(
            ["taskkill", "/IM", exe, "/F"],
            capture_output=True,
            text=True,
            creationflags=_NO_WINDOW,
        )
        if result.returncode == 0:
            return f"Closed {key}."
        output = ((result.stdout or "") + " " + (result.stderr or "")).lower()
        if (
            result.returncode == 128
            or "not found" in output
            or "no running instance" in output
        ):
            return f"{key} was not running."
        detail = (result.stderr or result.stdout or "").strip()
        return f"Failed to close {key}: {detail or 'taskkill error ' + str(result.returncode)}"
    except Exception as exc:
        return f"Failed to close {app_name}: {exc}"


@tool(category="plugins")
def open_maps_route(destination: str, origin: str = "") -> str:
    """Open Google Maps directions to a destination in the default browser.

    Args:
        destination: where to navigate to
        origin: optional starting point (defaults to the user's current location)
    """
    return _maps_route(destination, origin)


@tool(category="plugins")
def search_amazon(query: str) -> str:
    """Search for a product on Amazon India in the default browser.

    Args:
        query: the product to search for
    """
    return _amazon(query)


@tool(category="plugins")
def search_youtube(query: str) -> str:
    """Search YouTube in the default browser.

    Args:
        query: what to search for
    """
    return _youtube(query)


@tool(category="plugins")
def launch_app(app_name: str) -> str:
    """Launch a common Windows app (chrome, edge, vscode, spotify, notepad, calculator, explorer, terminal, cmd, powershell, paint, whatsapp, discord, settings).

    Args:
        app_name: the name or alias of the app to launch
    """
    return _launch(app_name)


@tool(category="plugins")
def close_app(app_name: str) -> str:
    """Close a running Windows app by force (calculator, notepad, chrome, edge, vscode, spotify, paint, discord, whatsapp, terminal, cmd).

    Args:
        app_name: the name or alias of the app to close
    """
    return _close(app_name)


@tool(category="plugins")
def switch_brain(model_name: str) -> str:
    """Switch the active local Ollama model (the agent's brain) live, without a restart.

    Args:
        model_name: the installed Ollama model name or prefix to switch to (e.g. qwen3.5:4b)
    """
    try:
        from core.llm import LLM

        return LLM().set_model(model_name)
    except Exception as exc:
        return f"Failed to switch model: {exc}"


@tool(category="plugins")
def list_brains() -> str:
    """List all locally installed Ollama models that can be used as the agent's brain."""
    try:
        from core.llm import LLM

        models = LLM().list_local_models()
    except Exception as exc:
        return f"Failed to list models: {exc}"
    if not models:
        return "No local Ollama models found. Is the Ollama server running?"
    return "Local models: " + ", ".join(models) + "."


_MULTI_STEP_RE = re.compile(r"\b(and|then|also)\b", re.IGNORECASE)

_SWITCH_RES = (
    re.compile(
        r"^(?:please\s+)?switch\s+(?:the\s+)?(?:brain|model)\s+to\s+(?P<name>\S+)$",
        re.IGNORECASE,
    ),
    re.compile(r"^(?:please\s+)?use\s+(?:the\s+)?model\s+(?P<name>\S+)$", re.IGNORECASE),
)

_LIST_BRAINS_RE = re.compile(
    r"^(?:please\s+)?list\s+(?:local\s+)?(?:models|brains)$", re.IGNORECASE
)

_ROUTE_RE = re.compile(
    r"^(?:please\s+)?(?:get\s+)?(?:route|directions?|navigate|maps?)\s+"
    r"(?:from\s+(?P<origin>.+?)\s+)?to\s+(?P<dest>.+)$",
    re.IGNORECASE,
)

_AMAZON_RES = (
    re.compile(
        r"^(?:please\s+)?(?:find|buy|search|get|order)\s+(?P<q>.+?)\s+on\s+amazon(?:\.in)?$",
        re.IGNORECASE,
    ),
    re.compile(r"^(?:please\s+)?search\s+amazon(?:\.in)?\s+for\s+(?P<q>.+)$", re.IGNORECASE),
    re.compile(r"^(?:please\s+)?amazon(?:\.in)?\s+(?P<q>.+)$", re.IGNORECASE),
)

_YOUTUBE_RES = (
    re.compile(r"^(?:please\s+)?search\s+youtube\s+for\s+(?P<q>.+)$", re.IGNORECASE),
    re.compile(
        r"^(?:please\s+)?(?:play|watch|find|search)\s+(?P<q>.+?)\s+on\s+youtube$",
        re.IGNORECASE,
    ),
    re.compile(r"^(?:please\s+)?youtube\s+(?P<q>.+)$", re.IGNORECASE),
)

_APP_RE = re.compile(
    r"^(?:please\s+)?(?:open|launch|start)\s+(?:the\s+)?(?P<app>.+)$", re.IGNORECASE
)

_CLOSE_RE = re.compile(
    r"^(?:please\s+)?(?:close|quit|kill)\s+(?:the\s+)?(?P<app>.+)$", re.IGNORECASE
)


def try_quick_action(user_text: str) -> str | None:
    """Handle clean single-intent commands instantly without the LLM.

    Returns a confirmation string if a command matched and ran, else None.
    """
    try:
        text = (user_text or "").strip()
        text = text.rstrip(".!?").strip()
        if not text or len(text) > 120:
            return None
        if _MULTI_STEP_RE.search(text):
            return None

        if _LIST_BRAINS_RE.match(text):
            return list_brains()

        for rx in _SWITCH_RES:
            m = rx.match(text)
            if m and m.group("name").strip():
                return switch_brain(m.group("name").strip())

        m = _ROUTE_RE.match(text)
        if m:
            dest = m.group("dest").strip()
            origin = (m.group("origin") or "").strip()
            if dest:
                return _maps_route(dest, origin)
            return None

        for rx in _AMAZON_RES:
            m = rx.match(text)
            if m and m.group("q").strip():
                return _amazon(m.group("q").strip())

        for rx in _YOUTUBE_RES:
            m = rx.match(text)
            if m and m.group("q").strip():
                return _youtube(m.group("q").strip())

        m = _CLOSE_RE.match(text)
        if m:
            app = _normalize_app(m.group("app"))
            if app in CLOSE_APP_MAP:
                return _close(app)
            return None

        m = _APP_RE.match(text)
        if m:
            app = _normalize_app(m.group("app"))
            if app in _APPS:
                return _launch(app)

        return None
    except Exception:
        return None
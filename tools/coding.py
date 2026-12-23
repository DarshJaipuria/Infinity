import os
import subprocess
import sys

import config
from core import code_lab, editor
from core.llm import LLM
from . import tool, STATE

try:
    from core import desktop   # used only to bring the terminal back to the front
except Exception:
    desktop = None

# Generated code containing these will not be run
BLOCKED = [
    "os.remove", "os.unlink", "os.rmdir", "os.system",
    "shutil.rmtree", "subprocess", "__import__", "eval(", "exec(",
]

_llm = None


def _get_llm():
    global _llm
    if _llm is None:
        _llm = LLM()
    return _llm


def _back_to_terminal():
    if desktop:
        try:
            desktop.return_to_terminal()
        except Exception:
            pass


# =====================================================================
#  The main builder: plans, writes (live in the editor), tests and repairs a program
# =====================================================================
@tool(
    "Write a complete program for the user and test it automatically. Handles console programs "
    "and single-file tkinter games or GUI apps (menus, scores, high scores, restart...). "
    "Pass the user's request in full, with every detail they gave.",
    parameters={
        "request": {
            "type": "string",
            "description": "What to build, in the user's words, including rules, features and controls",
        }
    },
    required=["request"],
)
def build_program(request):
    try:
        result = code_lab.build(_get_llm(), str(request))
    except editor.TypingAborted as e:
        STATE["abort"] = True
        _back_to_terminal()
        return f"Stopped: writing the program was cancelled ({e})."
    except (RuntimeError, OSError) as e:
        _back_to_terminal()
        return f"Error: {e}"

    STATE["last_file"] = result["path"]
    STATE["last_code"] = result["code"]
    STATE["typed"] = True
    STATE["build"] = result
    _back_to_terminal()
    return f"Built {os.path.basename(result['path'])}."


# =====================================================================
#  Older, simpler tools (still available)
# =====================================================================
def _clean(code):
    """Remove markdown fences if the model added them."""
    code = code.strip()
    if code.startswith("```"):
        lines = code.splitlines()[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        code = "\n".join(lines)
    return code


def _safe_name(filename):
    name = os.path.basename(filename)
    if not name.endswith(".py"):
        name += ".py"
    return name


def _write_direct(path, code):
    with open(path, "w", encoding="utf-8") as f:
        f.write(code)


def _type_in_editor(path, code):
    editor.type_into_editor(path, code, delay=config.TYPE_DELAY, hold=config.EDITOR_HOLD)
    _back_to_terminal()


@tool(
    "Save a complete Python program to a file in the workspace.",
    parameters={
        "filename": {"type": "string", "description": "Short file name, e.g. prime_checker.py"},
        "code": {"type": "string", "description": "The complete Python source code"},
    },
    required=["filename", "code"],
)
def save_file(filename, code):
    os.makedirs(config.WORKSPACE_DIR, exist_ok=True)
    name = _safe_name(filename)
    code = _clean(code)
    path = os.path.join(config.WORKSPACE_DIR, name)

    typed = False
    note = ""
    if config.VISIBLE_TYPING:
        try:
            _type_in_editor(path, code)
            typed = True
        except editor.TypingAborted as e:
            _back_to_terminal()
            STATE["abort"] = True
            return f"Stopped: typing was cancelled ({e})."
        except Exception as e:
            note = f" (visible typing failed: {e}; the file was written directly)"

    if not typed:
        _write_direct(path, code)

    STATE["last_file"] = path
    STATE["last_code"] = code
    STATE["typed"] = typed
    STATE.pop("last_run", None)
    return f"Saved {name}.{note} Now test it with run_python."


@tool(
    "Run a saved Python file and return its output. If the program uses input(), "
    "put the test values in test_input, one per line.",
    parameters={
        "filename": {"type": "string", "description": "File name used in save_file"},
        "test_input": {"type": "string", "description": "Text fed to input(), one value per line"},
    },
    required=["filename"],
)
def run_python(filename, test_input=""):
    path = os.path.join(config.WORKSPACE_DIR, _safe_name(filename))
    if not os.path.exists(path):
        return "Error: file not found. Use save_file first."

    with open(path, encoding="utf-8") as f:
        code = f.read()
    for bad in BLOCKED:
        if bad in code:
            return f"Blocked: the code contains '{bad}', which is not allowed. Rewrite without it."

    if test_input and not test_input.endswith("\n"):
        test_input += "\n"

    try:
        r = subprocess.run(
            [sys.executable, path],
            input=test_input,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=config.RUN_TIMEOUT,
            cwd=config.WORKSPACE_DIR,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
    except subprocess.TimeoutExpired:
        return f"Error: program ran longer than {config.RUN_TIMEOUT}s (maybe waiting for input or an infinite loop)."

    output = (r.stdout + r.stderr).strip()[:2000]
    STATE["last_run"] = {"input": test_input.strip(), "output": output, "ok": r.returncode == 0}
    status = "OK" if r.returncode == 0 else f"FAILED (exit code {r.returncode})"
    return f"{status}\nOutput:\n{output or '(no output)'}"


# =====================================================================
#  Merged from functions/coding_functions.py: project-folder coding tools.
#  Schemas are generated from the type hints below (no hand-written JSON).
# =====================================================================
import base64
import fnmatch
import json
import re
import shutil
import uuid
from typing import Optional

from pydantic import AliasChoices, BaseModel, Field

_BASE_DIR = None        # set by set_base_dir(); None means the Infinity workspace folder
_SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".idea", ".vscode"}


def _base():
    return os.path.realpath(_BASE_DIR or config.WORKSPACE_DIR)


def _resolve(path):
    p = os.path.expandvars(os.path.expanduser(str(path or "").strip().strip('"').strip("'")))
    return os.path.normpath(p if os.path.isabs(p) else os.path.join(_base(), p))


def _max_chars():
    return int(getattr(config, "MAX_CHARACTERS", 10000))


def _inside_base(path):
    base = _base()
    try:
        return os.path.commonpath([base, os.path.realpath(path)]) == base
    except ValueError:
        return False


@tool(description="Set the project folder that the coding tools use for relative paths (created if missing).",
      category="coding")
def set_base_dir(path: str) -> str:
    global _BASE_DIR
    _BASE_DIR = os.path.abspath(os.path.expanduser(str(path).strip().strip('"')))
    os.makedirs(_BASE_DIR, exist_ok=True)
    return f"Base directory set to {_BASE_DIR}"


@tool(description="Search text inside files. Returns 'file:line: text' lines (or just file names with files_only). "
                  "Case-insensitive unless is_regexp is true.", category="coding")
def grep_search(query: str, path: str = "", is_regexp: bool = False, include_pattern: Optional[str] = None,
                max_results: int = 30, files_only: bool = False, include_ignored_files: bool = False) -> str:
    """
    Args:
        query: text or regular expression to look for
        path: folder or file to search (default: the project folder)
        is_regexp: treat query as a regular expression
        include_pattern: only search files matching this glob, e.g. **/*.py
        max_results: stop after this many matches
        files_only: return matching file names instead of lines
        include_ignored_files: also search .git, node_modules, venv, __pycache__
    """
    root = _resolve(path)
    if not os.path.exists(root):
        return f"Directory not found: {root}"
    try:
        rx = re.compile(query) if is_regexp else None
    except re.error as e:
        return f"Error: invalid regular expression: {e}"
    needle = str(query).lower()
    pat = (include_pattern or "").replace("\\", "/")
    pat_short = pat.replace("**/", "")

    def wanted(rel):
        rel = rel.replace("\\", "/")
        return not pat or fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch(rel, pat_short) \
            or fnmatch.fnmatch(os.path.basename(rel), pat_short)

    paths = []
    if os.path.isfile(root):
        paths.append((root, os.path.basename(root)))
    else:
        for cur, dirs, names in os.walk(root):
            if not include_ignored_files:
                dirs[:] = [d for d in dirs if d.lower() not in _SKIP_DIRS]
            for n in names:
                fp = os.path.join(cur, n)
                rel = os.path.relpath(fp, root)
                if wanted(rel):
                    paths.append((fp, rel))

    hits, seen = [], set()
    for fp, rel in paths:
        try:
            if os.path.getsize(fp) > 2_000_000:
                continue
            with open(fp, "r", encoding="utf-8", errors="ignore") as fh:
                for lno, line in enumerate(fh, 1):
                    if (rx.search(line) if rx else needle in line.lower()):
                        if files_only:
                            if rel not in seen:
                                seen.add(rel)
                                hits.append(rel)
                            break
                        hits.append(f"{rel}:{lno}: {line.strip()[:120]}")
                        if len(hits) >= max_results:
                            break
        except Exception:
            continue
        if len(hits) >= max_results:
            break
    if not hits:
        return f"No matches found for '{query}' in {root}"
    return "\n".join(hits[:max_results])


_LANG_BY_EXT = {".py": "python", ".pyw": "python", ".js": "javascript", ".mjs": "javascript", ".cjs": "javascript",
                ".ts": "typescript", ".ps1": "powershell", ".sh": "bash", ".json": "json"}
_LANG_ALIAS = {"py": "python", "js": "javascript", "ts": "typescript", "ps1": "powershell", "sh": "bash", "shell": "bash"}


def _external_syntax(lang, path):
    """Run node / tsc / PowerShell / bash as a syntax checker -> (exit_code, output, timed_out) or an error string."""
    stdin = None
    if lang == "javascript":
        exe = shutil.which("node")
        cmd = [exe, "--check", path] if exe else None
        missing = "Node.js is required for JavaScript syntax checking but was not found on PATH."
    elif lang == "typescript":
        exe = shutil.which("tsc")
        cmd = [exe, "--noEmit", "--pretty", "false", "--skipLibCheck", "--noResolve", "--target", "ESNext", path] if exe else None
        missing = "The TypeScript compiler (tsc) is required but was not found on PATH."
    elif lang == "powershell":
        exe = shutil.which("pwsh") or shutil.which("powershell")
        cmd = [exe, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", "-"] if exe else None
        missing = "PowerShell is required for PowerShell syntax checking but was not found on PATH."
        if exe:
            enc = base64.b64encode(path.encode("utf-8")).decode("ascii")
            stdin = ("$path = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('" + enc + "')); "
                     "$tokens=$null; $errs=$null; "
                     "[void][System.Management.Automation.Language.Parser]::ParseFile($path,[ref]$tokens,[ref]$errs); "
                     "$errs | ForEach-Object { Write-Output $_.Message }; if ($errs.Count -gt 0) { exit 1 }")
    elif lang == "bash":
        exe = shutil.which("bash") or shutil.which("sh")
        cmd = [exe, "-n", path] if exe else None
        missing = "Bash or sh is required for shell syntax checking but was not found on PATH."
    else:
        return "Unsupported language. Supported: Python, JavaScript, TypeScript, PowerShell, Bash, JSON."
    if cmd is None:
        return missing
    try:
        r = subprocess.run(cmd, input=stdin, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=30, check=False)
        return r.returncode, (r.stdout + r.stderr).strip(), False
    except subprocess.TimeoutExpired as e:
        out = (e.stdout or "") + (e.stderr or "")
        return None, (out.decode("utf-8", "replace") if isinstance(out, bytes) else out).strip(), True


@tool(description="Check a file's syntax before running it: Python, JavaScript, TypeScript, PowerShell, Bash or JSON. "
                  "The language is guessed from the file extension if not given.", category="coding")
def check_syntax(path: str, language: str = "") -> str:
    p = _resolve(path)
    if not os.path.isfile(p):
        return f"File not found: {p}"
    lang = language.strip().lower()
    lang = _LANG_ALIAS.get(lang, lang) or _LANG_BY_EXT.get(os.path.splitext(p)[1].lower(), "")
    if not lang:
        return f"Syntax check skipped for {os.path.splitext(p)[1] or 'this file'} (treated as valid)."
    if lang == "python":
        try:
            with open(p, "r", encoding="utf-8") as f:
                compile(f.read(), p, "exec")
            return f"Syntax OK for {p}"
        except SyntaxError as e:
            return f"Syntax error in {p} at line {e.lineno}: {e.msg}"
        except ValueError as e:
            return f"Syntax error in {p}: {e}"
    if lang == "json":
        try:
            with open(p, "r", encoding="utf-8") as f:
                json.load(f)
            return f"Syntax OK for {p}"
        except json.JSONDecodeError as e:
            return f"JSON error in {p} at line {e.lineno}, column {e.colno}: {e.msg}"
    res = _external_syntax(lang, p)
    if isinstance(res, str):
        return res
    code, out, timed_out = res
    if timed_out:
        return f"Syntax check timed out after 30s for {p}"
    if code == 0:
        return f"Syntax OK ({lang}) for {p}"
    return f"Syntax errors ({lang}, exit code {code}) in {p}:\n{out[:_max_chars()]}"


def _batch_command(runtime, script_path, arguments):
    meta = '&|<>^()%!"'
    if any(c in meta for c in script_path) or any(c in meta for a in arguments for c in a):
        raise ValueError("Batch script paths and arguments cannot contain Command Prompt metacharacters.")
    return f"{subprocess.list2cmdline([runtime])} /d /c {subprocess.list2cmdline([script_path, *arguments])}"


@tool(description="Run a script that lives inside the project folder (.py, .js, .ps1, .bat/.cmd, .sh) and return its "
                  "exit code, stdout and stderr as JSON. Scripts are not sandboxed.",
      category="coding", requires_confirmation=True)
def run_script(script_path: str, arguments: Optional[list[str]] = None, timeout: int = 30,
               interpreter: Optional[str] = None) -> str:
    """
    Args:
        script_path: path relative to the project folder
        arguments: command-line arguments
        timeout: seconds, 1 to 300
        interpreter: executable to use for other script types
    """
    arguments = [str(a) for a in (arguments or [])]
    if os.path.isabs(script_path):
        return "Error: script_path must be relative to the project folder (see set_base_dir)."
    if not 1 <= int(timeout) <= 300:
        return "Error: timeout must be between 1 and 300 seconds."
    base = _base()
    script = os.path.realpath(os.path.join(base, script_path))
    if not _inside_base(script):
        return f"Error: script path escapes the project folder: {script_path}"
    if not os.path.isfile(script):
        return f"Error: script not found: {script_path}"
    ext = os.path.splitext(script)[1].lower()
    batch, args, runtime = None, [], None
    if interpreter:
        runtime = shutil.which(interpreter)
        if runtime is None:
            return f"Error: interpreter not found: {interpreter}"
        name = os.path.basename(runtime).lower()
        if ext in (".bat", ".cmd") and name in ("cmd", "cmd.exe"):
            batch = _batch_command(runtime, script, arguments)
        elif ext == ".ps1" and name in ("powershell", "powershell.exe", "pwsh", "pwsh.exe"):
            args = ["-NoLogo", "-NoProfile", "-NonInteractive", "-File", script, *arguments]
        else:
            args = [script, *arguments]
    elif ext == ".py":
        runtime, args = sys.executable, [script, *arguments]
    elif ext in (".js", ".cjs", ".mjs"):
        runtime, args = shutil.which("node"), [script, *arguments]
        if runtime is None:
            return "Error: Node.js is required to run this script but was not found on PATH."
    elif ext == ".ps1":
        runtime = shutil.which("pwsh") or shutil.which("powershell")
        if runtime is None:
            return "Error: PowerShell is required to run this script but was not found on PATH."
        args = ["-NoLogo", "-NoProfile", "-NonInteractive", "-File", script, *arguments]
    elif ext in (".bat", ".cmd"):
        runtime = shutil.which("cmd.exe") or shutil.which("cmd")
        if runtime is None:
            return "Error: Command Prompt is required to run this script but was not found on PATH."
        batch = _batch_command(runtime, script, arguments)
    elif ext == ".sh":
        runtime = shutil.which("bash") or shutil.which("sh")
        if runtime is None:
            return "Error: Bash or sh is required to run this script but was not found on PATH."
        args = [script, *arguments]
    else:
        return f"Error: cannot pick an interpreter for {ext or 'this file'}; pass interpreter explicitly."
    try:
        r = subprocess.run(batch if batch is not None else [runtime, *args], cwd=base, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=int(timeout), check=False)
        code, timed_out, out, err = r.returncode, False, r.stdout, r.stderr
    except subprocess.TimeoutExpired as e:
        code, timed_out = None, True
        out, err = e.stdout or "", e.stderr or ""
        out = out.decode("utf-8", "replace") if isinstance(out, bytes) else out
        err = err.decode("utf-8", "replace") if isinstance(err, bytes) else err
    lim = _max_chars()
    return json.dumps({"script": os.path.relpath(script, base), "exit_code": code, "timed_out": timed_out,
                       "stdout": out[:lim], "stderr": err[:lim],
                       "stdout_truncated": len(out) > lim, "stderr_truncated": len(err) > lim}, ensure_ascii=False)


class Replacement(BaseModel):
    file_path: str = Field(validation_alias=AliasChoices("file_path", "filePath", "path"),
                           description="file to edit (relative to the project folder)")
    old_string: str = Field(validation_alias=AliasChoices("old_string", "oldString", "old_text"),
                            description="exact text to replace")
    new_string: str = Field(validation_alias=AliasChoices("new_string", "newString", "new_text"),
                            description="replacement text")


@tool(description="Apply several exact-text replacements, possibly in different files. Every replacement is checked "
                  "first; if any fails, nothing is written.", category="coding")
def multi_replace_string_in_file(replacements: list[Replacement], explanation: str = "") -> str:
    plan = {}
    for i, r in enumerate(replacements, 1):
        p = _resolve(r.file_path)
        if p not in plan:
            if not os.path.isfile(p):
                return f"Error: replacement {i}: file not found: {p}. Nothing was changed."
            with open(p, "r", encoding="utf-8") as f:
                plan[p] = f.read()
        if r.old_string not in plan[p]:
            return f"Error: replacement {i}: old_string not found in {p}. Nothing was changed."
        plan[p] = plan[p].replace(r.old_string, r.new_string)
    for p, text in plan.items():
        with open(p, "w", encoding="utf-8") as f:
            f.write(text)
    return f"Applied {len(replacements)} replacement(s) in {len(plan)} file(s): " + ", ".join(plan)


# ---------- Jupyter notebooks ----------
def _nb_load(path):
    with open(path, "r", encoding="utf-8") as f:
        nb = json.load(f)
    if not isinstance(nb, dict):
        raise ValueError(f"Notebook file is not a valid JSON object: {path}")
    cells = nb.setdefault("cells", [])
    if not isinstance(cells, list):
        raise ValueError(f"Notebook cells must be a list: {path}")
    return nb, cells


def _nb_save(path, nb):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(nb, f, indent=1, ensure_ascii=False)
        f.write("\n")


def _nb_cell(cells, cell_id):
    for c in cells:
        if c.get("id") == cell_id:
            return c
    raise KeyError(f"Cell ID not found: {cell_id}")


def _nb_trim(line, limit=None):
    limit = int(_max_chars() if limit is None else limit)
    line = str(line).rstrip("\r\n")
    return line if len(line) <= limit else line[: max(0, limit - 14)] + "[truncated]..."


def _nb_lines(source, start=1, end=None, line_limit=None, max_lines=None):
    if start < 1:
        raise ValueError("start_line must be >= 1")
    if end is not None and end < start:
        raise ValueError("end_line must be >= start_line")
    src = source if isinstance(source, list) else str(source).splitlines()
    rest = src[start - 1:]
    sel = rest[: end - start + 1 if end is not None else None]
    limited = max_lines is not None and len(rest) > max_lines
    if max_lines is not None:
        sel = sel[:max_lines]
    out = [_nb_trim(x, line_limit) for x in sel]
    return out + ["[truncated]..."] if limited else out


def _nb_fmt(value):
    return "\n".join(_nb_trim(x) for x in json.dumps(value, indent=2, ensure_ascii=False, default=str).splitlines())


@tool(description="Create a new, empty Jupyter notebook (.ipynb) in the project folder.", category="notebook")
def create_new_jupyter_notebook(path: str) -> str:
    p = _resolve(path)
    if os.path.exists(p) and os.path.getsize(p) > 0:
        return f"Error: {p} already exists."
    os.makedirs(os.path.dirname(p), exist_ok=True)
    _nb_save(p, {"cells": [], "metadata": {}, "nbformat": 4, "nbformat_minor": 5})
    return p


@tool(description="Append a cell to a notebook. Returns the new cell id.", category="notebook")
def create_cell(notebook_path: str, cell_id: Optional[str] = None, cell_type: str = "code", source: str = "",
                metadata: Optional[dict] = None, execution_count: Optional[int] = None,
                outputs: Optional[list] = None) -> str:
    p = _resolve(notebook_path)
    nb, cells = _nb_load(p)
    cell_id = cell_id or uuid.uuid4().hex
    cell = {"cell_type": cell_type, "id": cell_id, "metadata": dict(metadata or {}),
            "source": source.splitlines(keepends=True) if isinstance(source, str) else (source or [])}
    if cell_type == "code":
        cell["execution_count"] = execution_count
        cell["outputs"] = outputs if outputs is not None else []
    cells.append(cell)
    _nb_save(p, nb)
    return str(cell_id)


@tool(description="List the cells of a notebook (index, id, type and the first lines of each).", category="notebook")
def list_cells(notebook_path: str, limit: int = 50) -> str:
    _, cells = _nb_load(_resolve(notebook_path))
    rows = [{"index": i, "id": str(c.get("id", "")), "cell_type": str(c.get("cell_type", "")),
             "source": _nb_lines(c.get("source", []), 1, None, line_limit=500, max_lines=limit)}
            for i, c in enumerate(cells)]
    return _nb_fmt(rows)


@tool(description="Read one notebook cell by id, optionally only some of its lines.", category="notebook")
def read_cell(notebook_path: str, cell_id: str, start_line: int = 1, end_line: Optional[int] = None) -> str:
    _, cells = _nb_load(_resolve(notebook_path))
    cell = _nb_cell(cells, cell_id).copy()
    cell["source"] = _nb_lines(cell.get("source", []), start_line, end_line)
    return _nb_fmt(cell)


@tool(description="Delete a notebook cell by id.", category="notebook")
def delete_cell(notebook_path: str, cell_id: str) -> str:
    p = _resolve(notebook_path)
    nb, cells = _nb_load(p)
    for i, c in enumerate(cells):
        if c.get("id") == cell_id:
            del cells[i]
            _nb_save(p, nb)
            return "Cell deleted successfully."
    return "Cell could not be deleted: cell not found."


@tool(description="Replace text inside one notebook cell (every occurrence of old_line is replaced).", category="notebook")
def patch_cell(notebook_path: str, cell_id: str, old_line: str, new_line: str) -> str:
    p = _resolve(notebook_path)
    nb, cells = _nb_load(p)
    cell = _nb_cell(cells, cell_id)
    src = cell.get("source", [])
    text = "".join(src) if isinstance(src, list) else str(src)
    if old_line not in text:
        return "Error: old_line not found in that cell. Nothing was changed."
    cell["source"] = text.replace(old_line, new_line).splitlines(keepends=True)
    _nb_save(p, nb)
    return _nb_fmt(cell)

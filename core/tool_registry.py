"""Unified tool registry for Infinity.

One place that owns every tool the agent can call (local Python tools, plugin
tools and MCP tools):

  * ``@tool`` decorator - JSON schema is generated from type hints + docstring.
  * Auto-discovery of tool modules (``tools/`` package and an optional ``plugins/`` folder).
  * ``execute(name, arguments)`` - validates with Pydantic and ALWAYS returns a
    string (errors included), so the agent loop never crashes on a bad tool call.
  * Output is the standard OpenAI/Ollama format:
        {"type": "function", "function": {"name", "description", "parameters"}}

Free stack only: Python stdlib + pydantic.

Both call styles work, so old modules keep working during migration:

    @tool(name="read_file", description="Read a text file.", category="files")
    def read_file(path: str, max_chars: int = 10000) -> str: ...

    @tool("Read a text file.", {"path": {"type": "string"}}, ["path"])   # legacy
    def read_file(path, max_chars=10000): ...
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import copy
import difflib
import fnmatch
import importlib
import importlib.util
import inspect
import json
import logging
import os
import pkgutil
import re
import sys
import threading
import typing
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from pydantic import ConfigDict, Field, ValidationError, create_model

__all__ = [
    "ToolSpec", "ToolRegistry", "registry", "tool", "STATE", "TOOLS",
    "get_schemas", "get_all_schemas", "execute", "run_tool", "discover",
    "simplify_schema", "validate_schema",
]

logging.getLogger("infinity.tools").addHandler(logging.NullHandler())

# Shared scratchpad (abort flag, per-run state...). `tools.STATE` re-exports this same dict.
STATE: dict = {}

_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_JSON_TYPES = {str: "string", int: "integer", float: "number", bool: "boolean", list: "array", dict: "object"}

# Argument names LLMs commonly mix up -> canonical parameter (same rules the agent used before).
DEFAULT_ARG_ALIASES: dict[str, tuple[str, ...]] = {
    "dest_folder": ("destination", "dest", "target", "to", "new_path"),
    "source": ("src", "path", "file", "from_path"),
    "path": ("source", "src", "file", "old_name", "old_path", "folder", "directory"),
    "new_name": ("target", "dest", "destination", "to", "new_path", "name"),
    # names used by the old functions/ layer (camelCase is also matched automatically)
    "start": ("start_line", "startLine", "line_start"),
    "end": ("end_line", "endLine", "line_end"),
    "old_text": ("old_string", "oldString", "old", "search"),
    "new_text": ("new_string", "newString", "new", "replace"),
    "name": ("query", "pattern", "filename", "file_name"),
    "root": ("path", "directory", "folder", "dir"),
    "parent": ("path", "dirPath", "dir_path", "directory", "folder", "dir"),
    "seconds": ("interval", "duration", "secs"),
    "max_chars": ("max_characters", "maxChars", "limit_chars"),
}
DEFAULT_ARG_ALIASES["path"] = DEFAULT_ARG_ALIASES["path"] + ("filePath", "file_path", "dirPath", "dir_path", "scriptPath")


def _log(msg: str, level: str = "INFO") -> None:
    try:
        from core.logger import log
        log(msg, level=level)
    except Exception:
        pass
    logging.getLogger("infinity.tools").log({"DEBUG": 10, "WARN": 30, "ERROR": 40}.get(level, 20), msg)


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(s).lower())


# --------------------------------------------------------------------------- #
# Schema generation
# --------------------------------------------------------------------------- #
def simplify_schema(node: Any, defs: Optional[dict] = None, _seen: tuple = ()) -> Any:
    """Inline $ref/$defs, drop titles, collapse Optional[X] -> X. Keeps schemas small for local models."""
    if isinstance(node, list):
        return [simplify_schema(n, defs, _seen) for n in node]
    if not isinstance(node, dict):
        return node
    if defs is None:
        defs = node.get("$defs") or node.get("definitions") or {}

    if "$ref" in node:
        ref = str(node["$ref"]).split("/")[-1]
        target = defs.get(ref)
        if target is None or ref in _seen:
            return {"type": "object"}
        extra = {k: v for k, v in node.items() if k != "$ref"}
        merged = simplify_schema(target, defs, _seen + (ref,))
        return {**merged, **simplify_schema(extra, defs, _seen)}

    for key in ("anyOf", "oneOf"):
        if key in node:
            opts = [simplify_schema(o, defs, _seen) for o in node[key]]
            non_null = [o for o in opts if o.get("type") != "null"]
            rest = simplify_schema({k: v for k, v in node.items() if k != key}, defs, _seen)
            if len(non_null) == 1:
                return {**non_null[0], **rest}
            return {**rest, key: non_null or opts}

    out: dict = {}
    for k, v in node.items():
        if k in ("title", "$schema", "$defs", "definitions", "$id"):
            continue
        if k == "default" and v is None:
            continue
        if k == "additionalProperties" and v is True:
            continue
        out[k] = simplify_schema(v, defs, _seen) if isinstance(v, (dict, list)) else v
    # property maps hold arbitrary keys (e.g. a parameter literally called "title") - re-walk them
    if isinstance(node.get("properties"), dict):
        out["properties"] = {pk: simplify_schema(pv, defs, _seen) for pk, pv in node["properties"].items()}
    return out


def parse_docstring(doc: Optional[str]) -> tuple[str, dict[str, str]]:
    """Return (first paragraph, {param: description}) from a Google/Sphinx style docstring."""
    doc = inspect.cleandoc(doc or "")
    if not doc:
        return "", {}
    summary: list[str] = []
    params: dict[str, str] = {}
    section, cur, summary_done = None, None, False
    for line in doc.splitlines():
        s = line.strip()
        if re.match(r"^(Args|Arguments|Parameters|Params)\s*:\s*$", s, re.I):
            section, cur, summary_done = "args", None, True
            continue
        if re.match(r"^(Returns?|Raises?|Yields?|Examples?|Notes?)\s*:\s*$", s, re.I):
            section, cur, summary_done = "other", None, True
            continue
        sm = re.match(r"^:param\s+(?:[\w\[\], ]+\s+)?(\w+)\s*:\s*(.*)$", s)
        if sm:
            cur = sm.group(1)
            params[cur] = sm.group(2)
            summary_done = True
            continue
        if section == "args":
            am = re.match(r"^\*{0,2}(\w+)\s*(?:\([^)]*\))?\s*:\s*(.*)$", s)
            if am:
                cur = am.group(1)
                params[cur] = am.group(2)
            elif s and cur:
                params[cur] += " " + s
        elif section is None and not summary_done:
            if s:
                summary.append(s)
            elif summary:
                summary_done = True
    return " ".join(summary), {k: v.strip() for k, v in params.items()}


def _unpack_annotated(ann: Any) -> tuple[Any, Optional[str]]:
    if typing.get_origin(ann) is typing.Annotated:
        base, *meta = typing.get_args(ann)
        desc = next((m for m in meta if isinstance(m, str)), None)
        rest = [m for m in meta if not isinstance(m, str)]
        if rest:
            base = typing.Annotated[(base, *rest)]
        return base, desc
    return ann, None


def _signature_info(func: Callable) -> tuple[frozenset, bool]:
    names, kw = set(), False
    try:
        for p in inspect.signature(func).parameters.values():
            if p.kind is p.VAR_KEYWORD:
                kw = True
            elif p.kind is not p.VAR_POSITIONAL:
                names.add(p.name)
    except (TypeError, ValueError):
        kw = True
    return frozenset(names), kw


def build_parameters(func: Callable, tool_name: str, param_docs: Optional[dict] = None):
    """Build (json_schema_parameters, pydantic_model_or_None) from a function's signature."""
    param_docs = param_docs or {}
    target = inspect.unwrap(func)
    sig = inspect.signature(target)
    try:
        hints = typing.get_type_hints(target, include_extras=True)
    except Exception:
        hints = dict(getattr(target, "__annotations__", {}) or {})
    empty = inspect.Parameter.empty

    fields: dict[str, Any] = {}
    plain: dict[str, tuple[Any, Any, Optional[str]]] = {}
    for p in sig.parameters.values():
        if p.kind in (p.VAR_KEYWORD, p.VAR_POSITIONAL) or p.name in ("self", "cls") or p.name.startswith("_"):
            continue
        ann, adesc = _unpack_annotated(hints.get(p.name, empty))
        if ann is empty or ann is typing.Any:
            ann = type(p.default) if p.default not in (empty, None) and type(p.default) in _JSON_TYPES else str
        if p.default is None and typing.get_origin(ann) is not typing.Union:
            ann = typing.Optional[ann]
        desc = adesc or param_docs.get(p.name)
        default = ... if p.default is empty else p.default
        fields[p.name] = (ann, Field(default, description=desc) if desc else default)
        plain[p.name] = (ann, p.default, desc)

    try:
        model = create_model(
            f"{re.sub(r'[^0-9A-Za-z_]', '_', tool_name)}_args",
            __config__=ConfigDict(extra="ignore", protected_namespaces=(), arbitrary_types_allowed=True,
                                  coerce_numbers_to_str=True),
            **fields,
        )
        raw = simplify_schema(model.model_json_schema())
        params: dict = {"type": "object", "properties": raw.get("properties", {}),
                        "required": list(raw.get("required", []))}
        return params, model
    except Exception as e:  # unusual annotation: fall back to a loose schema, skip strict validation
        _log(f"schema fallback for tool '{tool_name}': {type(e).__name__}: {e}", "WARN")
        props, req = {}, []
        for pname, (ann, default, desc) in plain.items():
            base = typing.get_origin(ann) or ann
            if base is typing.Union:
                args = [a for a in typing.get_args(ann) if a is not type(None)]
                base = typing.get_origin(args[0]) or args[0] if args else str
            prop = {"type": _JSON_TYPES.get(base, "string")}
            if desc:
                prop["description"] = desc
            props[pname] = prop
            if default is empty:
                req.append(pname)
        params = {"type": "object", "properties": props, "required": req}
        return params, None


def validate_schema(schema: dict) -> list[str]:
    """Structural sanity check of one OpenAI-style tool schema. Returns a list of problems."""
    problems: list[str] = []
    fn = schema.get("function") if isinstance(schema, dict) else None
    if not isinstance(fn, dict) or schema.get("type") != "function":
        return ["not a {'type': 'function', 'function': {...}} object"]
    name = fn.get("name", "")
    if not isinstance(name, str) or not _NAME_RE.match(name):
        problems.append(f"invalid name {name!r} (allowed: letters, digits, _ -, max 64 chars)")
    if not isinstance(fn.get("description"), str) or not fn["description"].strip():
        problems.append("missing description")
    params = fn.get("parameters")
    if not isinstance(params, dict) or params.get("type") != "object":
        return problems + ["parameters must be an object schema"]
    props = params.get("properties", {})
    if not isinstance(props, dict):
        return problems + ["properties must be an object"]
    for r in params.get("required", []):
        if r not in props:
            problems.append(f"required '{r}' not in properties")
    for pname, p in props.items():
        if not isinstance(p, dict) or not any(k in p for k in ("type", "anyOf", "oneOf", "enum", "$ref")):
            problems.append(f"property '{pname}' has no type")
    try:
        json.dumps(schema)
    except Exception as e:
        problems.append(f"not JSON serialisable: {e}")
    return problems


# --------------------------------------------------------------------------- #
# Spec + registry
# --------------------------------------------------------------------------- #
@dataclass
class ToolSpec:
    name: str
    description: str
    func: Callable
    parameters: dict
    category: str = "general"
    requires_confirmation: bool = False
    model: Any = None                      # pydantic model used for validation (auto-generated tools)
    params: frozenset = frozenset()        # accepted argument names
    strip_unknown: bool = True             # drop arguments the function does not accept
    aliases: tuple = ()
    source: str = "local"                  # "local", "plugin:<file>", "mcp:<server>"
    enabled: bool = True
    hidden: bool = False                   # callable, but not advertised to the LLM (compat adapters)

    def schema(self, strict: bool = False) -> dict:
        params = copy.deepcopy(self.parameters)
        if strict:
            params["additionalProperties"] = False
        return {"type": "function",
                "function": {"name": self.name, "description": self.description, "parameters": params}}

    def usage(self) -> str:
        props = self.parameters.get("properties", {})
        req = set(self.parameters.get("required", []))
        bits = [f"{n}{'' if n in req else '?'}: {p.get('type', 'any')}" for n, p in props.items()]
        return f"{self.name}({', '.join(bits)})"


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}
        self._aliases: dict[str, str] = {}
        self._lock = threading.RLock()
        self._ready_lock = threading.RLock()
        self._hooks: list[Callable[["ToolRegistry"], None]] = []
        self._ready = False
        self._in_hooks = False
        self.duplicates: list[tuple[str, str, str]] = []   # (name, kept_from, rejected_from)
        self.load_errors: dict[str, str] = {}
        self.confirm_handler: Optional[Callable[[str], bool]] = None
        self.arg_aliases = dict(DEFAULT_ARG_ALIASES)

    # ---- registration ---------------------------------------------------- #
    def tool(self, description: Any = None, parameters: Optional[dict] = None, required: Optional[list] = None,
             *, name: Optional[str] = None, category: Optional[str] = None,
             requires_confirmation: bool = False, aliases: Iterable[str] = (), override: bool = False,
             hidden: bool = False):
        """Decorator. Works as @tool, @tool("desc"), @tool(name=..., description=...) or legacy @tool("desc", props, req)."""
        if callable(description) and parameters is None and required is None:   # bare @tool
            return self._register_func(description, None, None, None, name, category,
                                       requires_confirmation, aliases, override, hidden)

        def wrapper(func: Callable) -> Callable:
            return self._register_func(func, description, parameters, required, name, category,
                                       requires_confirmation, aliases, override, hidden)
        return wrapper

    def _register_func(self, func, description, parameters, required, name, category,
                       requires_confirmation, aliases, override, hidden=False):
        tname = name or func.__name__
        doc_summary, doc_params = parse_docstring(func.__doc__)
        desc = (description or doc_summary or tname.replace("_", " ")).strip()
        names, kw = _signature_info(func)
        model = None
        if parameters is not None or required is not None:     # legacy explicit schema
            if isinstance(parameters, dict) and parameters.get("type") == "object" and "properties" in parameters:
                params = copy.deepcopy(parameters)
                if required is not None:
                    params["required"] = list(required)
            else:
                params = {"type": "object", "properties": copy.deepcopy(parameters or {}),
                          "required": list(required or [])}      # same shape the old decorator produced
        else:
            params, model = build_parameters(func, tname, doc_params)
        cat = category or (getattr(func, "__module__", "") or "general").split(".")[-1]
        spec = ToolSpec(name=tname, description=desc, func=func, parameters=params, category=cat,
                        requires_confirmation=requires_confirmation, model=model, params=names,
                        strip_unknown=not kw, aliases=tuple(aliases), hidden=hidden,
                        source=f"local:{getattr(func, '__module__', '?')}")
        self.register(spec, override=override)
        try:
            func.__tool__ = spec
        except Exception:
            pass
        return func

    def register(self, spec: ToolSpec, override: bool = False) -> ToolSpec:
        """Add a ToolSpec. A second tool with an existing name is rejected (logged in .duplicates) unless override=True."""
        if not _NAME_RE.match(spec.name):
            _log(f"tool name {spec.name!r} is not OpenAI-compatible (letters/digits/_/-, max 64)", "WARN")
        with self._lock:
            old = self._tools.get(spec.name)
            if old is not None and not override:
                same = (getattr(old.func, "__module__", None), getattr(old.func, "__qualname__", None)) == \
                       (getattr(spec.func, "__module__", None), getattr(spec.func, "__qualname__", None))
                if not same:
                    self.duplicates.append((spec.name, old.source, spec.source))
                    _log(f"duplicate tool '{spec.name}': keeping {old.source}, ignoring {spec.source}", "WARN")
                    return old
            self._tools[spec.name] = spec
            for a in spec.aliases:
                self.add_alias(a, spec.name)
        return spec

    def add_alias(self, alias: str, target: str) -> None:
        with self._lock:
            if alias in self._tools:
                self.duplicates.append((alias, self._tools[alias].source, f"alias->{target}"))
                _log(f"alias '{alias}' clashes with a real tool name; ignored", "WARN")
                return
            self._aliases[alias] = target

    def unregister_source(self, prefix: str) -> int:
        """Remove every tool whose source starts with prefix (e.g. 'mcp:github')."""
        with self._lock:
            gone = [n for n, s in self._tools.items() if s.source.startswith(prefix)]
            for n in gone:
                del self._tools[n]
            self._aliases = {a: t for a, t in self._aliases.items() if t in self._tools}
            return len(gone)

    # ---- lookup ---------------------------------------------------------- #
    def resolve(self, name: str) -> Optional[ToolSpec]:
        if not isinstance(name, str):
            return None
        with self._lock:
            spec = self._tools.get(name)
            if spec is None and name in self._aliases:
                spec = self._tools.get(self._aliases[name])
            if spec is None:                       # tolerate case / dash / underscore slips from small models
                key = _norm(name)
                for n, s in self._tools.items():
                    if _norm(n) == key:
                        return s
                for a, t in self._aliases.items():
                    if _norm(a) == key and t in self._tools:
                        return self._tools[t]
            return spec

    def names(self, category: Optional[str] = None, include_hidden: bool = False) -> list[str]:
        with self._lock:
            return [n for n, s in self._tools.items()
                    if (category is None or s.category == category) and (include_hidden or not s.hidden)]

    def categories(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        with self._lock:
            for n, s in self._tools.items():
                if not s.hidden:
                    out.setdefault(s.category, []).append(n)
        return out

    def __contains__(self, name: str) -> bool:
        return self.resolve(name) is not None

    def __len__(self) -> int:
        return len(self._tools)

    # ---- enable / disable ------------------------------------------------ #
    def set_enabled(self, targets: Iterable[str], enabled: bool) -> None:
        """Enable/disable tools by name, category or glob (e.g. 'gmail', 'mcp_*')."""
        with self._lock:
            for t in targets:
                for n, s in self._tools.items():
                    if t == n or t == s.category or fnmatch.fnmatch(n, t):
                        s.enabled = enabled

    def disable(self, *targets: str) -> None:
        self.set_enabled(targets, False)

    def enable(self, *targets: str) -> None:
        self.set_enabled(targets, True)

    def apply_config(self, cfg: Optional[dict]) -> None:
        """cfg keys: disabled_tools, disabled_categories (lists)."""
        cfg = cfg or {}
        self.disable(*cfg.get("disabled_tools", []), *cfg.get("disabled_categories", []))

    # ---- schemas --------------------------------------------------------- #
    def get_schemas(self, names: Optional[Iterable[str]] = None, categories: Optional[Iterable[str]] = None,
                    exclude: Optional[Iterable[str]] = None, include_mcp: bool = True,
                    include_disabled: bool = False, strict: bool = False) -> list[dict]:
        """OpenAI/Ollama tool schemas. `names` keeps your order and accepts globs ('mcp_github_*')."""
        self.ensure_ready()
        with self._lock:
            specs = list(self._tools.values())
        if names is not None:
            picked: list[ToolSpec] = []
            for n in names:
                if any(ch in n for ch in "*?["):
                    picked += [s for s in specs if fnmatch.fnmatch(s.name, n)]
                else:
                    s = self.resolve(n)
                    if s is not None:
                        picked.append(s)
                    else:
                        _log(f"get_schemas: unknown tool '{n}' skipped", "DEBUG")
            seen: set[str] = set()
            specs = [s for s in picked if not (s.name in seen or seen.add(s.name))]
        cats = set(categories) if categories else None
        excl = list(exclude or [])
        out = []
        for s in specs:
            if not (s.enabled or include_disabled):
                continue
            if s.hidden and names is None:
                continue
            if cats and s.category not in cats and s.source not in cats:
                continue
            if not include_mcp and s.source.startswith("mcp:"):
                continue
            if any(s.name == e or s.category == e or fnmatch.fnmatch(s.name, e) for e in excl):
                continue
            out.append(s.schema(strict))
        return out

    def get_all_schemas(self, **kw) -> list[dict]:
        return self.get_schemas(**kw)

    def export_schemas(self, path: Optional[str] = None, **filters) -> list[dict]:
        """Debug snapshot of the generated schemas (optionally written to a JSON file)."""
        schemas = self.get_schemas(**filters)
        if path:
            Path(path).write_text(json.dumps(schemas, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
        return schemas

    def validate_all(self) -> dict[str, list[str]]:
        """{tool_name: [problems]} for every tool with a problem; empty dict == all good."""
        self.ensure_ready()
        with self._lock:
            specs = list(self._tools.values())
        return {s.name: p for s in specs if (p := validate_schema(s.schema()))}

    # ---- lifecycle hooks (MCP uses this for lazy start) ------------------- #
    def add_startup_hook(self, fn: Callable[["ToolRegistry"], None]) -> None:
        self._hooks.append(fn)

    def ensure_ready(self) -> None:
        if self._ready:
            return
        with self._ready_lock:
            if self._ready or self._in_hooks:
                return
            self._in_hooks = True
            try:
                for hook in list(self._hooks):
                    try:
                        hook(self)
                    except Exception as e:
                        _log(f"startup hook failed: {type(e).__name__}: {e}", "WARN")
            finally:
                self._in_hooks = False
                self._ready = True

    def refresh(self) -> None:
        """Re-run the startup hooks (e.g. after editing mcp_servers.json)."""
        with self._ready_lock:
            self._ready = False
        self.ensure_ready()

    # ---- discovery ------------------------------------------------------- #
    def discover(self, package: str = "tools", extra_paths: Iterable[str] = (), reload: bool = False) -> list[str]:
        """Import every module of `package` plus any *.py in extra_paths (plugin folders). One bad module never stops the rest."""
        loaded: list[str] = []
        try:
            pkg = importlib.import_module(package)
            for mod in pkgutil.iter_modules(getattr(pkg, "__path__", [])):
                if mod.name.startswith("_"):
                    continue
                full = f"{package}.{mod.name}"
                try:
                    if reload and full in sys.modules:
                        importlib.reload(sys.modules[full])
                    else:
                        importlib.import_module(full)
                    loaded.append(full)
                except Exception as e:
                    self.load_errors[full] = f"{type(e).__name__}: {e}"
                    _log(f"tool module '{full}' failed to load: {e}", "WARN")
        except Exception as e:
            self.load_errors[package] = f"{type(e).__name__}: {e}"
            _log(f"tool package '{package}' failed to load: {e}", "WARN")
        for folder in extra_paths:
            p = Path(folder)
            if not p.is_dir():
                continue
            for f in sorted(p.glob("*.py")):
                if f.name.startswith("_"):
                    continue
                modname = f"infinity_plugin_{f.stem}"
                try:
                    spec = importlib.util.spec_from_file_location(modname, f)
                    module = importlib.util.module_from_spec(spec)
                    sys.modules[modname] = module
                    spec.loader.exec_module(module)
                    loaded.append(modname)
                except Exception as e:
                    sys.modules.pop(modname, None)
                    self.load_errors[str(f)] = f"{type(e).__name__}: {e}"
                    _log(f"plugin '{f.name}' failed to load: {e}", "WARN")
        return loaded

    # ---- execution ------------------------------------------------------- #
    def execute(self, tool_name: str, arguments: Any = None) -> str:
        """Run a tool. Always returns a string; never raises."""
        try:
            self.ensure_ready()
            spec = self.resolve(tool_name)
            if spec is None:
                return self._unknown(tool_name)
            if not spec.enabled:
                return f"Error: tool '{spec.name}' is disabled."
            args = self._as_dict(arguments)
            if isinstance(args, str):
                return f"Error: {args}"
            args = self._normalize_args(spec, args)
            args, err = self._validate(spec, args)
            if err:
                return err
            if spec.requires_confirmation and not self._confirm(spec, args):
                return f"Cancelled: the user declined to run '{spec.name}'."
            result = spec.func(**args)
            if inspect.isawaitable(result):
                result = _run_coro(result)
            return _to_text(result)
        except Exception as e:
            return f"Error running {tool_name}: {type(e).__name__}: {e}"

    def _unknown(self, name: Any) -> str:
        with self._lock:
            pool = list(self._tools) + list(self._aliases)
        close = difflib.get_close_matches(str(name), pool, n=3, cutoff=0.6)
        return f"Error: unknown tool '{name}'." + (f" Did you mean: {', '.join(close)}?" if close else "")

    @staticmethod
    def _as_dict(arguments: Any):
        if arguments is None or arguments == "":
            return {}
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments)
            except Exception:
                return "arguments must be a JSON object"
        return arguments if isinstance(arguments, dict) else "arguments must be a JSON object"

    def normalize_args(self, name: str, args: Any) -> dict:
        """Map aliases / camelCase and drop unknown keys, exactly as execute() does."""
        spec = self.resolve(name)
        args = self._as_dict(args)
        if spec is None or isinstance(args, str):
            return args if isinstance(args, dict) else {}
        return self._normalize_args(spec, args)

    def _normalize_args(self, spec: ToolSpec, args: dict) -> dict:
        params = spec.params
        out = {k: v for k, v in args.items() if k in params}
        left = {k: v for k, v in args.items() if k not in params}
        if left:                                             # filePath / file-path / FILEPATH -> file_path
            lookup = {_norm(p): p for p in params}
            for k in list(left):
                p = lookup.get(_norm(k))
                if p and p not in out:
                    out[p] = left.pop(k)
        for canon, alts in self.arg_aliases.items():         # destination -> dest_folder, ...
            if canon in params and canon not in out:
                for a in alts:
                    if a in left and a not in params:
                        out[canon] = left.pop(a)
                        break
        if not spec.strip_unknown:
            out.update(left)
        return out

    def _validate(self, spec: ToolSpec, args: dict):
        props = spec.parameters.get("properties", {})
        for k, v in list(args.items()):                      # '["a","b"]' string -> list, '{"x":1}' -> dict
            t = props.get(k, {}).get("type")
            if t in ("array", "object") and isinstance(v, str):
                try:
                    parsed = json.loads(v)
                    if isinstance(parsed, list if t == "array" else dict):
                        args[k] = parsed
                except Exception:
                    pass
        if spec.model is not None:
            try:
                m = spec.model.model_validate(args)
            except ValidationError as e:
                issues = "; ".join(f"{'.'.join(str(x) for x in er['loc']) or 'arguments'}: {er['msg']}"
                                   for er in e.errors()[:4])
                return args, f"Error: invalid arguments for '{spec.name}' - {issues}. Usage: {spec.usage()}"
            return {k: getattr(m, k) for k in m.model_fields_set}, None
        return self._lite_validate(spec, args, props)

    @staticmethod
    def _lite_validate(spec: ToolSpec, args: dict, props: dict):
        missing = [r for r in spec.parameters.get("required", []) if r not in args or args[r] is None]
        if missing:
            return args, f"Error: missing required argument(s) {', '.join(missing)} for '{spec.name}'. Usage: {spec.usage()}"
        for k, v in list(args.items()):
            p = props.get(k)
            if not isinstance(p, dict) or v is None:
                continue
            t = p.get("type")
            try:
                if t == "integer" and isinstance(v, (str, float)) and not isinstance(v, bool):
                    args[k] = int(float(v))
                elif t == "number" and isinstance(v, str):
                    args[k] = float(v)
                elif t == "boolean" and isinstance(v, str):
                    low = v.strip().lower()
                    if low in ("true", "1", "yes"):
                        args[k] = True
                    elif low in ("false", "0", "no"):
                        args[k] = False
                elif t == "string" and isinstance(v, (int, float)) and not isinstance(v, bool):
                    args[k] = str(v)
            except (ValueError, TypeError):
                return args, f"Error: argument '{k}' for '{spec.name}' must be {t}, got {v!r}."
            if "enum" in p and args[k] not in p["enum"]:
                return args, f"Error: argument '{k}' for '{spec.name}' must be one of {p['enum']}."
        return args, None

    def _confirm(self, spec: ToolSpec, args: dict) -> bool:
        handler = self.confirm_handler
        if handler is None:
            try:
                from tools.control import confirm_action as handler   # GUI-aware confirm dialog
            except Exception:
                return False
        shown = json.dumps(args, default=str, ensure_ascii=False)
        return bool(handler(f"Allow '{spec.name}' to run with {shown[:300]}?"))


# --------------------------------------------------------------------------- #
def _run_coro(coro):
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with concurrent.futures.ThreadPoolExecutor(1) as ex:   # already inside a loop: use a worker thread
        return ex.submit(asyncio.run, coro).result()


def _to_text(result: Any) -> str:
    if result is None:
        return "Done."
    if isinstance(result, str):
        return result
    if isinstance(result, (dict, list, tuple)):
        try:
            return json.dumps(result, ensure_ascii=False, default=str)
        except Exception:
            pass
    return str(result)


class _LegacyToolsView(Mapping):
    """Read-only dict view so old code like `tools.TOOLS[name]["func"]` / `name in tools.TOOLS` keeps working."""

    def __init__(self, reg: ToolRegistry):
        self._reg = reg

    def __getitem__(self, name):
        spec = self._reg.resolve(name)
        if spec is None:
            raise KeyError(name)
        return {"func": spec.func, "schema": spec.schema()}

    def __iter__(self):
        return iter(self._reg.names())

    def __len__(self):
        return len(self._reg)

    def __contains__(self, name):
        return self._reg.resolve(name) is not None


# Default process-wide registry + convenience functions ----------------------
registry = ToolRegistry()
tool = registry.tool
TOOLS = _LegacyToolsView(registry)


def get_schemas(names=None, **kw):
    return registry.get_schemas(names, **kw)


def get_all_schemas(**kw):
    return registry.get_schemas(**kw)


def execute(tool_name, arguments=None):
    return registry.execute(tool_name, arguments)


run_tool = execute


def discover(package="tools", extra_paths=(), reload=False):
    return registry.discover(package, extra_paths, reload)


# --------------------------------------------------------------------------- #
# CLI:  python -m core.tool_registry --list | --check | --export schemas.json
# --------------------------------------------------------------------------- #
def _cli(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="python -m core.tool_registry", description="Inspect Infinity's tool registry")
    ap.add_argument("--package", default="tools", help="tool package to discover (default: tools)")
    ap.add_argument("--plugins", default=None, help="extra folder of plugin .py files")
    ap.add_argument("--list", action="store_true", help="list tools by category")
    ap.add_argument("--check", action="store_true", help="validate every schema; exit 1 on problems/duplicates")
    ap.add_argument("--export", metavar="FILE", help="write all schemas to a JSON file")
    ap.add_argument("--category", action="append", help="filter (repeatable)")
    ap.add_argument("--no-mcp", action="store_true", help="skip MCP servers")
    ap.add_argument("--strict", action="store_true", help='add "additionalProperties": false')
    a = ap.parse_args(argv)

    if a.no_mcp:
        os.environ["INFINITY_NO_MCP"] = "1"
    reg = registry
    if a.package == "tools":
        importlib.import_module("tools")
        if a.plugins:
            reg.discover(a.package, [a.plugins])
    else:
        reg.discover(a.package, [a.plugins] if a.plugins else [])
        if not a.no_mcp:
            try:
                from core import mcp_client
                mcp_client.install(reg, lazy=True)
            except Exception as e:
                print(f"[mcp] not loaded: {e}")
    reg.ensure_ready()

    rc = 0
    if a.list or not (a.check or a.export):
        for cat, names in sorted(reg.categories().items()):
            print(f"[{cat}] ({len(names)})")
            for n in names:
                print(f"   {reg.resolve(n).usage()}")
    if a.export:
        schemas = reg.export_schemas(a.export, categories=a.category, strict=a.strict)
        print(f"wrote {len(schemas)} schemas -> {a.export}")
    if a.check:
        bad = reg.validate_all()
        for n, probs in bad.items():
            print(f"BAD  {n}: {'; '.join(probs)}")
        for d in reg.duplicates:
            print(f"DUP  {d[0]}: kept {d[1]}, rejected {d[2]}")
        for m, err in reg.load_errors.items():
            print(f"LOAD {m}: {err}")
        print(f"{len(reg)} tools, {len(bad)} invalid, {len(reg.duplicates)} duplicates, {len(reg.load_errors)} load errors")
        rc = 1 if (bad or reg.duplicates) else 0
    return rc


if __name__ == "__main__":
    # Re-enter via the real module name so tools register into the SAME registry instance.
    from core.tool_registry import _cli as _real_cli
    raise SystemExit(_real_cli())

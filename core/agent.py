# core/agent.py
import json
import re
import config
from core import memory
from core.history import ChatHistoryManager
from core.llm import LLM, message_to_dict
from core.skill import run_skill
from core.tool_router import select_schemas
from core.tokenizer import count_tokens
import skills
import tools

_ACTION_CLAIM_RE = re.compile(
    r"(✔|copied\s+file|renamed\s*:|created\s+file|created\s+folder|deleted\s+|"
    r"copy\s+and\s+rename\s+completed|screenshot\s+saved|updated\s+content|"
    r"clicked\s+|focused\s+window|snapped\s+|terminated\s+process|copied\s+to\s+clipboard|reminder\s+(?:is\s+)?set|folder\s+watcher\s+active|scheduled\s+task|now\s+set\s+up\s+to\s+automatically|now\s+watching\s+)",
    re.IGNORECASE,
)

_ACTION_REQUEST_RE = re.compile(
    r"\b(copy|rename|move|delete|remove|create|write|patch|find|solve|screenshot|screen\s*shot|"
    r"mouse\s+cursor|mouse\s+position|cursor\s+position|pointer\s+position|"
    r"coordinates\s+of\s+my\s+mouse|click\s+on|inspect\s+ui|list\s+windows|focus\s+window|"
    r"run\s+powershell|git\s+status|git\s+diff|git\s+log|clipboard|list\s+processes|kill\s+process|snap\s+|remind\s+me|watch\s+\S+|auto[- ]?organi[sz]e|auto[- ]?summari[sz]e|schedule\s+(?:a\s+)?task)\b",
    re.IGNORECASE,
)


def _clean_content(text: str) -> str:
    if not text:
        return ""
    cleaned = re.sub(r"<think>.*?</think>", "", str(text), flags=re.S).strip()
    return cleaned


def _filter_args(name: str, args: dict) -> dict:
    """Argument aliases / camelCase / unknown keys are handled by the tool registry."""
    return tools.normalize_args(name, args)


class Agent:
    def __init__(self, on_event=None, history_path=None, max_history=None):
        self.llm = LLM()
        self.on_event = on_event or (lambda kind, data: None)
        self.history = ChatHistoryManager(
            filepath=history_path,
            max_messages=max_history,
        )
        self.active_toolset = None
        self._last_route_groups: list[str] = []
        self._load_context()

    def _get_system_prompt(self) -> str:
        base_prompt = getattr(config, "SYSTEM_PROMPT", "You are Infinity, an AI assistant.")
        mem = memory.read_memory()
        scratch = memory.read_scratchpad()
        dt = memory.get_datetime_str()

        additions = []
        if mem:
            additions.append(f"## System Memory (User facts):\n{mem}")
        if scratch:
            additions.append(f"## Current Working Scratchpad:\n{scratch}")
        additions.append(f"- Date/Time: {dt}")

        if additions:
            return f"{base_prompt}\n\n" + "\n\n".join(additions)
        return base_prompt

    def _load_context(self):
        self.messages = [
            {"role": "system", "content": self._get_system_prompt()},
            *self.history.get_messages(),
        ]

    def _context_messages(self):
        """Return system prompt + at most the most recent max_messages entries."""
        limit = self.history.max_messages
        tail = self.messages[1:][-limit:] if limit > 0 else []
        return [{"role": "system", "content": self._get_system_prompt()}, *tail]

    def _finalize_turn(self, user_text, answer):
        answer = _clean_content(answer) or "(No response generated)"
        self.history.optimize_history()
        truncated = self.history.append_turn(user_text, answer)
        self.messages = [
            {"role": "system", "content": self._get_system_prompt()},
            *truncated,
        ]
        return answer

    def reset(self):
        self.history.clear(new_session=True)
        self._last_route_groups = []
        self.messages = [{"role": "system", "content": self._get_system_prompt()}]

    def get_token_stats(self) -> str:
        count = count_tokens(self.messages, model=config.MODEL)
        ctx = getattr(config, "CTX_TOKEN", 12288)
        pct = (count / ctx * 100) if ctx else 0
        return f"Tokens: {count}/{ctx} ({pct:.1f}%)"

    def _chat_step(self, messages, active_schemas):
        """Execute one LLM step using true token streaming when enabled."""
        streamed = {"any": False}

        def _on_tok(piece: str):
            streamed["any"] = True
            self.on_event("token", piece)

        response = self.llm.chat_stream(
            messages,
            tools=active_schemas or None,
            on_token=_on_tok,
        )
        return response, streamed["any"]

    def run(self, user_text):
        # Instant 0-LLM bypass for clean single-intent commands.
        try:
            from plugins.quick_actions import try_quick_action
        except ImportError:
            try_quick_action = None

        if try_quick_action is not None:
            try:
                instant_reply = try_quick_action(user_text)
            except Exception:
                instant_reply = None
            if instant_reply and str(instant_reply).strip():
                self.on_event("route", "instant (0-LLM)")
                self.on_event("token", instant_reply)
                return self._finalize_turn(user_text, instant_reply)

        self.messages.append({"role": "user", "content": user_text})

        # Full direct tool & skill pools (pruned dynamically per turn by core/tool_router.py)
        skill_schemas = list(skills.get_schemas())
        control_schemas = tools.get_schemas([
            "update_system_memory",
            "update_scratchpad",
            "ask_user",
            "create_file",
            "write_file",
            "read_file",
            "read_pdf",
            "read_docx",
            "read_image",
            "read_csv",
            "read_json",
            "patch_file",
            "create_folder",
            "list_folder",
            "find_item",
            "path_exists",
            "copy_item",
            "move_item",
            "rename_item",
            "delete_item",
            "list_windows",
            "focus_window",
            "inspect_ui",
            "click_ui",
            "type_ui",
            "read_ui_text",
            "search_shortcut",
            "run_powershell",
            "git_command",
            "get_clipboard",
            "set_clipboard",
            "list_processes",
            "kill_process",
            "snap_window",
            "set_reminder",
            "schedule_task",
            "watch_folder",
            "list_automations",
            "delete_automation",
            "toggle_automation",
            "get_mouse_position",
            "get_screen_size",
            "take_screenshot",
            "get_active_window",
            "describe_screen",
            "read_screen_text",
            "find_text_on_screen",
            "click_text",
            "verify_screen",
            "mouse_move",
            "click",
            "double_click",
            "right_click",
            "scroll",
            "type_text",
            "press_key",
            "hotkey",
            "wait",
            "get_weather",
            "web_search",
            "read_webpage",
            "wiki_summary",
            "get_time",
        ])
        plugin_schemas = tools.get_schemas(categories=["mcp", "plugins"])
        all_schemas = skill_schemas + control_schemas + plugin_schemas

        use_pruning = bool(getattr(config, "TOOL_PRUNING", True))
        if use_pruning:
            schemas, route_groups = select_schemas(
                user_text,
                skill_schemas=skill_schemas,
                tool_schemas=control_schemas,
                plugin_schemas=plugin_schemas,
                prev_groups=self._last_route_groups,
                force_all=False,
            )
            if route_groups:
                self._last_route_groups = list(route_groups)
            self.on_event(
                "route",
                f"{len(schemas)}/{len(all_schemas)} tools ({', '.join(route_groups) if route_groups else 'chat'})",
            )
        else:
            schemas = all_schemas
            route_groups = ["all"]

        tool_outputs = []
        nudged_no_tool = False

        for step in range(1, config.MAX_STEPS + 1):
            response, streamed_any = self._chat_step(self._context_messages(), schemas)
            msg = response.message
            self.messages.append(message_to_dict(msg))

            if not msg.tool_calls:
                content = _clean_content(getattr(msg, "content", "") or "")

                if not tool_outputs and not nudged_no_tool and (
                    _ACTION_CLAIM_RE.search(content) or _ACTION_REQUEST_RE.search(user_text)
                ):
                    nudged_no_tool = True
                    if streamed_any:
                        self.on_event("stream_reset", "")
                    self.messages.pop()
                    if not schemas:
                        schemas = all_schemas
                    self.messages.append({
                        "role": "system",
                        "content": (
                            "You did NOT call any tool yet. Do NOT claim an action was completed "
                            "or guess file/window contents without calling the tool first. Call the appropriate tool "
                            "(e.g. watch_folder, set_reminder, schedule_task, find_item, list_folder, read_file, inspect_ui, click_ui, "
                            "list_windows, copy_item, rename_item, take_screenshot) now."
                        ),
                    })
                    continue

                if not content and tool_outputs:
                    try:
                        synth, _ = self._chat_step(
                            self._context_messages() + [{
                                "role": "user",
                                "content": (
                                    f"Based on the tool results above, fulfill the user's request "
                                    f"completely (if solving an assignment, display the full step-by-step "
                                    f"answer for every question): {user_text}"
                                ),
                            }],
                            None,
                        )
                        content = _clean_content(getattr(synth.message, "content", "") or "")
                    except Exception:
                        content = ""
                    if not content:
                        content = "\n".join(str(o) for o in tool_outputs if str(o).strip())

                if not content:
                    try:
                        retry, _ = self._chat_step(self._context_messages(), None)
                        content = _clean_content(getattr(retry.message, "content", "") or "")
                    except Exception:
                        content = ""

                return self._finalize_turn(user_text, content or "Task completed.")

            if streamed_any:
                self.on_event("stream_reset", "")

            direct_return_candidate = None
            for call in msg.tool_calls:
                name = call.function.name
                args = call.function.arguments or {}
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except Exception:
                        args = {}

                skill = skills.SKILLS.get(name)
                if skill is not None:
                    request = args.get("request", user_text)
                    if len(msg.tool_calls) == 1 and name in ("web_research", "file_manager"):
                        request = user_text
                    self.on_event("skill_start", f"▶ {name}: {request}")
                    result = run_skill(skill, request, self.llm, self.on_event)
                    self.on_event("skill_end", f"■ {name} finished")
                    self.messages.append(
                        {"role": "tool", "tool_name": name, "content": result}
                    )
                    if result and str(result).strip():
                        tool_outputs.append(str(result).strip())
                    if skill.direct_output and len(msg.tool_calls) == 1:
                        if name in ("write_code", "gmail_compose"):
                            direct_return_candidate = result
                        elif name == "web_research" and tools.STATE.get("research"):
                            direct_return_candidate = result
                    continue

                filtered_args = _filter_args(name, args)
                self.on_event("tool_call", f"⚙ {name}({filtered_args})")
                result = tools.run_tool(name, filtered_args)
                self.on_event("tool_result", f"→ {result[:120]}")
                self.messages.append(
                    {"role": "tool", "tool_name": name, "content": result}
                )
                if result and str(result).strip():
                    tool_outputs.append(str(result).strip())

            if direct_return_candidate and str(direct_return_candidate).strip():
                return self._finalize_turn(user_text, direct_return_candidate)

        if tool_outputs:
            try:
                final_resp, _ = self._chat_step(
                    self._context_messages() + [{
                        "role": "user",
                        "content": (
                            f"Using all the information and file contents retrieved above, complete every part "
                            f"of the user's request in full detail: {user_text}"
                        ),
                    }],
                    None,
                )
                final_text = _clean_content(getattr(final_resp.message, "content", "") or "")
                if final_text:
                    return self._finalize_turn(user_text, final_text)
            except Exception:
                pass
            return self._finalize_turn(user_text, "\n".join(tool_outputs))

        return self._finalize_turn(
            user_text, "Stopped: reached the maximum number of steps."
        )
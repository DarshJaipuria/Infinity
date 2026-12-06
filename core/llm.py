"""Ollama inference client with true token streaming, tool-call accumulation,
vision, structured JSON planning, and stateful <think> tag filtering.
"""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Callable, Generator, List, Optional

import ollama
import config


def _ctx() -> int:
    return getattr(config, "NUM_CTX", 12288)


class _ThinkStripper:
    """Stateful streaming filter that strips ``<think>...</think>`` spans cleanly
    even when tags are split across multiple streamed chunks.
    """

    _OPEN = "<think>"
    _CLOSE = "</think>"

    def __init__(self) -> None:
        self._in_think = False
        self._buf = ""

    def feed(self, piece: str) -> str:
        if not piece:
            return ""
        self._buf += piece
        out: list[str] = []

        while self._buf:
            if self._in_think:
                idx = self._buf.find(self._CLOSE)
                if idx != -1:
                    self._buf = self._buf[idx + len(self._CLOSE):]
                    self._in_think = False
                    continue
                keep = self._partial_suffix_len(self._buf, self._CLOSE)
                self._buf = self._buf[-keep:] if keep else ""
                break
            else:
                idx = self._buf.find(self._OPEN)
                if idx != -1:
                    if idx > 0:
                        out.append(self._buf[:idx])
                    self._buf = self._buf[idx + len(self._OPEN):]
                    self._in_think = True
                    continue
                keep = self._partial_suffix_len(self._buf, self._OPEN)
                if keep:
                    if len(self._buf) > keep:
                        out.append(self._buf[:-keep])
                        self._buf = self._buf[-keep:]
                    break
                out.append(self._buf)
                self._buf = ""

        return "".join(out)

    def flush(self) -> str:
        if self._in_think:
            self._buf = ""
            return ""
        rem = self._buf
        self._buf = ""
        return rem

    @staticmethod
    def _partial_suffix_len(text: str, tag: str) -> int:
        max_k = min(len(text), len(tag) - 1)
        for k in range(max_k, 0, -1):
            if text.endswith(tag[:k]):
                return k
        return 0


def _normalize_tool_call(tc: Any) -> SimpleNamespace:
    """Convert an Ollama ToolCall object or dict into a uniform namespace."""
    if isinstance(tc, dict):
        fn = tc.get("function") or {}
        name = fn.get("name", "")
        args = fn.get("arguments", {})
    else:
        fn = getattr(tc, "function", None)
        name = getattr(fn, "name", "") if fn is not None else ""
        args = getattr(fn, "arguments", {}) if fn is not None else {}
    return SimpleNamespace(function=SimpleNamespace(name=name, arguments=args))


def message_to_dict(msg: Any) -> dict[str, Any]:
    """Convert an assistant message object/namespace into a clean JSON-safe dict."""
    if isinstance(msg, dict):
        return dict(msg)
    role = getattr(msg, "role", "assistant") or "assistant"
    content = getattr(msg, "content", "") or ""
    out: dict[str, Any] = {"role": role, "content": content}
    tcs = getattr(msg, "tool_calls", None)
    if tcs:
        serialized = []
        for tc in tcs:
            ntc = _normalize_tool_call(tc)
            serialized.append({
                "function": {
                    "name": ntc.function.name,
                    "arguments": ntc.function.arguments,
                }
            })
        out["tool_calls"] = serialized
    return out


class LLM:
    """Ollama inference client supporting streaming chat, tool calls, vision, and JSON planning."""

    def __init__(self, host: Optional[str] = None, model: Optional[str] = None):
        self.host = host or getattr(config, "OLLAMA_HOST", "http://localhost:11434")
        self.model = model or getattr(config, "MODEL", "qwen3.5:4b")
        self.client = ollama.Client(host=self.host)

    def chat(self, messages: List[dict], tools: Optional[List[dict]] = None, model: Optional[str] = None) -> Any:
        return self.client.chat(
            model=model or self.model,
            messages=messages,
            tools=tools or None,
            think=getattr(config, "THINK", False),
            options={"num_ctx": _ctx(), "num_predict": 4096},
        )

    def chat_stream(
        self,
        messages: List[dict],
        tools: Optional[List[dict]] = None,
        model: Optional[str] = None,
        on_token: Optional[Callable[[str], None]] = None,
        on_thinking: Optional[Callable[[str], None]] = None,
    ) -> Any:
        """Stream a chat turn from Ollama, emitting visible content tokens immediately
        while accumulating any streamed tool_calls.

        Returns an object compatible with ``ollama.ChatResponse`` (has ``.message.content``,
        ``.message.tool_calls``, ``.message.role``, and ``.message.thinking``).
        """
        if not getattr(config, "STREAMING", True):
            resp = self.chat(messages, tools=tools, model=model)
            msg = getattr(resp, "message", None)
            text = getattr(msg, "content", "") if msg else ""
            tcs = getattr(msg, "tool_calls", None) if msg else None
            if on_token and text and not tcs:
                stripper = _ThinkStripper()
                clean = stripper.feed(text) + stripper.flush()
                if clean:
                    on_token(clean)
            return resp

        stream = self.client.chat(
            model=model or self.model,
            messages=messages,
            tools=tools or None,
            think=getattr(config, "THINK", False),
            stream=True,
            options={"num_ctx": _ctx(), "num_predict": 4096},
        )

        stripper = _ThinkStripper()
        visible_parts: list[str] = []
        thinking_parts: list[str] = []
        tool_calls: list[SimpleNamespace] = []

        for chunk in stream:
            msg = getattr(chunk, "message", None)
            if msg is None and isinstance(chunk, dict):
                msg = chunk.get("message")
            if msg is None:
                continue

            t_piece = msg.get("thinking", "") if isinstance(msg, dict) else (getattr(msg, "thinking", "") or "")
            if t_piece:
                thinking_parts.append(t_piece)
                if on_thinking:
                    on_thinking(t_piece)

            tcs = msg.get("tool_calls") if isinstance(msg, dict) else getattr(msg, "tool_calls", None)
            if tcs:
                for tc in tcs:
                    tool_calls.append(_normalize_tool_call(tc))

            c_piece = msg.get("content", "") if isinstance(msg, dict) else (getattr(msg, "content", "") or "")
            if c_piece:
                clean = stripper.feed(c_piece)
                if clean:
                    visible_parts.append(clean)
                    if on_token and not tool_calls:
                        on_token(clean)

        tail = stripper.flush()
        if tail:
            visible_parts.append(tail)
            if on_token and not tool_calls:
                on_token(tail)

        full_content = "".join(visible_parts)
        full_thinking = "".join(thinking_parts)
        msg_ns = SimpleNamespace(
            role="assistant",
            content=full_content,
            thinking=full_thinking,
            tool_calls=tool_calls or None,
        )
        return SimpleNamespace(message=msg_ns)

    def vision(self, prompt: str, image_path: str, model: Optional[str] = None) -> str:
        """Inspect an image using Ollama multimodal capabilities."""
        response = self.client.chat(
            model=model or self.model,
            messages=[{"role": "user", "content": prompt, "images": [image_path]}],
            think=getattr(config, "THINK", False),
            options={"temperature": 0.1, "num_ctx": _ctx(), "num_predict": 2048},
        )
        msg = getattr(response, "message", None)
        content = getattr(msg, "content", "") if msg else ""
        return (content or "").strip()

    def plan_json(
        self,
        system: str,
        user: str,
        schema: Any,
        temperature: float = 0.5,
        model: Optional[str] = None,
    ) -> str:
        """Request structured JSON adhering to given schema."""
        response = self.client.chat(
            model=model or self.model,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            format=schema,
            think=getattr(config, "THINK", False),
            options={"temperature": temperature, "num_ctx": _ctx(), "num_predict": 3500},
        )
        msg = getattr(response, "message", None)
        return getattr(msg, "content", "") or ""

    def stream_text(
        self,
        system: str,
        user: str,
        temperature: float = 0.3,
        model: Optional[str] = None,
        think: bool = False,
        max_tokens: int = 7000,
    ) -> Generator[str, None, None]:
        """Stream response tokens sequentially from Ollama."""
        stream = self.client.chat(
            model=model or self.model,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            think=think,
            stream=True,
            options={"temperature": temperature, "num_ctx": _ctx(), "num_predict": max_tokens},
        )
        for chunk in stream:
            msg = getattr(chunk, "message", None)
            piece = getattr(msg, "content", "") if msg else ""
            if piece:
                yield piece

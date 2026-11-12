"""Split an OpenAI-style message list into text segments and rebuild it after masking.

Everything that can carry content becomes a segment: string contents, text parts, and every
string leaf inside tool-call JSON arguments (parsed, so Arabic written as ``\\uXXXX`` escapes is
seen by the detectors). Rebuilding emits only an allowlisted set of keys, so fields the gateway
does not understand (``name``, ``reasoning_content``, vendor extras) never leave the network.
"""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field
from typing import Any

_ROLES = {"system", "developer", "user", "assistant", "tool"}


class MessageFormatError(ValueError):
    """The request's messages are not valid Chat Completions messages."""


@dataclass
class Segment:
    """One piece of message text to mask: its message index, its place in it (``path``), text and masked form."""

    msg: int
    path: tuple  # ("content",) | ("part", i) | ("args", call_i, *json_path) | ("args_raw", call_i)
    text: str
    masked: str = ""


@dataclass
class SegmentedMessages:
    """Validated messages split for masking: an allowlisted skeleton, its segments and parsed tool arguments."""

    template: list[dict]
    segments: list[Segment]
    has_images: bool = False
    _args: dict[tuple[int, int], Any] = field(default_factory=dict)  # parsed tool args per (msg, call)

    def rebuild(self, texts: list[str]) -> list[dict]:
        """Messages with each segment replaced by ``texts[i]``."""
        out = copy.deepcopy(self.template)
        args = copy.deepcopy(self._args)
        for seg, text in zip(self.segments, texts, strict=True):
            msg = out[seg.msg]
            kind = seg.path[0]
            if kind == "content":
                msg["content"] = text
            elif kind == "part":
                msg["content"][seg.path[1]]["text"] = text
            elif kind == "args" and len(seg.path) == 2:  # the arguments are a bare JSON string
                args[(seg.msg, seg.path[1])] = text
            elif kind == "args":
                _set_path(args[(seg.msg, seg.path[1])], seg.path[2:], text)
            elif kind == "args_raw":
                msg["tool_calls"][seg.path[1]]["function"]["arguments"] = text
        for (mi, ci), parsed in args.items():
            out[mi]["tool_calls"][ci]["function"]["arguments"] = json.dumps(parsed, ensure_ascii=False)
        return out


def segment_messages(messages: list[dict]) -> SegmentedMessages:
    """Validate and split messages. Raises MessageFormatError on malformed input."""
    if not isinstance(messages, list) or not messages:
        raise MessageFormatError("messages must be a non-empty list")
    template: list[dict] = []
    segments: list[Segment] = []
    parsed_args: dict[tuple[int, int], Any] = {}
    has_images = False

    for mi, raw in enumerate(messages):
        if not isinstance(raw, dict) or raw.get("role") not in _ROLES:
            raise MessageFormatError(f"message {mi} has no valid role")
        role = "system" if raw["role"] == "developer" else raw["role"]
        msg: dict = {"role": role}
        msg["content"], images = _content(mi, role, raw.get("content"), segments)
        has_images = has_images or images
        if role == "assistant" and raw.get("tool_calls"):
            msg["tool_calls"] = _tool_calls(mi, raw["tool_calls"], segments, parsed_args)
        if role == "tool":
            if not raw.get("tool_call_id"):
                raise MessageFormatError(f"tool message {mi} has no tool_call_id")
            msg["tool_call_id"] = str(raw["tool_call_id"])
        template.append(msg)

    for seg in segments:
        seg.masked = seg.text
    return SegmentedMessages(template=template, segments=segments, has_images=has_images, _args=parsed_args)


def _content(mi: int, role: str, content: Any, segments: list[Segment]) -> tuple[Any, bool]:
    """A message's content for the template, adding its text to ``segments``; and whether it has
    an image part."""
    if isinstance(content, str):
        segments.append(Segment(mi, ("content",), content))
        return content, False
    if content is None:
        return (None if role == "assistant" else ""), False
    if not isinstance(content, list):
        raise MessageFormatError(f"message {mi} content must be a string, list or null")
    parts, has_images = [], False
    for pi, part in enumerate(content):
        if not isinstance(part, dict):
            raise MessageFormatError(f"message {mi} part {pi} is not an object")
        ptype = part.get("type")
        if ptype in ("text", "input_text"):
            parts.append({"type": "text", "text": str(part.get("text", ""))})
            segments.append(Segment(mi, ("part", len(parts) - 1), parts[-1]["text"]))
        elif ptype in ("image_url", "input_image", "image"):
            has_images = True
            parts.append(copy.deepcopy(part))
        else:
            raise MessageFormatError(f"message {mi} has unsupported content part type {ptype!r}")
    return parts, has_images


def _tool_calls(mi: int, raw_calls: Any, segments: list[Segment], parsed_args: dict) -> list[dict]:
    """An assistant message's tool calls, normalised; their argument strings become segments (or
    one raw segment when the arguments are not JSON)."""
    if not isinstance(raw_calls, list):
        raise MessageFormatError(f"message {mi} tool_calls must be a list")
    calls = []
    for ci, call in enumerate(raw_calls):
        fn = call.get("function") if isinstance(call, dict) else None
        if not isinstance(fn, dict) or not isinstance(fn.get("name"), str) or not fn["name"]:
            raise MessageFormatError(f"message {mi} tool call {ci} has no function name")
        arguments = fn.get("arguments") or "{}"
        calls.append(
            {
                "id": call.get("id", f"call_{mi}_{ci}"),
                "type": "function",
                "function": {"name": fn["name"], "arguments": arguments},
            }
        )
        try:
            parsed = json.loads(arguments)
        except (json.JSONDecodeError, TypeError):
            segments.append(Segment(mi, ("args_raw", ci), str(arguments)))
            continue
        parsed_args[(mi, ci)] = parsed
        for path, leaf in _string_leaves(parsed):
            segments.append(Segment(mi, ("args", ci, *path), leaf))
    return calls


def new_content_start(messages: list[dict]) -> int:
    """Index of the first message after the last assistant message (this turn's new input)."""
    for i in range(len(messages) - 1, -1, -1):
        if messages[i].get("role") == "assistant":
            return i + 1
    return 0


def _string_leaves(node: Any, path: tuple = ()):
    if isinstance(node, str):
        yield path, node
    elif isinstance(node, list):
        for i, x in enumerate(node):
            yield from _string_leaves(x, (*path, i))
    elif isinstance(node, dict):
        for k, v in node.items():
            yield from _string_leaves(v, (*path, k))


def _set_path(node: Any, path: tuple, value: str) -> None:
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value

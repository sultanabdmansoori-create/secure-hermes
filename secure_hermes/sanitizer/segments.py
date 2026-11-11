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
    msg: int
    path: tuple  # ("content",) | ("part", i) | ("args", call_i, *json_path) | ("args_raw", call_i)
    text: str
    masked: str = ""


@dataclass
class SegmentedMessages:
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
        content = raw.get("content")
        if isinstance(content, str):
            msg["content"] = content
            segments.append(Segment(mi, ("content",), content))
        elif isinstance(content, list):
            parts = []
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
            msg["content"] = parts
        elif content is None:
            msg["content"] = None if role == "assistant" else ""
        else:
            raise MessageFormatError(f"message {mi} content must be a string, list or null")

        if role == "assistant" and raw.get("tool_calls"):
            calls = []
            for ci, call in enumerate(raw["tool_calls"]):
                fn = (call or {}).get("function") or {}
                if not fn.get("name"):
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
            msg["tool_calls"] = calls
        if role == "tool":
            if not raw.get("tool_call_id"):
                raise MessageFormatError(f"tool message {mi} has no tool_call_id")
            msg["tool_call_id"] = str(raw["tool_call_id"])
        template.append(msg)

    for seg in segments:
        seg.masked = seg.text
    return SegmentedMessages(template=template, segments=segments, has_images=has_images, _args=parsed_args)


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

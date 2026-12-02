"""Codex citation reminders and one correction in a portable-output home."""

import json
import re
import sys


TOOL = "mcp__codex_apps__search_service__web_run"
REF = r"turn[0-9]+[a-z]+[0-9]+"
WEB_MARKER = re.compile(rf"\uE200cite\uE202{REF}(?:\uE202{REF})*\uE201")
SEARCH_REF = re.compile(rf"【{REF}】")
FENCE = re.compile(r"^[ \t]*(`{3,}|~{3,})(.*)$")
QUOTE = re.compile(r"^(?:[ \t]*>[ \t]?)+")
LIST_MARKER = re.compile(r"^[ \t]*(?:[-+*]|[0-9]{1,9}[.)])[ \t]+")
BACKTICKS = re.compile(r"`+")
MAX_INPUT = 2 * 1024 * 1024
REMINDER = (
    "此备用搜索工具的结果编号只用于工具内部。对外请用当前结果返回的来源标题和可核验出处；"
    "允许链接时用普通 Markdown 链接，不要把结果编号写成原生引用。"
    "交付前使用 $pennix-agent-output-quality 的「输出前检查」复核出处；尚未读取时，按宿主声明入口读取。"
)
CORRECTION = (
    "最后一条回复正文使用了此输出端无法解析的网页引用标记。请保留原结论和限制，"
    "用当前工具实际提供的标题及可核验出处改写；不能核验的出处如实说明，不要猜链接。"
)


def _prose_blocks(markdown):
    block = []
    fence = None
    for line in markdown.splitlines(keepends=True):
        stripped = QUOTE.sub("", line).rstrip("\r\n")
        match = FENCE.match(LIST_MARKER.sub("", stripped) if fence is None else stripped)
        if fence is not None:
            if match and match[1][0] == fence[0] and len(match[1]) >= len(fence) and not match[2].strip():
                fence = None
            continue
        if match and (match[1][0] == "~" or "`" not in match[2]):
            if block:
                yield "".join(block)
                block.clear()
            fence = match[1]
            continue
        if stripped.startswith(("    ", "\t")) or not stripped:
            if block:
                yield "".join(block)
                block.clear()
            continue
        block.append(line)
    if block:
        yield "".join(block)


def _outside_code(markdown):
    for block in _prose_blocks(markdown):
        runs = list(BACKTICKS.finditer(block))
        next_same = {}
        closer = {}
        for index in range(len(runs) - 1, -1, -1):
            length = len(runs[index][0])
            if length in next_same:
                closer[index] = next_same[length]
            next_same[length] = index
        cursor = index = 0
        while index < len(runs):
            opening = runs[index]
            escape_start = opening.start()
            while escape_start and block[escape_start - 1] == "\\":
                escape_start -= 1
            escapes = opening.start() - escape_start
            if escapes % 2 == 0 and index in closer:
                yield block[cursor:opening.start()]
                index = closer[index]
                cursor = runs[index].end()
            index += 1
        yield block[cursor:]


def handle(event, *, portable=False):
    if not isinstance(event, dict):
        return {}
    if event.get("hook_event_name") == "PostToolUse" and event.get("tool_name") == TOOL:
        response = event.get("tool_response")
        content = response.get("content") if isinstance(response, dict) and not response.get("isError") else None
        if isinstance(content, list) and any(
            isinstance(item, dict) and item.get("type") == "text"
            and isinstance(text := item.get("text"), str)
            and SEARCH_REF.search(text) and re.search(r"https?://", text)
            for item in content
        ):
            return {"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": REMINDER}}
    if portable and event.get("hook_event_name") == "Stop" and event.get("stop_hook_active") is False:
        message = event.get("last_assistant_message")
        if isinstance(message, str) and any(WEB_MARKER.search(piece) for piece in _outside_code(message)):
            return {"decision": "block", "reason": CORRECTION}
    return {}


def main():
    raw = sys.stdin.buffer.read(MAX_INPUT + 1)
    try:
        event = json.loads(raw) if len(raw) <= MAX_INPUT else None
    except (ValueError, RecursionError):
        event = None
    print(json.dumps(handle(event, portable=sys.argv[1:] == ["portable"]), ensure_ascii=False))


if __name__ == "__main__":
    main()

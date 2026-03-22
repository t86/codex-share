#!/usr/bin/env python3

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path


CODEX_HOME = Path.home() / ".codex"
SESSIONS_DIR = CODEX_HOME / "sessions"
ARCHIVED_SESSIONS_DIR = CODEX_HOME / "archived_sessions"
GLOBAL_STATE_PATH = CODEX_HOME / ".codex-global-state.json"
BOOTSTRAP_USER_PREFIXES = (
    "# AGENTS.md instructions for ",
    "<environment_context>",
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Export a local Codex Desktop thread/session to a Markdown handoff file."
    )
    parser.add_argument(
        "target",
        nargs="?",
        help="Thread/session id, or a direct path to a session jsonl file. Defaults to the latest thread in local state.",
    )
    parser.add_argument(
        "-o",
        "--output",
        help="Output Markdown path. Defaults to exports/<thread-title-or-id>.md",
    )
    parser.add_argument(
        "--include-tool-output",
        action="store_true",
        help="Include function/web call records after the transcript.",
    )
    parser.add_argument(
        "--include-instructions",
        action="store_true",
        help="Include system-like messages such as developer/user bootstrap instructions.",
    )
    return parser.parse_args()


def load_global_state() -> dict:
    if not GLOBAL_STATE_PATH.exists():
        return {}
    try:
        return json.loads(GLOBAL_STATE_PATH.read_text())
    except json.JSONDecodeError:
        return {}


def latest_thread_id(global_state: dict) -> str | None:
    titles = global_state.get("thread-titles", {})
    order = titles.get("order") or []
    return order[0] if order else None


def thread_title(global_state: dict, thread_id: str) -> str | None:
    titles = global_state.get("thread-titles", {}).get("titles", {})
    return titles.get(thread_id)


def sanitize_filename(name: str) -> str:
    cleaned = re.sub(r"[^\w\s.-]", "", name, flags=re.UNICODE).strip()
    cleaned = re.sub(r"[\s/]+", "-", cleaned)
    return cleaned[:120] or "codex-thread-export"


def find_session_file(target: str | None, global_state: dict) -> Path:
    if target:
        direct = Path(target).expanduser()
        if direct.exists():
            return direct
        thread_id = target
    else:
        thread_id = latest_thread_id(global_state)
        if not thread_id:
            raise FileNotFoundError("No local thread id found in ~/.codex/.codex-global-state.json")

    matches = list(SESSIONS_DIR.rglob(f"*{thread_id}.jsonl"))
    matches.extend(ARCHIVED_SESSIONS_DIR.glob(f"*{thread_id}.jsonl"))
    if not matches:
        raise FileNotFoundError(f"No session file found for thread id: {thread_id}")
    matches.sort(key=lambda path: path.stat().st_mtime, reverse=True)
    return matches[0]


def extract_text(content: list[dict]) -> str:
    chunks: list[str] = []
    for item in content:
        item_type = item.get("type")
        if item_type in {"input_text", "output_text"}:
            text = item.get("text")
            if text:
                chunks.append(text.rstrip())
    return "\n\n".join(chunks).strip()


def extract_urls_from_text(text: str) -> list[str]:
    urls: "OrderedDict[str, None]" = OrderedDict()
    for match in re.findall(r"\[[^\]]+\]\((https?://[^)\s]+)\)", text):
        urls.setdefault(match, None)
    for match in re.findall(r"https?://[^\s)>]+", text):
        urls.setdefault(match.rstrip(".,]"), None)
    return list(urls.keys())


def is_bootstrap_user_message(text: str) -> bool:
    return any(text.startswith(prefix) for prefix in BOOTSTRAP_USER_PREFIXES)


def parse_session_file(
    session_path: Path, include_instructions: bool, include_tool_output: bool
) -> tuple[dict, list[dict], list[dict], list[str]]:
    meta: dict = {}
    transcript: list[dict] = []
    tool_events: list[dict] = []
    references: "OrderedDict[str, None]" = OrderedDict()

    with session_path.open() as handle:
        for line in handle:
            if not line.strip():
                continue
            entry = json.loads(line)
            entry_type = entry.get("type")
            payload = entry.get("payload", {})

            if entry_type == "session_meta":
                meta = payload
                continue

            if entry_type != "response_item":
                continue

            payload_type = payload.get("type")

            if payload_type == "message":
                role = payload.get("role")
                if role not in {"user", "assistant", "developer"}:
                    continue
                if not include_instructions and role == "developer":
                    continue
                text = extract_text(payload.get("content", []))
                if not text:
                    continue
                if not include_instructions and role == "user" and is_bootstrap_user_message(text):
                    continue
                for url in extract_urls_from_text(text):
                    references.setdefault(url, None)
                transcript.append(
                    {
                        "role": role,
                        "phase": payload.get("phase"),
                        "text": text,
                    }
                )
                continue

            if payload_type == "web_search_call":
                action = payload.get("action", {})
                url = action.get("url")
                if url:
                    references.setdefault(url, None)
                if include_tool_output:
                    tool_events.append(payload)
                continue

            if payload_type in {"function_call", "function_call_output"}:
                if include_tool_output:
                    tool_events.append(payload)

    return meta, transcript, tool_events, list(references.keys())


def build_markdown(
    session_path: Path,
    meta: dict,
    title: str,
    transcript: list[dict],
    tool_events: list[dict],
    references: list[str],
    omitted_instructions: bool,
) -> str:
    lines: list[str] = []
    session_id = meta.get("id") or session_path.stem
    exported_at = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")

    lines.append(f"# {title}")
    lines.append("")
    lines.append("## Metadata")
    lines.append("")
    lines.append(f"- Thread ID: `{session_id}`")
    lines.append(f"- Session file: `{session_path}`")
    if meta.get("timestamp"):
        lines.append(f"- Session started: `{meta['timestamp']}`")
    if meta.get("cwd"):
        lines.append(f"- Original cwd: `{meta['cwd']}`")
    lines.append(f"- Exported at: `{exported_at}`")
    if omitted_instructions:
        lines.append("- Transcript scope: user/assistant messages only; bootstrap instructions omitted")
    lines.append("")

    if references:
        lines.append("## References")
        lines.append("")
        for url in references:
            lines.append(f"- {url}")
        lines.append("")

    lines.append("## Handoff Prompt")
    lines.append("")
    lines.append("Use the transcript below as prior context. Continue from the latest user request, and preserve any decisions already made unless newer evidence contradicts them.")
    lines.append("")
    lines.append("## Transcript")
    lines.append("")

    for index, message in enumerate(transcript, start=1):
        role = message["role"].capitalize()
        phase = message.get("phase")
        suffix = f" ({phase})" if phase else ""
        lines.append(f"### {index}. {role}{suffix}")
        lines.append("")
        lines.append(message["text"])
        lines.append("")

    if tool_events:
        lines.append("## Tool Events")
        lines.append("")
        for index, event in enumerate(tool_events, start=1):
            lines.append(f"### {index}. `{event.get('type', 'unknown')}`")
            lines.append("")
            lines.append("```json")
            lines.append(json.dumps(event, ensure_ascii=False, indent=2))
            lines.append("```")
            lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def main() -> int:
    args = parse_args()
    global_state = load_global_state()

    try:
        session_path = find_session_file(args.target, global_state)
    except FileNotFoundError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    meta, transcript, tool_events, references = parse_session_file(
        session_path=session_path,
        include_instructions=args.include_instructions,
        include_tool_output=args.include_tool_output,
    )

    session_id = meta.get("id") or session_path.stem
    title = thread_title(global_state, session_id) or session_id

    if args.output:
        output_path = Path(args.output).expanduser()
    else:
        output_dir = Path.cwd() / "exports"
        output_dir.mkdir(parents=True, exist_ok=True)
        output_path = output_dir / f"{sanitize_filename(title)}.md"

    markdown = build_markdown(
        session_path=session_path,
        meta=meta,
        title=title,
        transcript=transcript,
        tool_events=tool_events,
        references=references,
        omitted_instructions=not args.include_instructions,
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(markdown)
    print(output_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

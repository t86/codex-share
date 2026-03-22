#!/usr/bin/env python3

from __future__ import annotations

import argparse
import json
import mimetypes
import re
import sys
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from export_codex_thread import (
    ARCHIVED_SESSIONS_DIR,
    SESSIONS_DIR,
    build_markdown,
    find_session_file,
    load_global_state,
    parse_session_file,
    sanitize_filename,
    thread_title,
)


ROOT_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = ROOT_DIR / "web"
EXPORTS_DIR = ROOT_DIR / "exports"
IMPORTS_DIR = ROOT_DIR / "imports"
IMPORT_META_SUFFIX = ".meta.json"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765


def ensure_dirs() -> None:
    EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
    IMPORTS_DIR.mkdir(parents=True, exist_ok=True)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the local Codex thread handoff web app.")
    parser.add_argument("--host", default=DEFAULT_HOST, help="Host interface to bind to.")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="Port to listen on.")
    return parser.parse_args()


def json_response(handler: BaseHTTPRequestHandler, payload: dict | list, status: int = 200) -> None:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def text_response(
    handler: BaseHTTPRequestHandler,
    body: str,
    status: int = 200,
    content_type: str = "text/plain; charset=utf-8",
    download_name: str | None = None,
) -> None:
    encoded = body.encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Content-Length", str(len(encoded)))
    if download_name:
        handler.send_header("Content-Disposition", f'attachment; filename="{download_name}"')
    handler.end_headers()
    handler.wfile.write(encoded)


def error_response(handler: BaseHTTPRequestHandler, message: str, status: int = 400) -> None:
    json_response(handler, {"error": message}, status=status)


def read_session_meta(session_path: Path) -> dict:
    with session_path.open() as handle:
        for line in handle:
            if not line.strip():
                continue
            entry = json.loads(line)
            if entry.get("type") == "session_meta":
                return entry.get("payload", {})
    return {}


def iter_session_files() -> list[Path]:
    session_files = list(SESSIONS_DIR.rglob("*.jsonl"))
    session_files.extend(ARCHIVED_SESSIONS_DIR.glob("*.jsonl"))
    return session_files


def list_local_threads() -> list[dict]:
    global_state = load_global_state()
    order = global_state.get("thread-titles", {}).get("order", [])
    order_map = {thread_id: index for index, thread_id in enumerate(order)}
    records: dict[str, dict] = {}

    for session_path in iter_session_files():
        meta = read_session_meta(session_path)
        thread_id = meta.get("id") or session_path.stem
        mtime = session_path.stat().st_mtime
        current = records.get(thread_id)
        if current and current["mtime"] >= mtime:
            continue
        started_at = meta.get("timestamp")
        records[thread_id] = {
            "id": thread_id,
            "title": thread_title(global_state, thread_id) or thread_id,
            "session_path": str(session_path),
            "started_at": started_at,
            "cwd": meta.get("cwd"),
            "mtime": mtime,
            "source": "local",
        }

    items = list(records.values())
    items.sort(key=lambda item: (order_map.get(item["id"], 10**9), -item["mtime"]))
    for item in items:
        item["modified_at"] = datetime.fromtimestamp(item["mtime"], tz=timezone.utc).astimezone().isoformat(timespec="seconds")
        item.pop("mtime", None)
    return items


def get_local_thread_detail(thread_id: str, include_tool_output: bool = False) -> dict:
    global_state = load_global_state()
    session_path = find_session_file(thread_id, global_state)
    meta, transcript, tool_events, references = parse_session_file(
        session_path=session_path,
        include_instructions=False,
        include_tool_output=include_tool_output,
    )
    session_id = meta.get("id") or session_path.stem
    title = thread_title(global_state, session_id) or session_id
    markdown = build_markdown(
        session_path=session_path,
        meta=meta,
        title=title,
        transcript=transcript,
        tool_events=tool_events,
        references=references,
        omitted_instructions=True,
    )
    return {
        "id": session_id,
        "title": title,
        "source": "local",
        "session_path": str(session_path),
        "meta": meta,
        "transcript": transcript,
        "tool_events": tool_events,
        "references": references,
        "markdown": markdown,
        "message_count": len(transcript),
    }


def parse_markdown_handoff(text: str) -> dict:
    title_match = re.search(r"^#\s+(.+)$", text, flags=re.MULTILINE)
    title = title_match.group(1).strip() if title_match else "Imported handoff"

    metadata: dict[str, str] = {}
    metadata_match = re.search(r"^## Metadata\s*$([\s\S]*?)(?=^## |\Z)", text, flags=re.MULTILINE)
    if metadata_match:
        for raw_line in metadata_match.group(1).splitlines():
            line = raw_line.strip()
            if not line.startswith("- "):
                continue
            key, sep, value = line[2:].partition(":")
            if not sep:
                continue
            metadata[key.strip()] = value.strip().strip("`")

    references: list[str] = []
    references_match = re.search(r"^## References\s*$([\s\S]*?)(?=^## |\Z)", text, flags=re.MULTILINE)
    if references_match:
        for raw_line in references_match.group(1).splitlines():
            line = raw_line.strip()
            if line.startswith("- "):
                references.append(line[2:].strip())

    transcript: list[dict] = []
    transcript_match = re.search(r"^## Transcript\s*$([\s\S]*?)(?=^## |\Z)", text, flags=re.MULTILINE)
    if transcript_match:
        body = transcript_match.group(1)
        heading_matches = list(re.finditer(r"^###\s+\d+\.\s+([A-Za-z]+)(?:\s+\(([^)]+)\))?\s*$", body, flags=re.MULTILINE))
        for index, heading in enumerate(heading_matches):
            start = heading.end()
            end = heading_matches[index + 1].start() if index + 1 < len(heading_matches) else len(body)
            transcript.append(
                {
                    "role": heading.group(1).lower(),
                    "phase": heading.group(2),
                    "text": body[start:end].strip(),
                }
            )

    return {
        "title": title,
        "meta": metadata,
        "references": references,
        "transcript": transcript,
        "markdown": text,
    }


def parse_import_file(import_path: Path) -> dict:
    raw_text = import_path.read_text()
    suffix = import_path.suffix.lower()

    if suffix == ".jsonl":
        meta = read_session_meta(import_path)
        session_id = meta.get("id") or import_path.stem
        title = meta.get("id") or import_path.stem
        transcript_meta, transcript, tool_events, references = parse_session_file(
            session_path=import_path,
            include_instructions=False,
            include_tool_output=False,
        )
        markdown = build_markdown(
            session_path=import_path,
            meta=transcript_meta,
            title=title,
            transcript=transcript,
            tool_events=tool_events,
            references=references,
            omitted_instructions=True,
        )
        return {
            "id": import_path.stem,
            "title": title,
            "source": "import",
            "format": "jsonl",
            "raw_path": str(import_path),
            "meta": transcript_meta,
            "transcript": transcript,
            "references": references,
            "markdown": markdown,
            "message_count": len(transcript),
            "session_id": session_id,
        }

    parsed = parse_markdown_handoff(raw_text)
    return {
        "id": import_path.stem,
        "title": parsed["title"],
        "source": "import",
        "format": "markdown",
        "raw_path": str(import_path),
        "meta": parsed["meta"],
        "transcript": parsed["transcript"],
        "references": parsed["references"],
        "markdown": parsed["markdown"],
        "message_count": len(parsed["transcript"]),
    }


def import_sidecar_path(import_path: Path) -> Path:
    return import_path.with_suffix(import_path.suffix + IMPORT_META_SUFFIX)


def load_import_sidecar(import_path: Path) -> dict:
    sidecar = import_sidecar_path(import_path)
    if not sidecar.exists():
        return {}
    try:
        return json.loads(sidecar.read_text())
    except json.JSONDecodeError:
        return {}


def save_import_file(filename: str, content: str) -> dict:
    ensure_dirs()
    suffix = Path(filename).suffix.lower()
    if suffix not in {".md", ".markdown", ".txt", ".jsonl"}:
        suffix = ".md"
    timestamp = datetime.now(timezone.utc).astimezone().strftime("%Y%m%d-%H%M%S")
    stem = sanitize_filename(Path(filename).stem or "imported-thread")
    import_path = IMPORTS_DIR / f"{timestamp}-{stem}{suffix}"
    import_path.write_text(content)
    sidecar = {
        "original_filename": filename,
        "imported_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
    }
    import_sidecar_path(import_path).write_text(json.dumps(sidecar, ensure_ascii=False, indent=2))
    record = parse_import_file(import_path)
    record["sidecar"] = sidecar
    return record


def list_imports() -> list[dict]:
    ensure_dirs()
    items: list[dict] = []
    for import_path in sorted(IMPORTS_DIR.iterdir(), reverse=True):
        if import_path.name.endswith(IMPORT_META_SUFFIX) or not import_path.is_file():
            continue
        try:
            parsed = parse_import_file(import_path)
        except Exception:
            continue
        sidecar = load_import_sidecar(import_path)
        items.append(
            {
                "id": parsed["id"],
                "title": parsed["title"],
                "format": parsed["format"],
                "message_count": parsed["message_count"],
                "imported_at": sidecar.get("imported_at"),
                "original_filename": sidecar.get("original_filename") or import_path.name,
                "raw_path": str(import_path),
                "source": "import",
            }
        )
    return items


def get_import_detail(import_id: str) -> dict:
    matches = [path for path in IMPORTS_DIR.iterdir() if path.is_file() and path.stem == import_id and not path.name.endswith(IMPORT_META_SUFFIX)]
    if not matches:
        raise FileNotFoundError(f"Imported thread not found: {import_id}")
    import_path = matches[0]
    record = parse_import_file(import_path)
    record["sidecar"] = load_import_sidecar(import_path)
    return record


def serve_static(handler: BaseHTTPRequestHandler, request_path: str) -> None:
    relative_path = request_path.lstrip("/") or "index.html"
    asset_path = (STATIC_DIR / relative_path).resolve()
    if STATIC_DIR not in asset_path.parents and asset_path != STATIC_DIR:
        handler.send_error(HTTPStatus.NOT_FOUND)
        return
    if asset_path.is_dir():
        asset_path = asset_path / "index.html"
    if not asset_path.exists():
        handler.send_error(HTTPStatus.NOT_FOUND)
        return

    content_type, _ = mimetypes.guess_type(str(asset_path))
    body = asset_path.read_bytes()
    handler.send_response(HTTPStatus.OK)
    handler.send_header("Content-Type", content_type or "application/octet-stream")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


class ThreadHandoffHandler(BaseHTTPRequestHandler):
    server_version = "CodexThreadHandoff/0.1"

    def log_message(self, fmt: str, *args: object) -> None:
        sys.stderr.write("%s - - [%s] %s\n" % (self.address_string(), self.log_date_time_string(), fmt % args))

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        route = parsed.path
        query = parse_qs(parsed.query)

        try:
            if route == "/api/status":
                return json_response(
                    self,
                    {
                        "codex_home": str((SESSIONS_DIR.parent).resolve()),
                        "sessions_dir": str(SESSIONS_DIR),
                        "imports_dir": str(IMPORTS_DIR),
                        "exports_dir": str(EXPORTS_DIR),
                    },
                )

            if route == "/api/threads":
                return json_response(self, {"items": list_local_threads()})

            if route.startswith("/api/threads/") and route.endswith("/export"):
                thread_id = unquote(route[len("/api/threads/") : -len("/export")]).strip("/")
                detail = get_local_thread_detail(thread_id, include_tool_output="tools" in query)
                download_name = f"{sanitize_filename(detail['title'])}.md"
                export_path = EXPORTS_DIR / download_name
                export_path.write_text(detail["markdown"])
                return text_response(
                    self,
                    detail["markdown"],
                    content_type="text/markdown; charset=utf-8",
                    download_name=download_name,
                )

            if route.startswith("/api/threads/"):
                thread_id = unquote(route[len("/api/threads/") :]).strip("/")
                include_tool_output = query.get("tools", ["0"])[0] == "1"
                detail = get_local_thread_detail(thread_id, include_tool_output=include_tool_output)
                return json_response(self, detail)

            if route == "/api/imports":
                return json_response(self, {"items": list_imports()})

            if route.startswith("/api/imports/") and route.endswith("/raw"):
                import_id = unquote(route[len("/api/imports/") : -len("/raw")]).strip("/")
                detail = get_import_detail(import_id)
                raw_path = Path(detail["raw_path"])
                return text_response(
                    self,
                    raw_path.read_text(),
                    content_type="text/plain; charset=utf-8",
                    download_name=raw_path.name,
                )

            if route.startswith("/api/imports/"):
                import_id = unquote(route[len("/api/imports/") :]).strip("/")
                detail = get_import_detail(import_id)
                return json_response(self, detail)

            if route == "/" or route.startswith("/assets/") or route in {"/index.html", "/app.js", "/styles.css"}:
                return serve_static(self, "index.html" if route == "/" else route)

            return serve_static(self, route)
        except FileNotFoundError as exc:
            return error_response(self, str(exc), status=404)
        except Exception as exc:
            return error_response(self, str(exc), status=500)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path != "/api/import":
            return error_response(self, "Unknown endpoint", status=404)

        content_length = int(self.headers.get("Content-Length", "0"))
        raw_body = self.rfile.read(content_length)
        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except json.JSONDecodeError:
            return error_response(self, "Request body must be valid JSON", status=400)

        filename = (payload.get("filename") or "imported-thread.md").strip()
        content = payload.get("content")
        if not isinstance(content, str) or not content.strip():
            return error_response(self, "Import content is required", status=400)

        record = save_import_file(filename, content)
        return json_response(self, record, status=201)


def main() -> int:
    args = parse_args()
    ensure_dirs()
    host = args.host
    port = args.port
    server = ThreadingHTTPServer((host, port), ThreadHandoffHandler)
    print(f"Thread handoff web app running at http://{host}:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

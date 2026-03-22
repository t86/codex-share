# Codex Thread Handoff

Local web app for browsing Codex Desktop session files, exporting handoff Markdown, and importing saved handoff files back into a searchable local library.

## Run

```bash
python3 scripts/thread_handoff_web.py --port 8876
```

Then open [http://127.0.0.1:8876](http://127.0.0.1:8876).

## What It Does

- Reads local threads from `~/.codex/sessions` and `~/.codex/archived_sessions`
- Exports a selected thread as handoff Markdown
- Imports `.md`, `.txt`, `.markdown`, or `.jsonl` files into the tool
- Stores imported files under the local `imports/` directory

## Cross-Account Workflow

This tool does not restore threads into the official Codex sidebar. OpenAI threads remain account-bound. The practical workflow is:

1. Log into the source account on the machine that already has the thread history.
2. Run this web app.
3. Open the target thread and click the export link to download the handoff Markdown.
4. Switch to the destination account.
5. Start a new thread in Codex or ChatGPT.
6. Paste the exported handoff content, or the copied handoff prompt, into the new thread.
7. Continue from there in the new account.

## Limits

- It does not write threads back into official OpenAI/Codex accounts
- "Import" here means importing into this local tool, not restoring a sidebar thread in Codex

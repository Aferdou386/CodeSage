# CodeSage — Autonomous Code Assistant

**ECE 553 Fall 2026 · Final Project**  
Team: Ahmed Ferdous · Farah Moussa · Satchi Moskowitz

---

## What is CodeSage?

CodeSage is an autonomous AI coding agent powered by Azure OpenAI Responses API and tool calling.
Unlike a chatbot that only answers questions, CodeSage **completes software development tasks end-to-end**:

1. **Plans** — outputs a numbered plan before writing a single file
2. **Builds** — calls tools to create every file needed for a working project
3. **Verifies** — runs Python to catch syntax errors and confirm tests pass
4. **Delivers** — summarizes what was built with clickable file viewer

All file operations are sandboxed to a local `workspace/` folder — nothing escapes to the rest of your machine.

---

## Requirements

- Python 3.10+
- An **Azure OpenAI** resource with a chat deployment (e.g. `gpt-4o-mini` or `gpt-5-mini-1`)
- Your resource's **API key** and **endpoint URL** (Azure Portal → your resource → Keys and Endpoint)

## Quick Start

```bash
# 1. Install dependencies
pip install flask openai

# 2. Run
python app.py

# 3. Open in browser
http://localhost:5001
```

Enter your **Azure API key** and **endpoint URL** directly in the UI — no code changes needed. Neither is ever stored.

---

## Example Tasks to Try

| Task | What CodeSage builds |
|------|----------------------|
| Build a Flask TODO app with HTML frontend | `app.py`, `templates/index.html`, CSS, `requirements.txt` |
| Create a BankAccount class with tests | `bank.py`, `test_bank.py`, runs and passes tests |
| Build a REST API with 5 endpoints | Flask API with GET/POST/PUT/DELETE, in-memory storage |
| Write a data pipeline with CSV statistics | CSV generator, stats processor, `summary_report.txt` |

---

## Architecture

```
User types a task
       │
       ▼
Flask Web App (app.py)
       │  POST /run  (SSE stream)
       ▼
Azure OpenAI Responses API
       │  model selects tools
       ▼
Local Python executes tools
       │  results sent back
       ▼
Agent loops until task complete  (up to 15 turns)
       │
       ▼
Final answer + clickable file list delivered to UI
```

The key difference from a one-shot chatbot: **the agentic loop**. CodeSage keeps calling tools across multiple turns until the task is fully done, maintaining conversation memory via `previous_response_id`.

---

## Tools

| Tool | Description |
|------|-------------|
| `write_file` | Create or overwrite files (auto-creates parent dirs) |
| `read_file` | Read file contents back into context |
| `list_files` | Recursively list the workspace |
| `search_files` | Glob pattern search (e.g. `*.py`, `**/*.html`) |
| `replace_in_file` | Find-and-replace text in any file |
| `get_file_metadata` | File size and last-modified timestamp |
| `create_directory` | Create directories |
| `delete_file` | Delete files or directory trees |
| `run_python` | Execute a Python file and capture stdout/stderr |

All tools are sandboxed: paths that escape `workspace/` are rejected.

---

## Project Structure

```
CodeSage/
├── app.py           ← Flask app + all tools + streaming UI
├── requirements.txt ← flask, openai
├── README.md        ← this file
└── workspace/       ← created at runtime; all generated files go here
```

---

## Security Notes

- API keys are **never stored** — used for the duration of one request only
- File operations are **sandboxed** to `workspace/`
- Python execution (`run_python`) uses `-I` (isolated) mode

---

## How to Demo

1. Start the app: `python app.py`
2. Open `http://localhost:5001`
3. Paste your Azure OpenAI key
4. Click an example task (e.g. **Flask TODO App**)
5. Click **Run CodeSage** and watch the agent work in real time
6. Click any file chip at the end to view the generated code

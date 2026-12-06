"""
CodeSage — Autonomous Code Assistant
ECE 553 Fall 2026 · Final Project
Team: Ahmed Ferdous · Farah Moussa · Satchi Moskowitz

An autonomous AI coding agent powered by Azure OpenAI Responses API + tool calling.
Give it a task; it plans, writes every file, runs Python to verify, and delivers
a working project — all autonomously in an agentic loop.

Run:
    pip install flask openai
    python app.py
Then open http://localhost:5001
"""

import json, os, shutil, subprocess, sys, time
from pathlib import Path
from flask import Flask, Response, jsonify, render_template_string, request, stream_with_context
from openai import AzureOpenAI
from sandbox import run_python_sandbox, run_tests_sandbox

# ── Config ────────────────────────────────────────────────────────────────
AZURE_ENDPOINT = "https://aferdou-8072-resource.services.ai.azure.com/"
DEFAULT_MODEL  = "gpt-5-mini-1"
MAX_TURNS      = 15
MAX_FILE_BYTES = 200_000
MAX_READ_CHARS = 60_000
PORT           = 5001

WORKSPACE_ROOT = (Path(__file__).resolve().parent / "workspace").resolve()
WORKSPACE_ROOT.mkdir(exist_ok=True)

# ── System prompt ─────────────────────────────────────────────────────────
SYSTEM_PROMPT = """\
You are CodeSage, an autonomous software engineering agent.
Complete the user's coding task end-to-end using the available tools.

Workflow:
1. PLAN — output a brief numbered plan before calling any tools.
2. BUILD — call tools to create every file needed for a working result.
3. VERIFY — use run_python on key files to catch syntax errors.
4. FINISH — summarize what you built and list all files created.

Rules:
- Write COMPLETE files. No placeholders, no "# TODO", no ellipsis.
- For web apps: include Python backend, HTML templates, CSS, JS as needed.
- When done, say so explicitly. Never ask the user for clarification.
- Use plain relative paths like "app.py" or "templates/index.html" — do NOT prefix with "workspace/".
"""

# ── Sandbox helper ────────────────────────────────────────────────────────
def _resolve(name: str):
    # Strip any "workspace/" prefix the model accidentally adds
    name = str(name)
    for prefix in ("workspace/", "workspace\\"):
        if name.startswith(prefix):
            name = name[len(prefix):]
            break
    p = Path(name).expanduser()
    target = p.resolve() if p.is_absolute() else (WORKSPACE_ROOT / p).resolve()
    try:
        return target, target.relative_to(WORKSPACE_ROOT)
    except ValueError:
        return None, None

# ── Tool implementations ──────────────────────────────────────────────────
def write_file(filename: str, content: str) -> dict:
    t, rel = _resolve(filename)
    if t is None: return {"error": "Path escapes workspace."}
    if len(content.encode()) > MAX_FILE_BYTES: return {"error": "Content too large."}
    existed = t.exists()
    t.parent.mkdir(parents=True, exist_ok=True)
    t.write_text(content, encoding="utf-8")
    return {"file": str(rel), "bytes": len(content.encode()), "created": not existed}

def read_file(filename: str) -> dict:
    t, rel = _resolve(filename)
    if t is None: return {"error": "Path escapes workspace."}
    if not t.exists(): return {"error": "Not found."}
    if t.is_dir(): return {"error": "Is a directory."}
    content = t.read_text(encoding="utf-8", errors="replace")
    truncated = len(content) > MAX_READ_CHARS
    return {"file": str(rel), "content": content[:MAX_READ_CHARS], "truncated": truncated}

def list_files(directory: str = ".") -> dict:
    t, rel = _resolve(directory)
    if t is None: return {"error": "Path escapes workspace."}
    if not t.exists(): return {"directory": str(directory), "entries": []}
    entries = []
    for e in sorted(t.rglob("*"), key=lambda p: str(p).lower())[:300]:
        try:
            entries.append({"path": str(e.relative_to(WORKSPACE_ROOT)),
                            "type": "dir" if e.is_dir() else "file"})
        except ValueError:
            pass
    return {"directory": str(rel) if rel else ".", "entries": entries}

def search_files(pattern: str, directory: str = ".") -> dict:
    t, rel = _resolve(directory)
    if t is None: return {"error": "Path escapes workspace."}
    if not t.is_dir(): return {"error": "Not a directory."}
    matches = sorted(t.rglob(pattern))[:200]
    return {"pattern": pattern, "matches": [str(m.relative_to(WORKSPACE_ROOT)) for m in matches]}

def replace_in_file(filename: str, old_text: str, new_text: str) -> dict:
    t, rel = _resolve(filename)
    if t is None: return {"error": "Path escapes workspace."}
    if not t.exists(): return {"error": "Not found."}
    orig = t.read_text(encoding="utf-8")
    n = orig.count(old_text)
    if n == 0: return {"file": str(rel), "replacements": 0}
    t.write_text(orig.replace(old_text, new_text), encoding="utf-8")
    return {"file": str(rel), "replacements": n}

def get_file_metadata(filename: str) -> dict:
    t, rel = _resolve(filename)
    if t is None: return {"error": "Path escapes workspace."}
    if not t.exists(): return {"error": "Not found."}
    st = t.stat()
    return {"path": str(rel), "type": "dir" if t.is_dir() else "file",
            "size_bytes": st.st_size,
            "modified": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(st.st_mtime))}

def create_directory(path: str) -> dict:
    t, rel = _resolve(path)
    if t is None: return {"error": "Path escapes workspace."}
    t.mkdir(parents=True, exist_ok=True)
    return {"created": str(rel)}

def delete_file(filename: str) -> dict:
    t, rel = _resolve(filename)
    if t is None: return {"error": "Path escapes workspace."}
    if not t.exists(): return {"error": "Not found."}
    if t.is_dir():
        shutil.rmtree(t)
        return {"deleted": str(rel), "type": "directory"}
    t.unlink()
    return {"deleted": str(rel), "type": "file"}

def run_python(filename: str) -> dict:
    return run_python_sandbox(filename)

def grep_code(pattern: str, directory: str = ".") -> dict:
    import re as _re
    t, rel = _resolve(directory)
    if t is None: return {"error": "Path escapes workspace."}
    if not t.exists(): return {"error": "Not found."}
    try:
        rx = _re.compile(pattern)
    except _re.error as e:
        return {"error": f"Invalid regex: {e}"}
    files = [t] if t.is_file() else sorted(t.rglob("*"))
    matches = []
    for f in files:
        if not f.is_file() or "__pycache__" in f.parts:
            continue
        try:
            text = f.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for i, line in enumerate(text.splitlines(), 1):
            if rx.search(line):
                matches.append({"file": str(f.relative_to(WORKSPACE_ROOT)),
                                "line": i, "text": line.strip()[:200]})
                if len(matches) >= 200:
                    return {"pattern": pattern, "matches": matches, "truncated": True}
    return {"pattern": pattern, "matches": matches, "match_count": len(matches)}

def extract_references(filename: str) -> dict:
    import ast as _ast
    t, rel = _resolve(filename)
    if t is None: return {"error": "Path escapes workspace."}
    if not t.is_file(): return {"error": "Not found."}
    if t.suffix != ".py": return {"error": "Only Python files are supported."}
    try:
        tree = _ast.parse(t.read_text(encoding="utf-8"))
    except SyntaxError as e:
        return {"error": f"Syntax error: {e}"}
    imports, functions, classes, calls = [], [], [], set()
    for node in _ast.walk(tree):
        if isinstance(node, _ast.Import):
            imports += [a.name for a in node.names]
        elif isinstance(node, _ast.ImportFrom):
            mod = node.module or ""
            imports += [f"{mod}.{a.name}" for a in node.names]
        elif isinstance(node, _ast.FunctionDef):
            functions.append(node.name)
        elif isinstance(node, _ast.ClassDef):
            classes.append(node.name)
        elif isinstance(node, _ast.Call):
            if isinstance(node.func, _ast.Name):
                calls.add(node.func.id)
            elif isinstance(node.func, _ast.Attribute):
                calls.add(node.func.attr)
    return {"file": str(rel), "imports": sorted(set(imports)),
            "functions": functions, "classes": classes,
            "calls": sorted(calls)[:50]}

def index_directory(directory: str = ".") -> dict:
    t, rel = _resolve(directory)
    if t is None: return {"error": "Path escapes workspace."}
    if not t.is_dir(): return {"error": "Not a directory."}
    entries = []
    for p in sorted(t.rglob("*"), key=lambda x: str(x).lower()):
        if "__pycache__" in p.parts:
            continue
        try:
            rp = str(p.relative_to(WORKSPACE_ROOT))
        except ValueError:
            continue
        if p.is_dir():
            entries.append({"path": rp, "type": "dir"})
        else:
            try:
                lines = sum(1 for _ in p.open("r", encoding="utf-8", errors="ignore"))
            except OSError:
                lines = None
            entries.append({"path": rp, "type": "file",
                            "lines": lines, "bytes": p.stat().st_size})
        if len(entries) >= 300:
            break
    return {"directory": str(rel) if rel else ".",
            "file_count": sum(1 for e in entries if e["type"] == "file"),
            "entries": entries}

def find_definition(symbol: str, directory: str = ".") -> dict:
    import ast as _ast
    t, rel = _resolve(directory)
    if t is None: return {"error": "Path escapes workspace."}
    if not t.exists(): return {"error": "Not found."}
    files = [t] if t.is_file() else sorted(t.rglob("*.py"))
    results = []
    for f in files:
        if not f.is_file() or "__pycache__" in f.parts:
            continue
        try:
            tree = _ast.parse(f.read_text(encoding="utf-8"))
        except (SyntaxError, OSError, UnicodeDecodeError):
            continue
        rp = str(f.relative_to(WORKSPACE_ROOT))
        for node in _ast.walk(tree):
            kind = None
            if isinstance(node, (_ast.FunctionDef, _ast.AsyncFunctionDef)) and node.name == symbol:
                kind = "function"
            elif isinstance(node, _ast.ClassDef) and node.name == symbol:
                kind = "class"
            elif isinstance(node, _ast.Assign):
                for tgt in node.targets:
                    if isinstance(tgt, _ast.Name) and tgt.id == symbol:
                        kind = "variable"
            if kind:
                results.append({"file": rp, "line": node.lineno, "kind": kind})
    return {"symbol": symbol, "definitions": results, "found": len(results)}

def find_references(symbol: str, directory: str = ".") -> dict:
    import re as _re
    t, rel = _resolve(directory)
    if t is None: return {"error": "Path escapes workspace."}
    if not t.exists(): return {"error": "Not found."}
    rx = _re.compile(r"\b" + _re.escape(symbol) + r"\b")
    files = [t] if t.is_file() else sorted(t.rglob("*"))
    refs = []
    for f in files:
        if not f.is_file() or "__pycache__" in f.parts:
            continue
        try:
            text = f.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for i, line in enumerate(text.splitlines(), 1):
            if rx.search(line):
                refs.append({"file": str(f.relative_to(WORKSPACE_ROOT)),
                             "line": i, "text": line.strip()[:200]})
                if len(refs) >= 200:
                    return {"symbol": symbol, "references": refs, "truncated": True}
    return {"symbol": symbol, "references": refs, "reference_count": len(refs)}

def check_syntax(filename: str) -> dict:
    import ast as _ast
    t, rel = _resolve(filename)
    if t is None: return {"error": "Path escapes workspace."}
    if not t.is_file(): return {"error": "Not found."}
    if t.suffix != ".py": return {"error": "Only Python files are supported."}
    try:
        _ast.parse(t.read_text(encoding="utf-8"))
    except SyntaxError as e:
        return {"file": str(rel), "valid": False,
                "error": e.msg, "line": e.lineno, "offset": e.offset}
    return {"file": str(rel), "valid": True}

def summarize_file(filename: str) -> dict:
    import ast as _ast
    t, rel = _resolve(filename)
    if t is None: return {"error": "Path escapes workspace."}
    if not t.is_file(): return {"error": "Not found."}
    text = t.read_text(encoding="utf-8", errors="replace")
    if t.suffix != ".py":
        head = "\n".join(text.splitlines()[:20])
        return {"file": str(rel), "type": "text",
                "lines": len(text.splitlines()), "preview": head[:1000]}
    try:
        tree = _ast.parse(text)
    except SyntaxError as e:
        return {"file": str(rel), "error": f"Syntax error: {e.msg}", "line": e.lineno}
    classes, functions = [], []
    for node in tree.body:
        if isinstance(node, _ast.ClassDef):
            methods = [n.name for n in node.body
                       if isinstance(n, (_ast.FunctionDef, _ast.AsyncFunctionDef))]
            classes.append({"name": node.name, "methods": methods,
                            "doc": (_ast.get_docstring(node) or "").split("\n")[0][:120]})
        elif isinstance(node, (_ast.FunctionDef, _ast.AsyncFunctionDef)):
            args = [a.arg for a in node.args.args]
            functions.append({"name": node.name, "args": args,
                              "doc": (_ast.get_docstring(node) or "").split("\n")[0][:120]})
    return {"file": str(rel), "type": "python",
            "module_doc": (_ast.get_docstring(tree) or "").split("\n")[0][:120],
            "classes": classes, "functions": functions}

def compare_files(file_a: str, file_b: str) -> dict:
    import difflib as _difflib
    ta, ra = _resolve(file_a)
    tb, rb = _resolve(file_b)
    if ta is None or tb is None: return {"error": "Path escapes workspace."}
    if not ta.is_file(): return {"error": f"Not found: {file_a}"}
    if not tb.is_file(): return {"error": f"Not found: {file_b}"}
    la = ta.read_text(encoding="utf-8", errors="replace").splitlines()
    lb = tb.read_text(encoding="utf-8", errors="replace").splitlines()
    if la == lb:
        return {"file_a": str(ra), "file_b": str(rb), "identical": True}
    diff = list(_difflib.unified_diff(la, lb, fromfile=str(ra), tofile=str(rb), lineterm=""))
    return {"file_a": str(ra), "file_b": str(rb), "identical": False,
            "diff": "\n".join(diff[:300])}

def run_tests(directory: str = ".") -> dict:
    return run_tests_sandbox(directory)

DISPATCH = {
    "write_file": write_file, "read_file": read_file,
    "list_files": list_files, "search_files": search_files,
    "replace_in_file": replace_in_file, "get_file_metadata": get_file_metadata,
    "create_directory": create_directory, "delete_file": delete_file,
    "run_python": run_python, "grep_code": grep_code,
    "extract_references": extract_references, "index_directory": index_directory,
    "find_definition": find_definition, "find_references": find_references,
    "check_syntax": check_syntax, "summarize_file": summarize_file,
    "compare_files": compare_files, "run_tests": run_tests,
}

TOOLS = [
    {"type":"function","name":"write_file","strict":True,
     "description":"Create or overwrite a file. Auto-creates parent directories.",
     "parameters":{"type":"object","additionalProperties":False,
                   "required":["filename","content"],
                   "properties":{"filename":{"type":"string"},"content":{"type":"string"}}}},
    {"type":"function","name":"read_file","strict":True,
     "description":"Read a file's full contents.",
     "parameters":{"type":"object","additionalProperties":False,
                   "required":["filename"],
                   "properties":{"filename":{"type":"string"}}}},
    {"type":"function","name":"list_files","strict":True,
     "description":"List all files and directories recursively in the workspace.",
     "parameters":{"type":"object","additionalProperties":False,
                   "required":["directory"],
                   "properties":{"directory":{"type":"string"}}}},
    {"type":"function","name":"search_files","strict":True,
     "description":"Find files matching a glob pattern (e.g. '*.py', '**/*.html').",
     "parameters":{"type":"object","additionalProperties":False,
                   "required":["pattern","directory"],
                   "properties":{"pattern":{"type":"string"},"directory":{"type":"string"}}}},
    {"type":"function","name":"replace_in_file","strict":True,
     "description":"Find and replace all occurrences of old_text with new_text in a file.",
     "parameters":{"type":"object","additionalProperties":False,
                   "required":["filename","old_text","new_text"],
                   "properties":{"filename":{"type":"string"},
                                 "old_text":{"type":"string"},
                                 "new_text":{"type":"string"}}}},
    {"type":"function","name":"get_file_metadata","strict":True,
     "description":"Get size, type, and last-modified timestamp of a file or directory.",
     "parameters":{"type":"object","additionalProperties":False,
                   "required":["filename"],
                   "properties":{"filename":{"type":"string"}}}},
    {"type":"function","name":"create_directory","strict":True,
     "description":"Create a directory (and any missing parents).",
     "parameters":{"type":"object","additionalProperties":False,
                   "required":["path"],
                   "properties":{"path":{"type":"string"}}}},
    {"type":"function","name":"delete_file","strict":True,
     "description":"Delete a file or an entire directory tree.",
     "parameters":{"type":"object","additionalProperties":False,
                   "required":["filename"],
                   "properties":{"filename":{"type":"string"}}}},
    {"type":"function","name":"run_python","strict":True,
     "description":"Execute a Python file in the workspace and return stdout, stderr, and exit code. Use to verify code is correct.",
     "parameters":{"type":"object","additionalProperties":False,
                   "required":["filename"],
                   "properties":{"filename":{"type":"string"}}}},
    {"type":"function","name":"grep_code","strict":True,
     "description":"Search for a regex pattern INSIDE file contents (not filenames). Returns matching file, line number, and text.",
     "parameters":{"type":"object","additionalProperties":False,
                   "required":["pattern","directory"],
                   "properties":{"pattern":{"type":"string"},"directory":{"type":"string"}}}},
    {"type":"function","name":"extract_references","strict":True,
     "description":"Parse a Python file's structure: imports, function names, class names, and function calls.",
     "parameters":{"type":"object","additionalProperties":False,
                   "required":["filename"],
                   "properties":{"filename":{"type":"string"}}}},
    {"type":"function","name":"index_directory","strict":True,
     "description":"Build a project overview: every file with its line count and size. Use to understand a codebase quickly.",
     "parameters":{"type":"object","additionalProperties":False,
                   "required":["directory"],
                   "properties":{"directory":{"type":"string"}}}},
    {"type":"function","name":"find_definition","strict":True,
     "description":"Find where a function, class, or variable is DEFINED across the project.",
     "parameters":{"type":"object","additionalProperties":False,
                   "required":["symbol","directory"],
                   "properties":{"symbol":{"type":"string"},"directory":{"type":"string"}}}},
    {"type":"function","name":"find_references","strict":True,
     "description":"Find every place a symbol is USED across the project (file and line).",
     "parameters":{"type":"object","additionalProperties":False,
                   "required":["symbol","directory"],
                   "properties":{"symbol":{"type":"string"},"directory":{"type":"string"}}}},
    {"type":"function","name":"check_syntax","strict":True,
     "description":"Validate a Python file's syntax WITHOUT running it. Returns valid, or the error and line.",
     "parameters":{"type":"object","additionalProperties":False,
                   "required":["filename"],
                   "properties":{"filename":{"type":"string"}}}},
    {"type":"function","name":"summarize_file","strict":True,
     "description":"Outline a file: for Python, its classes, methods, functions, args, and docstrings.",
     "parameters":{"type":"object","additionalProperties":False,
                   "required":["filename"],
                   "properties":{"filename":{"type":"string"}}}},
    {"type":"function","name":"compare_files","strict":True,
     "description":"Show a unified diff between two files in the workspace.",
     "parameters":{"type":"object","additionalProperties":False,
                   "required":["file_a","file_b"],
                   "properties":{"file_a":{"type":"string"},"file_b":{"type":"string"}}}},
    {"type":"function","name":"run_tests","strict":True,
     "description":"Discover and run unittest tests inside the Docker sandbox. Returns pass/fail output.",
     "parameters":{"type":"object","additionalProperties":False,
                   "required":["directory"],
                   "properties":{"directory":{"type":"string"}}}},
]

# ── Flask app ─────────────────────────────────────────────────────────────
app = Flask(__name__)

HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>CodeSage — Autonomous Code Assistant</title>
<style>
:root{
  --bg:#090d18;--panel:#0e1424;--panel2:#131b2e;--border:#1c2540;
  --text:#dde4f5;--muted:#6474a0;--accent:#4f8df6;--green:#27cf68;
  --yellow:#f5a623;--red:#ff5050;
  --mono:ui-monospace,'SF Mono',Menlo,Consolas,monospace;--r:11px;
}
*{box-sizing:border-box;margin:0;padding:0}
html,body{height:100%;font-family:system-ui,-apple-system,sans-serif;
  background:var(--bg);color:var(--text);line-height:1.6}
/* ── layout ── */
.app{display:grid;grid-template-rows:52px 1fr;height:100vh}
header{display:flex;align-items:center;gap:14px;padding:0 20px;
  border-bottom:1px solid var(--border);background:var(--panel)}
.logo{font-size:1.2rem;font-weight:800;color:var(--accent);letter-spacing:-.02em}
.logo span{color:var(--text)}
.tagline{font-size:.78rem;color:var(--muted)}
.hright{margin-left:auto;display:flex;align-items:center;gap:10px}
.turn-badge{font-size:.75rem;font-family:var(--mono);display:none;
  background:#4f8df712;border:1px solid #4f8df730;color:var(--accent);
  padding:3px 10px;border-radius:20px}
.main{display:grid;grid-template-columns:370px 1fr;overflow:hidden}
/* ── left panel ── */
.left{border-right:1px solid var(--border);overflow-y:auto;
  display:flex;flex-direction:column;gap:12px;padding:16px 14px}
/* ── right panel ── */
.right{display:flex;flex-direction:column;overflow:hidden}
.feed{flex:1;overflow-y:auto;padding:18px;display:flex;flex-direction:column;gap:9px}
.feed-empty{margin:auto;text-align:center;color:var(--muted)}
.feed-empty .ico{font-size:2.4rem;margin-bottom:10px;opacity:.35}
/* ── cards ── */
.card{background:var(--panel);border:1px solid var(--border);
  border-radius:var(--r);padding:13px 15px}
.ctitle{font-size:.7rem;text-transform:uppercase;letter-spacing:.1em;
  color:var(--muted);margin-bottom:9px}
/* ── form ── */
label{display:block;font-size:.78rem;color:var(--muted);margin-bottom:4px}
input,textarea{width:100%;background:#070a14;color:var(--text);
  border:1px solid var(--border);border-radius:8px;padding:8px 11px;
  font-family:var(--mono);font-size:.86rem;outline:none;transition:border .15s}
input:focus,textarea:focus{border-color:var(--accent)}
textarea{resize:none;min-height:88px;line-height:1.5}
.field{margin-bottom:11px}
.row2{display:grid;grid-template-columns:1fr 1fr;gap:9px}
/* ── buttons ── */
.btn{cursor:pointer;border:1px solid var(--border);background:var(--panel2);
  color:var(--text);border-radius:8px;padding:7px 13px;font-size:.83rem;
  font-weight:500;transition:border .15s,background .15s}
.btn:hover{border-color:var(--accent)}
.btn.primary{background:linear-gradient(135deg,#4f8df6,#2d60d4);
  border-color:#3b72e0;color:#fff;width:100%;padding:11px;
  font-size:.93rem;font-weight:600}
.btn.primary:hover{background:linear-gradient(135deg,#5f9eff,#3d72e4)}
.btn.primary:disabled{opacity:.45;cursor:not-allowed}
.btn.sm{padding:4px 10px;font-size:.76rem}
.btn.danger{border-color:#ff505033;color:var(--red)}
.btn.danger:hover{background:#ff505014}
/* ── example buttons ── */
.ex-btn{cursor:pointer;background:#4f8df70b;border:1px solid #4f8df725;
  color:var(--text);border-radius:8px;padding:8px 11px;font-size:.8rem;
  text-align:left;transition:background .15s,border-color .15s;line-height:1.4;
  width:100%}
.ex-btn:hover{background:#4f8df718;border-color:#4f8df755}
.ex-btn strong{display:block;color:var(--accent);font-size:.75rem;margin-bottom:2px}
/* ── status ── */
.sbar{display:flex;align-items:center;gap:7px;font-size:.8rem;
  color:var(--muted);min-height:28px}
.dot{width:8px;height:8px;border-radius:50%;background:var(--muted);flex:0 0 auto}
.dot.run{background:var(--accent);animation:pulse 1s infinite}
.dot.ok{background:var(--green)}.dot.err{background:var(--red)}
@keyframes pulse{0%,100%{opacity:1}50%{opacity:.2}}
/* ── event cards ── */
.ev{border-radius:9px;padding:9px 13px;border:1px solid;
  font-size:.86rem;animation:fi .2s ease}
@keyframes fi{from{opacity:0;transform:translateY(3px)}to{opacity:1;transform:none}}
.ev-thinking{background:#141929;border-color:var(--border);
  color:var(--muted);display:flex;align-items:center;gap:7px;font-size:.82rem}
.spin{display:inline-block;animation:sp .7s linear infinite}
@keyframes sp{to{transform:rotate(360deg)}}
.ev-text{background:#0b1627;border-color:#2244aa33;color:var(--text);white-space:pre-wrap}
.ev-label{font-size:.68rem;color:#4f8df7aa;text-transform:uppercase;
  letter-spacing:.08em;margin-bottom:5px}
.ev-tool{background:#14100000;border-color:#f5a62330}
.ev-tool.pending{background:#181200}
.tool-head{display:flex;align-items:center;gap:7px}
.tn{font-family:var(--mono);font-size:.83rem;color:var(--yellow);font-weight:600}
.ta{font-family:var(--mono);font-size:.76rem;color:var(--muted);
  overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex:1}
.ev-tool.ok{background:#0a160c;border-color:#27cf6830}
.ev-tool.ok .tn{color:var(--green)}
.ev-result{margin-top:7px;padding-top:7px;border-top:1px solid #27cf6820;
  font-family:var(--mono);font-size:.76rem;color:#96a8b8;
  white-space:pre-wrap;max-height:140px;overflow-y:auto}
.ev-done{background:#071509;border-color:#27cf6855;color:var(--text)}
.done-title{color:var(--green);font-weight:700;font-size:.98rem;
  display:flex;align-items:center;gap:7px;margin-bottom:7px}
.done-body{font-size:.88rem;white-space:pre-wrap}
.files-row{margin-top:9px;padding-top:9px;border-top:1px solid #27cf6820}
.files-row h4{font-size:.7rem;color:var(--muted);text-transform:uppercase;
  letter-spacing:.08em;margin-bottom:5px}
.fchip{display:inline-block;cursor:pointer;
  background:#27cf680c;border:1px solid #27cf6830;color:var(--green);
  border-radius:5px;padding:2px 7px;font-family:var(--mono);font-size:.75rem;
  margin:2px;transition:background .15s}
.fchip:hover{background:#27cf6820}
.ev-error{background:#150404;border-color:#ff505040;color:var(--red)}
/* ── tool chips in sidebar ── */
.tchip{font-family:var(--mono);font-size:.74rem;color:var(--accent);
  background:#4f8df70d;border:1px solid #4f8df725;
  padding:2px 7px;border-radius:5px;display:inline-block;margin:2px}
/* ── modal ── */
.mbg{display:none;position:fixed;inset:0;background:#000a;
  z-index:100;align-items:center;justify-content:center}
.mbg.on{display:flex}
.modal{background:var(--panel);border:1px solid var(--border);
  border-radius:14px;width:min(820px,92vw);max-height:82vh;
  display:flex;flex-direction:column;overflow:hidden}
.mhead{padding:12px 16px;border-bottom:1px solid var(--border);
  display:flex;align-items:center;gap:10px}
.mtitle{font-family:var(--mono);font-size:.88rem;color:var(--accent);flex:1;
  overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.mbody{flex:1;overflow-y:auto;padding:14px 16px;
  font-family:var(--mono);font-size:.8rem;white-space:pre-wrap;
  line-height:1.65;color:var(--text)}
/* ── warn ── */
.warn{font-size:.75rem;color:#f5a623bb;background:#f5a62310;
  border:1px solid #f5a62325;border-radius:7px;padding:6px 9px}
</style>
</head>
<body>
<div class="app">
  <!-- Header -->
  <header>
    <div>
      <div class="logo">Code<span>Sage</span></div>
      <div class="tagline">Autonomous Code Assistant &middot; ECE 553 Final Project</div>
    </div>
    <div class="hright">
      <span class="turn-badge" id="turnBadge">Turn 0/15</span>
      <button class="btn sm danger" id="clearBtn">Clear workspace</button>
    </div>
  </header>

  <div class="main">
    <!-- Left panel -->
    <div class="left">

      <div class="card">
        <div class="ctitle">Configuration</div>
        <div class="field">
          <label>Azure OpenAI API Key</label>
          <input id="apiKey" type="password" placeholder="Paste key — never stored"/>
        </div>
        <div class="field">
          <label>Azure Endpoint</label>
          <input id="endpoint" type="text" placeholder="https://your-resource.services.ai.azure.com/"/>
        </div>
        <div class="row2">
          <div><label>Model</label>
            <input id="model" value="gpt-5-mini-1"/></div>
          <div><label>Max turns</label>
            <input id="maxTurns" type="number" value="15" min="1" max="25"/></div>
        </div>
        <div class="warn">Key is used only for the current request and is never stored.</div>
      </div>

      <div class="card">
        <div class="ctitle">Task</div>
        <div class="field">
          <textarea id="prompt" rows="5"
            placeholder="Describe what you want CodeSage to build&#10;(e.g. Build a Flask TODO app with HTML frontend)"></textarea>
        </div>
        <div class="sbar"><span class="dot" id="dot"></span><span id="stxt">Ready.</span></div>
        <button class="btn primary" id="runBtn">&#9654; Run CodeSage</button>
      </div>

      <div class="card">
        <div class="ctitle">Example tasks</div>
        <div id="examples" style="display:flex;flex-direction:column;gap:6px"></div>
      </div>

      <div class="card">
        <div class="ctitle">Tools (18 total · sandboxed to workspace/)</div>
        <div>
          <span class="tchip">write_file</span>
          <span class="tchip">read_file</span>
          <span class="tchip">list_files</span>
          <span class="tchip">search_files</span>
          <span class="tchip">replace_in_file</span>
          <span class="tchip">get_file_metadata</span>
          <span class="tchip">create_directory</span>
          <span class="tchip">delete_file</span>
          <span class="tchip">run_python</span>
          <span class="tchip">grep_code</span>
          <span class="tchip">extract_references</span>
          <span class="tchip">index_directory</span>
          <span class="tchip">find_definition</span>
          <span class="tchip">find_references</span>
          <span class="tchip">check_syntax</span>
          <span class="tchip">summarize_file</span>
          <span class="tchip">compare_files</span>
          <span class="tchip">run_tests</span>
        </div>
      </div>

    </div>

    <!-- Right panel: live event feed -->
    <div class="right">
      <div class="feed" id="feed">
        <div class="feed-empty" id="feedEmpty">
          <div class="ico">🤖</div>
          <p style="font-size:.9rem">Enter a task and click <strong>Run CodeSage</strong><br>to watch the agent work in real time.</p>
        </div>
      </div>
    </div>
  </div>
</div>

<!-- File viewer modal -->
<div class="mbg" id="mbg">
  <div class="modal">
    <div class="mhead">
      <span class="mtitle" id="mtitle"></span>
      <button class="btn sm" id="mclose">&#x2715;</button>
    </div>
    <div class="mbody" id="mbody"></div>
  </div>
</div>

<script>
const EXAMPLES = [
  {label:"Flask TODO App",
   desc:"Build a complete Flask TODO web app: add tasks, mark complete, delete. Include app.py, templates/index.html with CSS styling, and a requirements.txt."},
  {label:"Bank Account + Tests",
   desc:"Create a BankAccount class with deposit, withdraw, transfer, and history methods. Write a test_bank.py that exercises every method. Run the tests to confirm they pass."},
  {label:"REST API (5 endpoints)",
   desc:"Build a Flask REST API for an item inventory: GET /items, GET /items/<id>, POST /items, PUT /items/<id>, DELETE /items/<id>. Use in-memory storage. Run app.py to verify no syntax errors."},
  {label:"Data Pipeline",
   desc:"Write a Python data pipeline: generate 50 rows of sample sales CSV data, compute statistics (total, average, min, max per category), and write a summary_report.txt. Run the script to confirm it works."},
];

// Populate example buttons
const exEl = document.getElementById('examples');
EXAMPLES.forEach(ex => {
  const b = document.createElement('button');
  b.className = 'ex-btn';
  b.innerHTML = `<strong>${ex.label}</strong>${ex.desc}`;
  b.onclick = () => { document.getElementById('prompt').value = ex.desc; };
  exEl.appendChild(b);
});

const $  = id => document.getElementById(id);
const dot = $('dot'), stxt = $('stxt');

function setStatus(state, msg) {
  dot.className = 'dot' + (state==='run'?' run':state==='ok'?' ok':state==='err'?' err':'');
  stxt.textContent = msg;
}

const feed = $('feed');
function appendEv(el) {
  const empty = $('feedEmpty');
  if (empty && empty.parentNode === feed) feed.removeChild(empty);
  feed.appendChild(el);
  el.scrollIntoView({block:'end',behavior:'smooth'});
}

function mkEv(cls, html) {
  const el = document.createElement('div');
  el.className = 'ev ' + cls;
  el.innerHTML = html;
  return el;
}

function abbrevArgs(name, args) {
  if (!args) return '';
  if (name === 'write_file')
    return `${esc(args.filename||'')}  (${(args.content||'').length} chars)`;
  if (name === 'replace_in_file')
    return `${esc(args.filename||'')}  → replace "${esc((args.old_text||'').slice(0,30))}"`;
  return esc(JSON.stringify(args).slice(0,90));
}

function abbrevResult(name, res) {
  if (!res) return '';
  if (res.error) return '❌ ' + res.error;
  if (name === 'write_file')
    return `✓ wrote ${res.bytes||0} bytes  →  ${res.file||''}`;
  if (name === 'run_python') {
    const lines = [];
    if (res.returncode !== undefined) lines.push(`exit ${res.returncode}`);
    if ((res.stdout||'').trim()) lines.push(res.stdout.trim().slice(0,600));
    if ((res.stderr||'').trim()) lines.push('stderr: ' + res.stderr.trim().slice(0,300));
    return lines.join('\n');
  }
  return esc(JSON.stringify(res).slice(0,220));
}

function esc(s) {
  return String(s)
    .replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;')
    .replace(/"/g,'&quot;');
}
function escA(s) { return String(s).replace(/\\/g,'\\\\').replace(/'/g,"\\'"); }

// Modal
$('mclose').onclick = () => { $('mbg').className = 'mbg'; };
$('mbg').onclick = e => { if (e.target===$('mbg')) $('mbg').className='mbg'; };

async function viewFile(path) {
  const r = await fetch('/workspace/file?path=' + encodeURIComponent(path));
  const d = await r.json();
  $('mtitle').textContent = path;
  $('mbody').textContent = d.content || d.error || '(empty)';
  $('mbg').className = 'mbg on';
}

// Clear workspace
$('clearBtn').onclick = async () => {
  if (!confirm('Delete all files in workspace/?')) return;
  await fetch('/clear', {method:'POST'});
  feed.innerHTML = `<div class="feed-empty" id="feedEmpty">
    <div class="ico">🤖</div>
    <p style="font-size:.9rem">Workspace cleared. Enter a task and run CodeSage.</p></div>`;
  $('turnBadge').style.display = 'none';
  setStatus('', 'Workspace cleared.');
};

// Main run
$('runBtn').addEventListener('click', async () => {
  const key      = $('apiKey').value.trim();
  const endpoint = $('endpoint').value.trim();
  const prompt   = $('prompt').value.trim();
  const model    = $('model').value.trim();
  const maxT     = parseInt($('maxTurns').value) || 15;

  if (!key)      { setStatus('err','API key required.'); return; }
  if (!endpoint) { setStatus('err','Azure endpoint required.'); return; }
  if (!prompt)   { setStatus('err','Enter a task first.'); return; }

  $('runBtn').disabled = true;
  feed.innerHTML = '';
  const badge = $('turnBadge');
  badge.style.display = 'inline-block';
  badge.textContent = `Turn 0 / ${maxT}`;
  setStatus('run','Starting CodeSage…');

  appendEv(mkEv('ev-text', `<div class="ev-label">Task</div>${esc(prompt)}`));

  let toolCard = null;

  try {
    const resp = await fetch('/run', {
      method:'POST',
      headers:{'Content-Type':'application/json'},
      body: JSON.stringify({api_key:key, endpoint, prompt, model, max_turns:maxT}),
    });

    if (!resp.ok) {
      const err = await resp.json().catch(() => ({error:'HTTP '+resp.status}));
      setStatus('err', err.error || 'Server error');
      $('runBtn').disabled = false;
      return;
    }

    const reader = resp.body.getReader();
    const dec = new TextDecoder();
    let buf = '';

    while (true) {
      const {done, value} = await reader.read();
      if (done) break;
      buf += dec.decode(value, {stream:true});
      const parts = buf.split('\n\n');
      buf = parts.pop();
      for (const part of parts) {
        const line = part.trim();
        if (!line.startsWith('data: ')) continue;
        let ev;
        try { ev = JSON.parse(line.slice(6)); } catch { continue; }
        handle(ev, maxT, badge);
      }
    }
  } catch(e) {
    appendEv(mkEv('ev-error', '❌ Network error: ' + esc(e.message)));
    setStatus('err','Network error.');
  } finally {
    $('runBtn').disabled = false;
  }

  function handle(ev, maxT, badge) {
    if (ev.type === 'thinking') {
      badge.textContent = `Turn ${ev.turn} / ${maxT}`;
      appendEv(mkEv('ev-thinking',
        `<span class="spin">↻</span>&nbsp; Agent thinking — turn ${ev.turn} of ${maxT}…`));
    }
    else if (ev.type === 'text' && ev.text && ev.text.trim()) {
      appendEv(mkEv('ev-text', `<div class="ev-label">Agent</div>${esc(ev.text)}`));
    }
    else if (ev.type === 'tool_start') {
      toolCard = mkEv('ev-tool pending',
        `<div class="tool-head">
           <span style="color:var(--yellow)">⚡</span>
           <span class="tn">${esc(ev.name)}</span>
           <span class="ta">${abbrevArgs(ev.name, ev.args)}</span>
         </div>`);
      appendEv(toolCard);
    }
    else if (ev.type === 'tool_end' && toolCard) {
      const resDiv = document.createElement('div');
      resDiv.className = 'ev-result';
      resDiv.textContent = abbrevResult(ev.name, ev.result);
      toolCard.appendChild(resDiv);
      toolCard.classList.remove('pending');
      toolCard.classList.add('ok');
      toolCard = null;
    }
    else if (ev.type === 'done') {
      const files = ev.files || [];
      const chips = files.map(f =>
        `<span class="fchip" onclick="viewFile('${escA(f)}')">${esc(f)}</span>`
      ).join('');
      appendEv(mkEv('ev-done',
        `<div class="done-title">✓ Task complete &nbsp;·&nbsp; ${ev.turns} turn${ev.turns!==1?'s':''}</div>
         <div class="done-body">${esc(ev.answer)}</div>
         ${files.length ? `<div class="files-row">
           <h4>Files created / modified (${files.length})</h4>${chips}</div>` : ''}`));
      setStatus('ok', `Done in ${ev.turns} turns · ${files.length} file(s).`);
      badge.textContent = `✓ ${ev.turns} turns`;
    }
    else if (ev.type === 'error') {
      appendEv(mkEv('ev-error', '❌ ' + esc(ev.message)));
      setStatus('err', ev.message.slice(0,80));
    }
  }
});
</script>
</body>
</html>"""


# ── Routes ────────────────────────────────────────────────────────────────
@app.route("/")
def index():
    return render_template_string(HTML)


@app.route("/run", methods=["POST"])
def run():
    data       = request.get_json(force=True)
    user_key   = data.get("api_key", "").strip()
    prompt     = data.get("prompt", "").strip()
    model_name = data.get("model", DEFAULT_MODEL).strip()
    max_turns  = min(int(data.get("max_turns", MAX_TURNS)), 25)

    endpoint   = data.get("endpoint", AZURE_ENDPOINT).strip().rstrip("/") + "/"
    if not user_key: return jsonify({"error": "API key required."}), 400
    if not prompt:   return jsonify({"error": "Prompt required."}), 400

    def generate():
        c = AzureOpenAI(
            api_key=user_key,
            api_version="2025-03-01-preview",
            azure_endpoint=endpoint,
        )

        def emit(obj: dict) -> str:
            return f"data: {json.dumps(obj)}\n\n"

        prev_id      = None
        cur_input    = prompt
        files_made   = []

        for turn in range(1, max_turns + 1):
            yield emit({"type": "thinking", "turn": turn})

            kwargs = dict(
                model=model_name,
                input=cur_input,
                tools=TOOLS,
                tool_choice="auto",
            )
            if turn == 1:
                kwargs["instructions"] = SYSTEM_PROMPT
            if prev_id:
                kwargs["previous_response_id"] = prev_id

            try:
                resp = c.responses.create(**kwargs)
            except Exception as e:
                yield emit({"type": "error", "message": str(e)})
                return

            prev_id = resp.id

            # Emit any text the model produced this turn
            if resp.output_text and resp.output_text.strip():
                yield emit({"type": "text", "text": resp.output_text})

            fn_calls = [item for item in resp.output if item.type == "function_call"]

            if not fn_calls:
                yield emit({
                    "type":   "done",
                    "answer": resp.output_text or "Task completed.",
                    "files":  list(dict.fromkeys(files_made)),
                    "turns":  turn,
                })
                return

            # Execute each tool call
            tool_outputs = []
            for fc in fn_calls:
                args = json.loads(fc.arguments)
                # Don't send full file content to the UI
                display_args = {k: v for k, v in args.items() if k != "content"} \
                    if fc.name in ("write_file", "replace_in_file") else args
                yield emit({"type": "tool_start", "name": fc.name, "args": display_args})

                fn     = DISPATCH.get(fc.name)
                result = fn(**args) if fn else {"error": f"Unknown tool: {fc.name}"}

                if fc.name == "write_file" and "error" not in result:
                    f = result.get("file", "")
                    if f and f not in files_made:
                        files_made.append(f)

                yield emit({"type": "tool_end", "name": fc.name, "result": result})
                tool_outputs.append({
                    "type":    "function_call_output",
                    "call_id": fc.call_id,
                    "output":  json.dumps(result),
                })

            cur_input = tool_outputs

        yield emit({"type": "error",
                    "message": f"Reached max turns ({max_turns}). Task may be incomplete."})

    return Response(
        stream_with_context(generate()),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.route("/workspace")
def workspace_list():
    entries = []
    for p in sorted(WORKSPACE_ROOT.rglob("*")):
        try:
            entries.append({
                "path": str(p.relative_to(WORKSPACE_ROOT)),
                "type": "dir" if p.is_dir() else "file",
                "size": p.stat().st_size if p.is_file() else None,
            })
        except ValueError:
            pass
    return jsonify({"entries": entries})


@app.route("/workspace/file")
def workspace_file():
    path = request.args.get("path", "")
    target, _ = _resolve(path)
    if target is None or not target.is_file():
        return jsonify({"error": "Not found."}), 404
    content = target.read_text(encoding="utf-8", errors="replace")
    return jsonify({"content": content[:30_000], "size": target.stat().st_size})


@app.route("/clear", methods=["POST"])
def clear():
    for item in WORKSPACE_ROOT.iterdir():
        shutil.rmtree(item) if item.is_dir() else item.unlink()
    return jsonify({"status": "cleared"})


if __name__ == "__main__":
    print(f"\n  CodeSage — Autonomous Code Assistant")
    print(f"  Workspace: {WORKSPACE_ROOT}")
    print(f"  Open: http://localhost:{PORT}\n")
    app.run(debug=False, port=PORT, threaded=True)

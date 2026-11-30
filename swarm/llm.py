"""One helper: ask Claude for a JSON answer. Only used at judgment points, never for routing.

Two ways to reach Claude, picked automatically:
  api          ANTHROPIC_API_KEY is set: the Anthropic SDK, billed to API credit.
  claude_code  no key, but the `claude` command (Claude Code) is installed and signed in: runs
               `claude -p` with tools switched off, so it uses your Claude plan and costs nothing extra.
  none         neither: callers fall back to their plain rules.
Force one with LLM_BACKEND=api|claude_code|none in settings.env.
"""
import glob, json, os, re, shutil, subprocess, tempfile
from . import config

_client = None
HOME = os.path.expanduser("~")
# Where Claude Code usually lives on a Mac. The app may be started from a shell whose PATH misses these.
CANDIDATES = [f"{HOME}/.local/bin/claude", f"{HOME}/.claude/local/claude", "/opt/homebrew/bin/claude",
              "/usr/local/bin/claude", f"{HOME}/.npm-global/bin/claude", f"{HOME}/.bun/bin/claude"]
GLOBS = [f"{HOME}/.nvm/versions/node/*/bin/claude", f"{HOME}/.volta/bin/claude",
         f"{HOME}/Library/Application Support/Claude/claude-code/*/claude",
         f"{HOME}/Library/Application Support/Claude/claude-code/*/*/claude",
         f"{HOME}/Library/Application Support/Claude/claude-code/*/*/claude.app/Contents/MacOS/claude"]  # inside the Claude app

def claude_bin():
    """Path to the `claude` command, or None. CLAUDE_BIN in settings.env wins."""
    own = os.path.expanduser((config.get("CLAUDE_BIN") or "").strip().strip('"'))
    if own and os.path.isfile(own):
        return own  # (a path inside the Claude app changes when the app updates; then we search again)
    found = shutil.which("claude")
    if found:
        return found
    for f in CANDIDATES + sorted((g for pat in GLOBS for g in glob.glob(pat)), reverse=True):
        if os.path.isfile(f) and os.access(f, os.X_OK):
            return f
    return None

def backend():
    b = (config.get("LLM_BACKEND") or "").strip()
    if b:
        return b
    if config.get("ANTHROPIC_API_KEY"):
        return "api"
    return "claude_code" if claude_bin() else "none"

def available():
    return backend() in ("api", "claude_code")

def _parse(text):
    m = re.search(r"\{.*\}|\[.*\]", text or "", re.S)
    if not m:
        raise ValueError(f"no JSON in model reply: {(text or '')[:200]}")
    return json.loads(m.group(0))

def _claude_code_text(system, user, timeout):
    env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
    cmd = [claude_bin() or "claude", "-p", "--output-format", "json", "--tools", "",
           "--model", config.get("CLAUDE_CODE_MODEL", "sonnet"), "--system-prompt", system]
    with tempfile.TemporaryDirectory() as cwd:
        r = subprocess.run(cmd, input=user, capture_output=True, text=True, timeout=timeout, cwd=cwd, env=env)
    if r.returncode != 0:
        raise RuntimeError(f"claude -p failed: {(r.stderr or r.stdout)[:300]}")
    out = json.loads(r.stdout, strict=False)
    if out.get("is_error"):
        raise RuntimeError(f"claude -p error: {str(out.get('result'))[:300]}")
    return out.get("result", "")

def ask_text(system, user, max_tokens=1200, timeout=180):
    """A plain-text answer (the chat box). Same two routes as ask_json."""
    b = backend()
    if b == "claude_code":
        return _claude_code_text(system, user, timeout)
    if b != "api":
        raise RuntimeError("No Claude connection: install Claude Code or set ANTHROPIC_API_KEY")
    global _client
    if _client is None:
        import anthropic
        _client = anthropic.Anthropic(api_key=config.get("ANTHROPIC_API_KEY"))
    msg = _client.messages.create(model=config.get("WRITER_MODEL", "claude-sonnet-5-5"), max_tokens=max_tokens,
                                  system=system, messages=[{"role": "user", "content": user}])
    return "".join(x.text for x in msg.content if x.type == "text")

def _claude_code(system, user, timeout):
    env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}  # use the signed-in plan
    cmd = [claude_bin() or "claude", "-p", "--output-format", "json", "--tools", "",
           "--model", config.get("CLAUDE_CODE_MODEL", "sonnet"), "--system-prompt", system + "\nReply with JSON only."]
    with tempfile.TemporaryDirectory() as cwd:  # empty folder: it has nothing to look at but the prompt
        r = subprocess.run(cmd, input=user, capture_output=True, text=True, timeout=timeout, cwd=cwd, env=env)
    if r.returncode != 0:
        raise RuntimeError(f"claude -p failed: {(r.stderr or r.stdout)[:300]}")
    out = json.loads(r.stdout, strict=False)
    if out.get("is_error"):
        raise RuntimeError(f"claude -p error: {str(out.get('result'))[:300]}")
    return _parse(out.get("result", ""))

def ask_json(system, user, model=None, max_tokens=400, timeout=180):
    b = backend()
    if b == "claude_code":
        return _claude_code(system, user, timeout)
    if b != "api":
        raise RuntimeError("No Claude connection: install Claude Code or set ANTHROPIC_API_KEY")
    global _client
    if _client is None:
        import anthropic  # imported lazily so offline mode needs no SDK
        _client = anthropic.Anthropic(api_key=config.get("ANTHROPIC_API_KEY"))
    msg = _client.messages.create(
        model=model or config.get("WRITER_MODEL", "claude-sonnet-5-5"), max_tokens=max_tokens,
        system=system + "\nReply with JSON only.", messages=[{"role": "user", "content": user}],
    )
    return _parse("".join(b.text for b in msg.content if b.type == "text"))

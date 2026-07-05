#!/usr/bin/env python3
"""Stop hook: audit declared incompletions.

A reply that does NOT finish its task must end with:
  [Task not completed] <why>
A completed reply needs no marker. This hook fires the audit only when the marker
is present; otherwise it passes untouched.

Logic:
  - [Task not completed] present -> a headless `claude` judge decides whether the
    incompletion stems from a rule violation (gave up instead of escalating —
    rules 2/5/6). VIOLATION -> block with the flag; OK -> allow.
  - marker absent               -> allow (task completed; nothing to audit).
  - already audited once (stop_hook_active) / message unreadable / judge
    unavailable                 -> fail OPEN, so a turn never hard-locks.

Recursion guard: the judge runs a nested `claude`, whose own Stop hook would
re-enter here; the SMART_JUDGE env var makes that nested call a no-op.
"""
import json
import os
import subprocess
import sys

NOT_DONE = "[Task not completed]"
JUDGE_MODEL = "claude-haiku-4-5-20251001"


def last_assistant_text(path):
    """Fallback: most recent assistant message text from the transcript JSONL."""
    if not path:
        return None
    try:
        lines = open(path, encoding="utf-8").read().splitlines()
    except Exception:
        return None
    for ln in reversed(lines):
        try:
            o = json.loads(ln)
        except Exception:
            continue
        if o.get("type") != "assistant":
            continue
        content = o.get("message", {}).get("content")
        if not isinstance(content, list):
            continue
        texts = [b.get("text", "") for b in content if b.get("type") == "text"]
        if texts:
            return "\n".join(texts)
    return None


def judge(final_message):
    """Headless `claude` audit of a declared incompletion. Returns verdict text."""
    prompt = (
        "You are auditing one Claude Code turn that ended WITHOUT completing its "
        "task. Rules that can cause a LAZY incompletion: (2) don't be lazy — "
        "escalate to a stronger tool instead of retrying a weak one or giving up; "
        "(5) if WebFetch fails/403s, switch to Chrome DevTools MCP; (6) be "
        "proactive — don't idle waiting on an async result. Below is the turn's "
        "final message, which states why it stopped.\n\n"
        f"--- final message ---\n{final_message}\n--- end ---\n\n"
        "Decide: is the incompletion a VIOLATION of those rules (it could have "
        "escalated/continued but didn't), or OK (genuinely blocked, needs user "
        "input, or out of scope)? Reply with EXACTLY one line beginning with "
        "'VIOLATION:' or 'OK:' followed by a one-line reason."
    )
    try:
        env = dict(os.environ, SMART_JUDGE="1")
        r = subprocess.run(
            ["claude", "-p", "--model", JUDGE_MODEL, prompt],
            capture_output=True, text=True, encoding="utf-8", timeout=90, env=env,
        )
        return (r.stdout or "").strip()
    except Exception:
        return ""


def declared_incomplete(text):
    """True only if the LAST non-empty line is an actual incompletion
    declaration (starts with the marker) — not a mere mention of it mid-text.
    This stops replies that merely quote/document the marker from triggering."""
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    if not lines:
        return False
    last = lines[-1].lstrip("`*_>- ").strip()  # ignore markdown emphasis/quoting
    return last.startswith(NOT_DONE)


def main():
    # Recursion guard: skip entirely inside the judge's own headless session.
    if os.environ.get("SMART_JUDGE"):
        return

    try:
        data = json.load(sys.stdin)
    except Exception:
        data = {}

    text = data.get("last_assistant_message")
    if text is None:
        text = last_assistant_text(data.get("transcript_path", ""))

    # Audit only a real trailing incompletion declaration.
    if not declared_incomplete(text):
        return

    # Declared incompletion, but already audited once this turn -> don't loop.
    if data.get("stop_hook_active"):
        print(json.dumps({"systemMessage": "ℹ️ Task left incomplete (not re-audited)."}))
        return

    verdict = judge(text)
    if verdict.upper().startswith("VIOLATION"):
        print(json.dumps({"decision": "block", "reason":
            "Incompletion audit flagged a rule violation:\n" + verdict +
            "\nDon't stop on a lazy give-up — escalate/continue, then finish."}))
        return

    print(json.dumps({"systemMessage": "ℹ️ " + (verdict or "Task marked incomplete.")[:200]}))


if __name__ == "__main__":
    main()

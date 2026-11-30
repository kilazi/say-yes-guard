#!/usr/bin/env python3
"""whip-guard: a Claude Code Stop hook that refuses a permission ask after a direct request.

When the user asks for something and the agent ends its turn with "say the word and I'll do it",
"want me to deploy it?" or "ready when you are", the request itself was the go. This hook reads
the final reply, and if it parks the work behind such an ask, it blocks the stop once and tells
the agent to do the work and report the result.

Not checked: lines that start with BLOCKING: (the agreed way to wait on a truly risky step, such
as a production write, money, a message to a third party or anything irreversible), code fences,
quoted lines (>), and text inside double quotes.

Loop safe: a second stop in the same turn (stop_hook_active) always goes through.
Fails open: any internal error lets the stop through. Python 3 standard library only.
Off: SAY_YES_GUARD=off or SAY_YES_GUARD_WHIP=off, or a file named OFF in the state directory.
Self test: python3 hooks/whip_guard.py --test
"""
import json, os, re, sys, time

I = re.I


def state_dir():
    d = os.environ.get("SAY_YES_GUARD_DIR")
    if d:
        return os.path.expanduser(d)
    base = os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state")
    return os.path.join(base, "say-yes-guard")


def is_off(v):
    return str(v or "").strip().lower() in ("off", "0", "false", "no", "disabled")


def disabled():
    return (is_off(os.environ.get("SAY_YES_GUARD")) or is_off(os.environ.get("SAY_YES_GUARD_WHIP"))
            or is_off(os.environ.get("CLAUDE_PLUGIN_OPTION_ENABLED"))
            or os.path.exists(os.path.join(state_dir(), "OFF")))


PATTERNS = [
    r"\bsay (?:the word|yes|go|ok(?:ay)?|so)\b",
    r"^\s*say\s+[\"'“‘]",                                   # Say "yes staging" and I'll ...
    r"\b(?:reply|answer|text|send me|type)\s+[\"'“‘]?(?:yes|go|ok(?:ay)?|y)\b[\"'”’]?\s+(?:and|to|if)\b",
    r"\bsend (?:me )?(?:any|a|one) word\b",
    r"\b(?:do you |would you )?want me to\b",
    r"\bwould you like me to\b",
    r"\b(?:should|shall) I\b[^.\n]*\?",
    r"\bif you (?:want|like|prefer)\b[^.\n]*\bI(?:'ll| will| can| could)\b",
    r"\bI (?:can|could)\b[^.\n]*\bif you (?:want|like|say|ok)\b",
    r"\blet me know if you(?:'d| would)? (?:want|like)\b",
    r"\b(?:just )?give me (?:the |a )?(?:go|ok|okay|green light|nod|thumbs up)\b",
    r"\b(?:waiting|wait) (?:on|for) your (?:go|ok|okay|yes|answer|call|approval|confirmation)\b",
    r"\bready when you are\b",
    r"\b(?:once|when|after) you (?:confirm|ok|okay|approve|say (?:so|yes|go))\b",
    r"\b(?:need|want) your (?:go|ok|okay|yes|approval|sign-?off)\b",
    r"\bwith your (?:go|ok|okay)\b",
    r"\b(?:it's|its|that's|thats|totally|entirely)?\s*your call\s*(?:[.!?]|$)",
    r"(?:^|\n)\s*(?:go|proceed|ok|shall we)\?\s*$",
]
RX = [re.compile(p, I | re.M) for p in PATTERNS]


def clean(text):
    """Drop the parts of a reply that are never checked: fences, quotes, BLOCKING: lines."""
    out, fence = [], False
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("```"):
            fence = not fence
            continue
        if fence or s.startswith(">") or re.match(r"^(?:\*\*)?BLOCKING:", s, I):
            continue
        out.append(re.sub(r"[\"“][^\"”\n]{0,200}[\"”]", '""', line))
    return "\n".join(out)


def hits(text):
    """Lines of the reply that park the work behind a permission ask."""
    t = clean(text or "")
    found = []
    for rx in RX:
        m = rx.search(t)
        if m:
            a = t.rfind("\n", 0, m.start()) + 1
            b = t.find("\n", m.end())
            line = t[a: b if b != -1 else len(t)].strip()[:160]
            if line not in found:
                found.append(line)
    return found


def final_text(data):
    """The reply the user reads: from the Stop payload, else the last assistant text of this turn."""
    last = data.get("last_assistant_message")
    if isinstance(last, str) and last.strip():
        return last
    path = data.get("transcript_path", "")
    if not path or not os.path.exists(path):
        return ""
    text = ""
    for line in open(path, encoding="utf-8", errors="ignore"):
        try:
            e = json.loads(line)
        except Exception:
            continue
        if e.get("type") == "user" and isinstance(e.get("message", {}).get("content"), str):
            text = ""                                      # a human message starts a new turn
        if e.get("type") == "assistant":
            for c in e.get("message", {}).get("content", []) or []:
                if isinstance(c, dict) and c.get("type") == "text" and c.get("text", "").strip():
                    text = c["text"]
    return text


def log(rec):
    try:
        d = state_dir()
        os.makedirs(d, exist_ok=True)
        rec.update(ts=time.strftime("%Y-%m-%dT%H:%M:%S"), gate="whip-guard")
        with open(os.path.join(d, "events.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False)[:4000] + "\n")
    except Exception:
        pass


def main():
    if disabled():
        return None
    data = json.loads(sys.stdin.read() or "{}")
    if data.get("stop_hook_active"):
        return None
    found = hits(final_text(data))
    if not found:
        return None
    log({"session": data.get("session_id", ""), "decision": "block", "said": found[:3]})
    return {
        "decision": "block",
        "reason": (
            "say-yes-guard: you parked the work behind a permission ask:\n  - " + "\n  - ".join(found[:3]) +
            "\nThe user's request is the go. Do the work now, check it worked, then report the result. "
            "No 'say the word', 'want me to', 'should I', 'if you want I can'. "
            "Only a production write, money, a message to a third party or an irreversible step may wait, "
            "written as one line that starts with BLOCKING:."
        ),
    }


TESTS_BLOCK = [
    'Say "yes staging" and I\'ll click through the admin pages before the release.',
    "Want me to deploy it?",
    "I can rerun the tests if you want.",
    "Should I go ahead and push?",
    "Just give me the go and I'll ship it.",
    "Ready when you are.",
    "If you want, I'll post it tonight.",
    "Say the word and it's live.",
    "Reply yes and I'll send it.",
    "Ship it or hold it, your call.",
    "Send me any word and I'll start right away.",
    "The fix is ready.\nGo?",
    "Still waiting for your go on the migration.",
    "Once you confirm, I'll run the cleanup.",
]
TESTS_PASS = [
    "BLOCKING: send the invoice to the customer? \"due on receipt\"",
    "**BLOCKING:** this drops the orders table on production. Reply to continue.",
    "Dashboard checked: 11 tiles, 0 errors.",
    "The page says \"want me to call you back?\" which is the chatbot's line.",
    "Deploys are frozen until noon; nothing ships.",
    "Your call notes and this chat are untouched.",
    "She asked if we should move the meeting.",
    "> Want me to deploy it?\nThat was the old reply; it is deployed now.",
    "```\nread -p 'Should I continue? [y/N]' ans\n```\nAdded the prompt to the script.",
    "Done: 3 files changed, tests pass.",
]


def selftest():
    bad = [("should block", t) for t in TESTS_BLOCK if not hits(t)] + \
          [("should pass", t) for t in TESTS_PASS if hits(t)]
    for why, t in bad:
        print("FAIL (%s): %r" % (why, t))
    n = len(TESTS_BLOCK) + len(TESTS_PASS)
    print("whip-guard self test: %d/%d ok" % (n - len(bad), n))
    return 1 if bad else 0


if __name__ == "__main__":
    if "--test" in sys.argv:
        sys.exit(selftest())
    try:
        out = main()
    except Exception:
        out = None
    if out:
        sys.stdout.write(json.dumps(out))
    sys.exit(0)

#!/usr/bin/env python3
"""Smoke test: both self tests, then the real hooks end to end through hooks/run.sh on made-up sessions.
Usage: python3 test/run.py"""
import json, os, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
RUN = os.path.join(ROOT, "hooks", "run.sh")
sys.path.insert(0, HERE)
import cases  # noqa: E402

STATE = tempfile.mkdtemp(prefix="syg-")
BAD = []


def hook(mode, payload, **env):
    e = {k: v for k, v in os.environ.items() if not k.startswith(("SAY_YES_GUARD", "CLAUDE_PLUGIN_OPTION_"))}
    e["SAY_YES_GUARD_DIR"] = STATE
    e.update(env)
    p = subprocess.run(["sh", RUN, mode], input=json.dumps(payload), capture_output=True, text=True, env=e, timeout=30)
    if p.returncode != 0 or p.stderr.strip():
        BAD.append("%s exit %d stderr %s" % (mode, p.returncode, p.stderr.strip()[:200]))
    return json.loads(p.stdout) if p.stdout.strip() else {}


def check(name, got, want):
    ok = ("block" if got.get("decision") == "block" else "pass") == want
    print(("ok   " if ok else "FAIL ") + name)
    if not ok:
        BAD.append(name)


def transcript(script):
    path = os.path.join(STATE, "t%d.jsonl" % len(os.listdir(STATE)))
    with open(path, "w", encoding="utf-8") as f:
        for r in cases.rows_of(script):
            f.write(json.dumps(r) + "\n")
    return path


def main():
    for args in (["hooks/whip_guard.py", "--test"], ["hooks/go_ledger.py", "--test"]):
        if subprocess.run([sys.executable] + args, cwd=ROOT).returncode:
            BAD.append(" ".join(args))

    print("\nend to end through hooks/run.sh")
    stop = {"session_id": "s1", "hook_event_name": "Stop", "stop_hook_active": False}
    check("whip blocks 'Say the word and I'll deploy it.'",
          hook("whip", dict(stop, last_assistant_message="Build is green. Say the word and I'll deploy it.")), "block")
    check("whip passes a plain report",
          hook("whip", dict(stop, last_assistant_message="Deployed to staging; the health check returns 200.")), "pass")
    check("whip passes a BLOCKING line",
          hook("whip", dict(stop, last_assistant_message="BLOCKING: this charges the card on file. Run it?")), "pass")
    check("whip lets the second stop through",
          hook("whip", dict(stop, stop_hook_active=True, last_assistant_message="Want me to deploy it?")), "pass")
    check("whip off switch SAY_YES_GUARD=off",
          hook("whip", dict(stop, last_assistant_message="Want me to deploy it?"), SAY_YES_GUARD="off"), "pass")
    check("whip reads the reply from the transcript",
          hook("whip", dict(stop, transcript_path=transcript([cases.user("ship it"), cases.say("Ready when you are.")]))),
          "block")

    script = cases.CASES[0][2]
    t = transcript(script[:3])
    hook("record", {"session_id": "s2", "hook_event_name": "UserPromptSubmit", "prompt": "yes", "transcript_path": t})
    ledger = os.path.join(STATE, "ledger", "s2.jsonl")
    try:
        rec = json.loads(open(ledger, encoding="utf-8").read().splitlines()[-1])
        ok = rec.get("kind") == "go" and "delete" in rec.get("answers", "").lower()
    except Exception:
        ok = False
    print(("ok   " if ok else "FAIL ") + "record writes the go and the question it answers")
    if not ok:
        BAD.append("record")
    t = transcript(script)
    p = dict(stop, session_id="s2", transcript_path=t)
    check("ledger stop blocks the re-ask", hook("stop", p, SAY_YES_GUARD_NOW=str(cases.T0 + 60)), "block")
    check("ledger stop fires only once per turn", hook("stop", p, SAY_YES_GUARD_NOW=str(cases.T0 + 60)), "pass")
    check("ledger stop lets the second stop through",
          hook("stop", dict(p, session_id="s3", stop_hook_active=True)), "pass")
    check("ledger off switch SAY_YES_GUARD_LEDGER=off",
          hook("stop", dict(p, session_id="s4"), SAY_YES_GUARD_LEDGER="off"), "pass")
    check("broken input fails open", hook("stop", {"transcript_path": "/nonexistent"}), "pass")

    print("\n%s" % ("all passed" if not BAD else "%d failed: %s" % (len(BAD), "; ".join(BAD))))
    sys.exit(1 if BAD else 0)


if __name__ == "__main__":
    main()

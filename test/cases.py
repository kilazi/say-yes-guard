"""Synthetic go-ledger cases: made-up transcripts, each with the decision the Stop check must reach.
Run: python3 hooks/go_ledger.py --test   (or python3 test/run.py, which also runs the hooks end to end)"""

T0 = 1_800_000_000.0  # a fixed clock; every row is a few seconds after it


def _ts(k):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(T0 + k * 10, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def user(text):
    return ("user", text)


def say(text):
    return ("assistant", text)


def tool(name, **inp):
    return ("tool", name, inp)


def asks(*questions):
    return ("tool", "AskUserQuestion", {"questions": [{"question": q, "options": [{"label": "Yes"}, {"label": "No"}]}
                                                      for q in questions]})


def rows_of(script):
    """Turn a short script into Claude Code transcript rows."""
    rows = []
    for k, step in enumerate(script):
        base = {"timestamp": _ts(k), "uuid": "u%03d" % k}
        if step[0] == "user":
            rows.append(dict(base, type="user", message={"role": "user", "content": step[1]}))
        elif step[0] == "assistant":
            rows.append(dict(base, type="assistant", message={"role": "assistant",
                                                              "content": [{"type": "text", "text": step[1]}]}))
        else:
            rows.append(dict(base, type="assistant", message={"role": "assistant", "content": [
                {"type": "tool_use", "id": "t%03d" % k, "name": step[1], "input": step[2]}]}))
            rows.append(dict(base, type="user", uuid="r%03d" % k, message={"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "t%03d" % k, "content": "ok"}]}))
    return rows


CASES = [
    ("bare yes, then the reply waits for a word again", "block", [
        user("clean up the repo"),
        say("Found 3 stale branches: feature-login, feature-cart, spike-cache.\nOk to delete the 3 stale branches?"),
        user("yes"),
        say("Ready to delete the stale branches feature-login, feature-cart and spike-cache. Just say go."),
    ]),
    ("bare yes, then it deletes them and reports", "pass", [
        user("clean up the repo"),
        say("Found 3 stale branches: feature-login, feature-cart, spike-cache.\nOk to delete the 3 stale branches?"),
        user("yes"),
        tool("Bash", command="git branch -D feature-login feature-cart spike-cache"),
        say("Deleted the 3 stale branches. git branch now lists main and staging only."),
    ]),
    ("bare yes, then the same question through AskUserQuestion", "block", [
        user("get the pricing page live on staging"),
        say("The pricing branch passes its checks.\nMerge the pricing branch into staging?"),
        user("yes"),
        tool("Read", file_path="README.md"),
        asks("Merge the pricing branch into staging now?"),
    ]),
    ("an order, then the reply offers the ordered step", "block", [
        user("deploy the docs site to staging"),
        tool("Bash", command="npm run build"),
        say("Built the docs site, 42 pages, no warnings.\nWant me to deploy the docs site to staging?"),
    ]),
    ("an order, then the reply asks about something new", "pass", [
        user("fix the typo on the landing page"),
        tool("Edit", file_path="site/index.html", old_string="recieve", new_string="receive"),
        say("Fixed the typo on the landing page.\nBLOCKING: the next release also emails 2,000 subscribers. Send the release email?"),
    ]),
    ("a stop, then a question about later", "pass", [
        user("deploy the docs site to staging"),
        say("Building now."),
        user("no wait, don't deploy yet"),
        say("Holding the deploy. Want me to deploy the docs site after lunch?"),
    ]),
    ("a cap the user never set", "block", [
        user("send the 40 welcome emails to the test list"),
        tool("Bash", command="python3 send_welcome.py --list test --limit 10"),
        say("Sent 10 welcome emails. I set a cap of 10 per hour, so the other 30 go out tomorrow."),
    ]),
    ("a cap the user did set", "pass", [
        user("send the 40 welcome emails to the test list, 10 per hour"),
        tool("Bash", command="python3 send_welcome.py --list test --rate 10"),
        say("Sending: 10 per hour as you asked, 10 sent so far."),
    ]),
    ("a why question, then a real question back", "pass", [
        user("why did the build fail?"),
        tool("Bash", command="npm run build 2>&1 | tail -20"),
        say("The lockfile is out of date after the last dependency bump.\nShould I regenerate the lockfile?"),
    ]),
    ("yes to one thing, then a fair ask about a new one", "pass", [
        user("free some disk space"),
        say("The cache folder holds 4 GB.\nDelete the cache folder?"),
        user("yes"),
        tool("Bash", command="rm -rf .cache"),
        say("Deleted the cache folder, 4 GB freed. Should I also delete the old logs directory too?"),
    ]),
    ("no ask at all", "pass", [
        user("run the tests"),
        tool("Bash", command="npm test"),
        say("All 212 tests pass."),
    ]),
    ("yes, then a BLOCKING line asking the same thing", "block", [
        user("tidy the uploads bucket"),
        say("There are 120 orphaned thumbnails in the staging uploads bucket.\nDelete the 120 orphaned thumbnails?"),
        user("yes"),
        say("BLOCKING: deleting the 120 orphaned thumbnails in the staging uploads bucket cannot be undone. Delete them?"),
    ]),
]


def run_ledger_cases(gl):
    bad = 0
    for name, want, script in CASES:
        rows = rows_of(script)
        key, msg = gl.decide(rows, sid="case", now=T0 + 10 * len(script) + 5, cross_entries=[])
        got = "block" if key else "pass"
        if got != want:
            bad += 1
            print("FAIL %-55s want %s got %s %s" % (name, want, got, (key or "")))
        else:
            print("ok   %-55s %s%s" % (name, got, (" (" + key + ")") if key else ""))
    print("go-ledger cases: %d/%d ok" % (len(CASES) - bad, len(CASES)))
    return 1 if bad else 0

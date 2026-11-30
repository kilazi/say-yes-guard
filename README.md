# say-yes-guard
Stops your Claude Code agent from answering a direct request with "say yes and I'll do it", or asking again for a go you already gave.

![say-yes-guard blocking a permission ask and a re-ask](docs/hook.png)

The real hooks answering four made-up Stop events.

```
claude plugin marketplace add kilazi/say-yes-guard && claude plugin install say-yes-guard@say-yes-guard
```

Restart Claude Code. If a reply parks your request behind "want me to…?", "say the word" or "ready when you are", or asks again for something you already said yes to, the agent is sent back once to do it. A second stop goes through.
A line that starts with `BLOCKING:` (a production write, money, a message to someone else) may still wait. Needs python3. Off: `export SAY_YES_GUARD=off`.

## Why not a CLAUDE.md rule or a permission setting?
A "don't ask, just do it" line in CLAUDE.md is a request the agent can skip, and it does when it is unsure. Permission settings decide which tools may run; they cannot see a reply that asks you instead of running anything.
say-yes-guard runs no tools and calls no model. whip-guard is a regex check over the final reply that skips code, quotes and `BLOCKING:` lines. go-ledger records each message you send and the question it answered, then blocks a reply that asks for that same action again, waits for "any word" after your yes, or sets a limit you never gave.
Each check blocks at most once per turn and lets the stop through on any error, so it never traps a session.

Apache-2.0. Reusing it? Keep the NOTICE: credit kilazi/say-yes-guard.

More: https://kilazi.com/wiki/say-yes-guard/ · by kilazi

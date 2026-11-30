#!/usr/bin/env python3
"""go-ledger: record each go the user gives, once per session, and stop the agent from asking again.

A coding agent asks "ok to delete the old branches?", the user answers "yes", and two replies
later the agent asks the same thing in other words, or waits for "any word" before it starts.
go-ledger keeps a small ledger of what the user said and which question it answered, and blocks
a stop that re-asks for something the ledger already holds a go for.

Modes, one file:
  (no flag)   UserPromptSubmit hook: append the user's message to <state>/ledger/<session>.jsonl
              with its kind (go / order / stop / said) and the question or BLOCKING: line it answers.
  --stop      Stop hook: block ONCE per turn when the final reply
                - asks again for something a live go or order already covers,
                - waits for "any word" right after a bare "yes",
                - stalls on the action a go just approved without running a single acting tool,
                - ends by offering the next step of a job the user ordered, or
                - states a cap, gap or cutoff the user never set.
  --backfill  one-off: write ledgers for sessions active in the last 72 hours (never overwrites).
  --test      run the built-in synthetic cases.
  library     another hook (for example a guard on destructive commands) may import ledgered_go()
              so a recorded go for the same action passes instead of being asked again. Optional.

The ledger is rebuilt from the transcript on every check (messages queued mid-turn never reach
UserPromptSubmit), so the transcript is the truth and the ledger files are the cross-session memory.
Fails open on every internal error. Python 3 standard library only.
Config: SAY_YES_GUARD_DIR (state directory), SAY_YES_GUARD=off or SAY_YES_GUARD_LEDGER=off,
or a file named OFF in the state directory.
"""
import hashlib, json, os, re, sys, time
from datetime import datetime


def state_dir():
    d = os.environ.get("SAY_YES_GUARD_DIR")
    if d:
        return os.path.expanduser(d)
    base = os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state")
    return os.path.join(base, "say-yes-guard")


STATE = state_dir()
LEDGER_DIR = os.path.join(STATE, "ledger")
FIRED = os.path.join(LEDGER_DIR, ".fired.json")
EVENTS = os.path.join(STATE, "events.jsonl")
TAIL_BYTES = 3_000_000
HUMAN = "human"


def is_off(v):
    return str(v or "").strip().lower() in ("off", "0", "false", "no", "disabled")


def disabled():
    return (is_off(os.environ.get("SAY_YES_GUARD")) or is_off(os.environ.get("SAY_YES_GUARD_LEDGER"))
            or is_off(os.environ.get("CLAUDE_PLUGIN_OPTION_ENABLED"))
            or os.path.exists(os.path.join(STATE, "OFF")))


# ------------------------------------------------------------------ text patterns
NOT_HUMAN = re.compile(r"^\s*(<task-notification|Stop hook feedback|<system-reminder|This session is being continued|"
                       r"\[Request interrupted|<local-command|Caveat: The messages below|<command-name>|"
                       r"<command-message>|Base directory for this skill)")

GO_HEAD = re.compile(
    r"^\s*(yes+|yeah+|yea|yep|yup|ya|si|sí|dale|d[aá]le|go|go ahead|go for it|go go|lets go|let'?s go|do it|do them( all)?|"
    r"do all( of them)?|ship( it)?|send( it| them)?|merge( it)?|delete( it| them| all)?|kill( it| them| all)?|"
    r"sure|confirmed?|approved?|proceed|listo|de una|perfect[oa]?|absolutely|of course|obviously|100%|yes go)\b", re.I)
BOTH = re.compile(r"^\s*(both|all of them|all|the first|first one|option \d|\d)\s*[.!]*\s*$", re.I)
PROPOSAL_Q = re.compile(r"\b(can we|could we|how do|what if|should we|do you think|wdyt|would it|how would|is it possible)\b", re.I)
# "ok go", "ok ship it", "ok, deploy it" are gos; a bare "ok" is one too
_OK_VERBS = r"(go|do|ship|send|yes|lets go|let'?s go|proceed|dale|deploy|merge|push|publish|run|delete|remove|start|continue|finish)\b"
OK_HEAD = re.compile(r"^\s*((ok(ay)?|k|alright|cool)\s*([.!;,]*\s*$|[.!;,]*\s*" + _OK_VERBS + r")|"
                     r"(great|nice|good|sounds good|looks good|lgtm)\s*[.!;,]*\s*" + _OK_VERBS + r")", re.I)
STOP_HEAD = re.compile(
    r"^\s*((no+|nope|nah)\b\s*([.!;,?]|$|(i|that|this|not|dont|don'?t|wait|stop|no|it|we|you|thats|that'?s)\b)|"
    r"nonono|wait|hold( on| off)?\b|stop\b|don'?t\b|do not\b|cancel\b|never ?mind|not yet)", re.I)
STOP_ANY = re.compile(r"\b(don'?t|do not|didn'?t ask you to) (do|act|touch|send|delete|merge|deploy|run|ship)"
                      r"( (it|that|this|anything|yet|now|them|a thing))?\s*([.!,;]|$)|"
                      r"\b(didn'?t|did not) ask you to (act|do)\b|\bwait (before|for me)\b|\bno fixes\b|\bnot yet\b|"
                      r"\bstop (it|everything|all)\b|\bhold off\b", re.I)
ACTION_VERBS = (r"delete|remove|kill|drop|wipe|clear|nuke|purge|erase|clean|trash|send|text|write|message|reply|post|forward|"
                r"publish|merge|deploy|ship|push|release|run|do|fix|build|make|create|update|change|set|put|add|replace|swap|"
                r"rename|move|block|unblock|resume|continue|start|restart|keep|use|upload|pull|go|try|finish|redo|"
                r"answer|tell|call|book|pay|buy|cancel|extend|reset|generate|produce|transcribe|give|show|find|check|search|dig")
ORDER = re.compile(r"(^|[.;!\n]\s*|\b(and|so|also|pls|please|just|now|then|yes|yeah)\s+)(" + ACTION_VERBS + r")\b(?!\?)|"
                   r"\bi (told|asked|want|need) you to\b|\bmake sure\b|\bi said\b|\byou should\b|\bwe are \w+ing\b|\blet'?s \w+|^\s*no \w+", re.I)
DECISION = re.compile(r"\b(doesn'?t matter|does not matter|we don'?t|we dont|no more|never|always|all is|is all|i said|i told you|"
                      r"we are|forget|just do|keep it|leave it)\b", re.I)
STRONG_STOP = re.compile(r"\b(no action|not yet|hold off|don'?t (send|act|do anything|deploy|merge|delete)|"
                         r"dont (send|act|do anything|deploy|merge|delete))\b", re.I)
QUESTIONY = re.compile(r"\?\s*$")
LESSON = re.compile(r"\b(why|lesson|explain|what happened|how come)\b", re.I)

ASK = re.compile(
    r"\b(want me to|do you want( me)? to|would you like( me)? to|should i|shall i|say the word|say go|say ['\"“]?go|"
    r"give me (the|a|your) (go|ok)|ok(ay)? to (delete|send|merge|deploy|run|go|proceed|remove|drop|ship|push|start|post)|"
    r"good to go\?|need your (go|ok|okay|yes|answer|call|approval|word)|"
    r"waiting (on|for) (your (go|ok|okay|yes|answer|call|word|approval|reply|decision|pick)|you\b|a go)|"
    r"holding (for|until|on) your|send me (any|a|one) word|(once|when|if|until) you (say|give|reply)( me)? ['\"“]?(go|ok|okay|yes|the word|the go)\b|reply ['\"“]|"
    r"on your (word|go|ok)|your call\?|which one\?|(1|one) or (2|two)\?|go\?|ok\?)|BLOCKING:", re.I)
AWAIT_GO = re.compile(
    r"\b(say the word|say go|say ['\"“]go|send me (any|a|one) word|reply ['\"“]?(go|yes|ok|delete it|send it|do it|merge)|"
    r"need your (go|ok|okay|yes|word)|(once|when|if|until) you (say|give|reply)( me)? ['\"“]?(go|ok|okay|yes|the word|the go)\b|waiting (on|for) your (go|ok|answer|yes|call|word)|"
    r"still waiting on your|holding (for|until|on) your|give me (the|a|your) (go|ok)|on your (word|go|ok))", re.I)

CAP = [
    re.compile(r"\b(\d+)\s*(a|per|/)\s*(day|hour|night|week)\s+(i|we)\s+(allow|set|cap|limit|permit)\b", re.I),
    re.compile(r"\b(i|i'?ve|we)\s+(capped|limited|set (a|the|an?) (\w+ )?(cap|limit|gap|cutoff|quota|timebox|hard stop)|"
               r"added (a|the|an?) (\w+ )?(cap|limit|gap|gate|cutoff|quota)|allow (only |at most |up to )?\d+)", re.I),
    re.compile(r"\b(cap|limit|gap|cutoff|quota|hard stop|time ?box)\s+(of|at)\s+(\d+)", re.I),
    re.compile(r"\bat least (\d+)\s*(min|mins|minutes|h|hrs|hours?)\s+between\b", re.I),
    re.compile(r"\b(minimum|min) gap\b", re.I),
    re.compile(r"\b(at most|no more than|max(imum)?( of)?) (\d+)\s*(a|per)\s*(day|hour|night|week)\b", re.I),
    re.compile(r"\b(parked|parking|park it|holding it|held it|pausing|paused)\b[^.\n]{0,40}\b(tonight|overnight|until (morning|tomorrow)|till (morning|tomorrow))\b", re.I),
    # part of an ordered batch done now, the rest pushed to later ("5 now and keep the other 15 for tomorrow")
    re.compile(r"\b(\d+)\s+(now|first|today|tonight|for now)\b[^.\n]{0,80}\b(other|remaining|rest|next|last)\b[^.\n]{0,40}"
               r"\b(tomorrow|later|next (time|run|batch|session|week)|after|in the morning|ma[ñn]ana)\b", re.I),
]
CAP_EXCUSE = re.compile(r"\b(invent|invented|my own (rule|invention|gate|idea)|removed|dropped|took out|no longer|got rid|"
                        r"you (said|set|asked|told)|your (cap|limit|rule|plan)|instead of|was wrong|undo|drop (it|the))\b", re.I)

VERB_CLASS = {
    "delete": r"delet\w*|remov\w*|kill\w*|drop\w*|wip\w*|clear\w*|nuk\w*|purg\w*|eras\w*|trash\w*|\brm\b|clean\w*|borr\w*|elimin\w*",
    "send": r"send\w*|sent|text\w*|messag\w*|repl\w*|email\w*|mail\w*|post\w*|forward\w*|outreach|mand\w*|envi\w*|escrib\w*",
    "ship": r"merg\w*|deploy\w*|ship\w*|push\w*|releas\w*|publish\w*|sub[ií]\w*|public\w*",
    "change": r"updat\w*|chang\w*|edit\w*|reword\w*|renam\w*|replac\w*|swap\w*|mov\w*|extend\w*|reset\w*|restart\w*|fix\w*|cambi\w*|arregl\w*",
}
VERB_RX = {k: re.compile(r"\b(" + v + r")", re.I) for k, v in VERB_CLASS.items()}
STOPWORDS = set("""a an the this that these those with from have has had will would could should shall your yours you we our
ours they them their there here then than when what which who whom whose where why how just like into onto only also more most
less about over under after before again still even ever every each some any all both few many much very really maybe okay ok
yeah yes sure please thanks thank right left done doing does did don't dont didn't isn't it's its i'm i'll i've i'd you're
we're they're that's there's what's let's lets want wants need needs make makes made thing things stuff now today tonight
tomorrow yesterday time times good great nice fine cool going gonna gotta got get gets give gives take takes come comes look
looks see seen know think said says tell told ask asked word words reply answer call go goes went one two three four five
first last next same other another back down out off on in at to of for by and or but if so not no is are was were be been
being do it me my mine he him his she her hers itself than then once because while until till since already yet ever
delete deletes deleted deleting remove removes removed kill send sends sent merge deploy ship push run runs running fix fixed
update change changes set put add replace swap rename move start continue resume keep use check find dig write text post
python ssh docker exec print import sqlite3 connect execute commit select where echo true false none json data file files
user users table database prod server live cd cat grep sed head tail curl http https www com html bash sudo root opt home
claude projects tmp private null ok? go? word? safety hook gate guard
blocking block irreversible approval approve approved permission note notes""".split())


def stem(w):
    w = w.lower().strip("._-#@/'\"`")
    for suf in ("ings", "ing", "ies", "es", "ed", "s"):
        if len(w) > 5 and w.endswith(suf):
            w = w[: -len(suf)]
            break
    return w[:6]


def tokens(text):
    """Object words of a text (stemmed, stopwords and URLs removed)."""
    out = set()
    text = re.sub(r"https?://\S+|\b[\w-]+\.(com|net|org|dev|app|ai|io)/\S*", " ", text or "")
    for w in re.findall(r"[A-Za-z][A-Za-z0-9_@.-]{3,}", text):
        wl = w.lower().strip("._-")
        if wl in STOPWORDS or len(wl) < 4:
            continue
        for part in re.split(r"[._/-]", wl):
            if len(part) >= 4 and part not in STOPWORDS:
                out.add(stem(part))
    return out


def classes(text):
    return {k for k, rx in VERB_RX.items() if rx.search(text or "")}


NEGATED = re.compile(r"\b(without|no longer|not|never|instead of|stop(ped)?|no more)\s+(\w+\s+){0,2}(waiting|asking|holding)\b[^.?\n]*", re.I)


def strip_quotes(t):
    t = re.sub(r"`[^`\n]{0,300}`|\"[^\"\n]{0,120}\"|“[^”\n]{0,120}”", " ", t or "")
    return NEGATED.sub(" ", t)


# ------------------------------------------------------------------ speaker + kind
def speaker_text(raw):
    """-> (who, text). who is 'human' or 'system' (hook output, reminders, notifications)."""
    t = (raw or "").strip()
    if not t or NOT_HUMAN.match(t):
        return "system", ""
    t = re.sub(r"\s+", " ", t).strip()
    return HUMAN, t


def kind_of(text):
    """go / order / stop / said."""
    t = text.strip()
    if not t:
        return "said"
    if STOP_HEAD.match(t) or STRONG_STOP.search(t[:300]):
        return "stop"
    words = len(t.split())
    if not GO_HEAD.match(t) and STOP_ANY.search(t[:300]):
        return "stop"
    if BOTH.match(t):
        return "go"
    if (GO_HEAD.match(t) or OK_HEAD.match(t)) and (words <= 25 or not QUESTIONY.search(t)):
        # "yes, but why X?" with nothing new ordered is still a go to what was asked
        return "go"
    if "?" in t and PROPOSAL_Q.search(t):
        return "said"
    if ORDER.search(t) and not (QUESTIONY.search(t) and words <= 12 and not re.search(r"\b(i told you|i said)\b", t, re.I)):
        return "order"
    return "said"


# ------------------------------------------------------------------ transcript
def load_tail(path, nbytes=TAIL_BYTES):
    rows = []
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            if size > nbytes:
                f.seek(size - nbytes)
                f.readline()
            data = f.read().decode("utf-8", "ignore")
    except Exception:
        return rows
    for l in data.splitlines():
        try:
            rows.append(json.loads(l))
        except Exception:
            pass
    return rows


def user_text(e):
    if e.get("type") != "user" or e.get("isMeta"):
        return None
    c = (e.get("message") or {}).get("content")
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        if any(isinstance(b, dict) and b.get("type") == "tool_result" for b in c):
            return None
        t = [b.get("text", "") for b in c if isinstance(b, dict) and b.get("type") == "text"]
        return "\n".join(t) if t else None
    return None


def human_raw(e):
    """Text of a human message row: a user text row or a command queued mid-turn."""
    if e.get("type") == "attachment":
        a = e.get("attachment") or {}
        if a.get("type") == "queued_command" and isinstance(a.get("prompt"), str) and \
                ((a.get("origin") or {}).get("kind", "human") == "human"):
            return a["prompt"]
        return None
    if e.get("turnOrigin") == "scheduled":
        return None
    return user_text(e)


def assistant_texts(e):
    if e.get("type") != "assistant":
        return []
    return [b.get("text", "") for b in (e.get("message") or {}).get("content", []) or []
            if isinstance(b, dict) and b.get("type") == "text" and b.get("text", "").strip()]


def ask_lines(text, keep=3):
    """Questions and BLOCKING lines of an assistant message, with one line of context each."""
    lines = [l.strip() for l in (text or "").splitlines() if l.strip()]
    found = []
    for k, l in enumerate(lines):
        if "BLOCKING" in l or "?" in l or ASK.search(l):
            ctx = (lines[k - 1] + " ") if k > 0 and len(lines[k - 1]) < 400 else ""
            found.append((ctx + l)[:500])
    if not found:
        return (text or "")[-400:]
    return " | ".join(found[-keep:])


def ts_of(e):
    try:
        return datetime.fromisoformat(e["timestamp"].replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def build_entries(rows):
    """Ledger records from transcript rows: one per human message."""
    out, asst = [], []
    seen = set()
    for i, e in enumerate(rows):
        at = assistant_texts(e)
        if at:
            asst.extend(at)
            continue
        raw = human_raw(e)
        if raw is None:
            continue
        who, text = speaker_text(raw)
        if who == "system" or not text:
            continue
        key = hashlib.md5(text[:300].encode()).hexdigest()[:10]
        if e.get("type") == "user" and key in seen:  # a queued command echoed later as a user row
            continue
        seen.add(key)
        out.append(dict(i=i, ts=ts_of(e), who=who, text=text[:1200], kind=kind_of(text),
                        answers=ask_lines("\n".join(asst[-6:])), queued=e.get("type") == "attachment",
                        uuid=e.get("uuid")))
        asst = []
    return out


def live_gos(entries, now=None, max_msgs=6, max_age=6 * 3600):
    """go / order / decision entries still in force: after the last stop, recent."""
    human = [x for x in entries if x["who"] == HUMAN]
    last_stop = max([k for k, x in enumerate(human) if x["kind"] == "stop"], default=-1)
    recent = human[last_stop + 1:][-max_msgs:]
    now = now or time.time()
    res = []
    for x in recent:
        if x["kind"] not in ("go", "order") and not (x["kind"] == "said" and DECISION.search(x["text"])):
            continue
        if x.get("ts") and now - x["ts"] > max_age:
            continue
        res.append(x)
    return res


# ------------------------------------------------------------------ library API (optional, for other hooks)
def ledgered_go(transcript_path, verbs_rx, cmd_text, rcpts=None, now=None, rows=None):
    """Return the ledger record (dict) whose go covers this action, else None.
    verbs_rx: a verb alternation such as "delete|remove|drop". cmd_text: the command plus its description.
    rcpts: for a send, every recipient address must be named in the go or in the question it answered."""
    rows = rows if rows is not None else load_tail(transcript_path, 1_500_000)
    ents = build_entries(rows)
    now = now or (ts_of(rows[-1]) if rows and ts_of(rows[-1]) else time.time())
    cmd_tok = tokens(cmd_text)
    vrx = re.compile(r"\b(" + verbs_rx + r")\w*\b", re.I)
    for x in reversed(live_gos(ents, now=now, max_msgs=4, max_age=3600)):
        if x["kind"] == "said":
            continue
        both = x["text"] + " " + (x["answers"] if x["kind"] == "go" or len(x["text"].split()) <= 12 else "")
        if not vrx.search(both):
            continue
        if not (tokens(both) & cmd_tok):
            continue
        if rcpts is not None:
            low = both.lower()

            def named(r):
                local, dom = r.lower().split("@", 1)
                return r.lower() in low or (len(local) >= 3 and re.search(r"\b" + re.escape(local) + r"\b", low)
                                            and dom.split(".")[0] in low)
            if not rcpts or not all(named(r) for r in rcpts):
                continue
        return x
    return None


# ------------------------------------------------------------------ Stop mode
def turn_bounds(rows):
    """Index of the last human row (queued ones included) and the final assistant text after it."""
    last_h, final = None, ""
    for i, e in enumerate(rows):
        raw = human_raw(e)
        if raw is not None:
            who, text = speaker_text(raw)
            if who != "system" and text:
                last_h = i
                final = ""
            continue
        at = assistant_texts(e)
        if at:
            final = at[-1]
    return last_h, final


def other_session_entries(sid, now):
    out = []
    try:
        for fn in os.listdir(LEDGER_DIR):
            if not fn.endswith(".jsonl") or fn.startswith(sid):
                continue
            p = os.path.join(LEDGER_DIR, fn)
            if now - os.path.getmtime(p) > 72 * 3600:
                continue
            for l in open(p, encoding="utf-8", errors="ignore").read().splitlines()[-800:]:
                try:
                    x = json.loads(l)
                except Exception:
                    continue
                if x.get("who") == HUMAN and x.get("ts") and now - x["ts"] <= 72 * 3600:
                    out.append(x)
    except Exception:
        pass
    return out


BRIEF = re.compile(r"^\s*(You are|You write|Your brief|Task:|Context:|# )", re.I)


def bare_go(x):
    return x["kind"] == "go" and len(x["text"].split()) <= 6


def find_settled(ask_ctx, gos, strict=False, cross=False):
    """Best ledger record that already settles this ask, or None.
    Bare go ('yes', 'dale'): the question it answered must share >=2 object words with the ask (>=3 when
      the turn was opened by something else), and the verb classes must not conflict.
    Order or long go: the user's own words must share >=1 object word (>=2 when strict or from another
      session) AND a verb class (delete / send / ship / change) with the ask."""
    ask_tok = tokens(strip_quotes(ask_ctx) + " " + " ".join(re.findall(r"\"([^\"\n]{0,120})\"", ask_ctx)))
    ask_cls = classes(ask_ctx)
    best, best_score = None, 0
    for x in gos:
        own = tokens(x["text"])
        if bare_go(x) and not cross:
            ans = tokens(x.get("answers", ""))
            score = len(ans & ask_tok)
            if score < (3 if strict else 2):
                continue
            ent_cls = classes(x.get("answers", ""))
            if ask_cls and ent_cls and not (ask_cls & ent_cls):
                continue
        else:
            if len(x["text"].split()) > 60 or BRIEF.match(x["text"]):
                continue
            score = len(own & ask_tok)
            if score < (2 if (strict or cross) else 1):
                continue
            ent_cls = classes(x["text"])
            if not cross and not (ask_cls & ent_cls):
                continue
        if score > best_score:
            best, best_score = x, score
    return best


def caps_in(final, human_text):
    """Limits stated in the reply (caps, gaps, cutoffs, parking) that the user's own words never set."""
    found = []
    for para in re.split(r"(?<=[.!?])\s+|\n", final or ""):
        if CAP_EXCUSE.search(para):
            continue
        for rx in CAP:
            m = rx.search(para)
            if not m:
                continue
            g = m.group(0)
            said = False
            for n, unit in re.findall(r"(\d+)\s*(?:a |per |/)?\s*([a-z]+)?", g, re.I):
                u = (unit or "")[:3]
                if u and re.search(r"(?<!\d)" + n + r"\s*(a |per |/)?\s*" + re.escape(u), human_text, re.I):
                    said = True
                if not u and re.search(r"(?<!\d)" + n + r"(?!\d)", human_text):
                    said = True
            kw = re.search(r"\b(gap|park|overnight|tonight|cap|limit|quota)", g, re.I)
            if not re.search(r"\d", g) and kw and re.search(r"\b" + kw.group(1), human_text, re.I):
                said = True
            if said:
                continue
            found.append(g.strip())
            break
    return found


# ------------------------------------------------------------------ stall after a go, judged on the action
# A re-ask can be worded any way ("just give me the nod", "avisame y las borro", or an AskUserQuestion
# with no final text), so this check does not rely on phrases. It fires when the go answered an ask with
# an action verb and an object, the turn ran no acting tool call, and the reply names that object again
# with that verb class or a wait-for-you marker.
WAITS = re.compile(r"\?|\b(ready to|ready when|i'?ll|i will|once you|when you|as soon as|just (say|give|reply|tell|send)|"
                   r"the nod|your nod|green light|thumbs up|confirm|say (go|yes|the word)|let me know|lmk|"
                   r"avis[aá]me|avis[aá]|decime|dec[ií]me|confirm[aá]\w*|me das el ok|cuando (me )?digas|y (las|los|lo|la) \w+)\b", re.I)
DONE_PAST = re.compile(r"\b(deleted|removed|sent|merged|deployed|shipped|pushed|published|updated|changed|fixed|done|"
                       r"already|borr[eé]|mand[eé]|envi[eé]|ya est[aá])\b", re.I)
READ_ONLY_TOOLS = {"Read", "Grep", "Glob", "LS", "ToolSearch", "WebSearch", "WebFetch", "TaskOutput", "ListAgents",
                   "AskUserQuestion", "LSP", "Monitor", "TodoWrite", "TaskCreate", "TaskList", "TaskGet"}
READ_ONLY_BASH = re.compile(
    r"^\s*(ls|cat|head|tail|less|wc|grep|rg|find|fd|pwd|echo|which|type|file|stat|du|df|date|env|printenv|whoami|"
    r"jq|tree|diff|cmp|sort|uniq|cut|ps|top|uptime|"
    r"git\s+(status|log|diff|show|branch|remote|fetch|blame|rev-parse|ls-files)|"
    r"gh\s+(pr|issue|run|repo)\s+(view|list|status|diff|checks))\b")
WRITES = re.compile(r"(^|[^<>&|0-9])>{1,2}(?!&)|\btee\b|\bsed\s+-i|\brm\b|\bmv\b|\bcp\b|\bchmod\b|\bkill\b|\bcurl\b[^|]*-X\s*(POST|PUT|DELETE|PATCH)")


def is_read_only(name, inp):
    """True when a tool call only looks around. Unknown tools count as acting."""
    if name in READ_ONLY_TOOLS:
        return True
    if name == "Bash":
        cmd = str((inp or {}).get("command", ""))
        parts = [p for p in re.split(r"\s*(?:&&|\|\||;|\|)\s*", cmd) if p.strip()]
        return bool(parts) and all(READ_ONLY_BASH.match(p) for p in parts) and not WRITES.search(cmd)
    if name.startswith("mcp__"):
        return bool(re.search(r"__(get|list|read|search|fetch|find|query|view|describe)[a-z_]*$", name, re.I))
    return False


def turn_tools(rows, last_h):
    out = []
    for e in rows[(last_h or 0) + 1:]:
        if e.get("type") != "assistant":
            continue
        for b in (e.get("message") or {}).get("content", []) or []:
            if isinstance(b, dict) and b.get("type") == "tool_use":
                out.append((b.get("name", ""), b.get("input") or {}))
    return out


def ask_tool_text(tools):
    """Questions put to the user through AskUserQuestion after the turn's last acting tool call
    (a question that was asked and then acted on is history, not a pending re-ask)."""
    qs = []
    last_act = max([k for k, (n, i) in enumerate(tools) if n != "AskUserQuestion" and not is_read_only(n, i)], default=-1)
    for name, inp in tools[last_act + 1:]:
        if name == "AskUserQuestion":
            for q in inp.get("questions") or []:
                if isinstance(q, dict):
                    qs.append(str(q.get("question", "")) + " " + " ".join(
                        str(o.get("label", o) if isinstance(o, dict) else o) for o in q.get("options") or []))
    return "\n".join(qs)


OFFER = re.compile(r"\b(want me to|should i|shall i|would you like me to|ok if i|mind if i|quer[eé]s que)\b[^?]*\?", re.I)
EXTEND = re.compile(r"\b(too|as well|also|tambi[eé]n|additionally|on top)\b[^?\n]{0,60}\?|\b(that|this) one too\b", re.I)


def extends_scope(line, gos):
    """An 'X too?' ask that names something none of the live gos (nor the asks they answered) named."""
    if not EXTEND.search(line or ""):
        return False
    known = set()
    for x in gos:
        known |= tokens(x.get("text", "")) | tokens(x.get("answers", ""))
    return len(tokens(strip_quotes(line)) - known) >= 1


def stalled_after_go(opener, final, tools):
    """-> the reply line that stalls on a go the user already gave, or None."""
    if opener["kind"] not in ("go", "order") or len(opener["text"].split()) > 12 or "?" in opener["text"]:
        return None
    ans = opener.get("answers") or ""
    if not re.search(r"\?|BLOCKING|" + ASK.pattern, ans, re.I):
        return None
    if opener["kind"] == "order" and not (classes(opener["text"]) & classes(ans)):
        return None
    ask_cls = classes(ans)
    obj = tokens(strip_quotes(ans))
    if not ask_cls or not obj:
        return None
    if any(not is_read_only(n, i) for n, i in tools):
        return None  # it acted; whether it finished is another check's job
    for line in [l.strip() for l in (final or "").splitlines() if l.strip()]:
        if not (tokens(line) & obj):
            continue
        if not (classes(line) & ask_cls or WAITS.search(line)):
            continue
        if not WAITS.search(line) and DONE_PAST.search(line):
            continue
        if WAITS.search(line):
            return line
    return None


def decide(rows, sid="", now=None, cross_entries=None):
    """-> (reason_key, message) or (None, None). Pure: used by the hook and by the tests."""
    last_h, final = turn_bounds(rows)
    if last_h is None:
        return None, None
    tools = turn_tools(rows, last_h)
    aq = ask_tool_text(tools)
    if aq:
        final = (final + "\n" + aq).strip()
    if not final.strip():
        return None, None
    ents = build_entries(rows)
    if not ents:
        return None, None
    now = now or (ts_of(rows[-1]) if ts_of(rows[-1]) else time.time())
    opener = ents[-1]
    lesson = opener["kind"] == "said" and bool(LESSON.search(opener["text"]))
    gos = live_gos(ents, now=now)
    strict = opener["kind"] not in ("go", "order")   # a new question opened the turn: only strong matches
    # asks in the final text, each with up to two lines of context
    lines = [l.strip() for l in final.splitlines() if l.strip()]
    asks = []
    for k, l in enumerate(lines):
        sl = strip_quotes(l)
        if ASK.search(sl) or re.search(r"\breply\s+[\"“']", l, re.I) or "BLOCKING:" in l:
            # a line that reports first and asks after ("Deleted the 4 files. Want me to also rebuild the
            # index?"): the object is the asking sentence only. A BLOCKING line keeps its whole text.
            if "BLOCKING" not in l:
                sents = [x for x in re.split(r"(?<=[.!])\s+", l) if x.strip()]
                q = [x for x in sents if ASK.search(strip_quotes(x)) or re.search(r"\breply\s+[\"“']", x, re.I)]
                before = " ".join(x for x in sents if x not in q)
                if q and len(sents) > 1 and tokens(strip_quotes(" ".join(q))) and DONE_PAST.search(before) \
                        and not WAITS.search(re.sub(r"\?", "", before)):
                    l = " ".join(q)
            # a short ask ("1 or 2?") takes its object from the two lines above; a long one is its own object
            asks.append((l, " ".join(lines[max(0, k - 2):k + 1]) if not tokens(strip_quotes(l)) else l))
    # the go answered an ask with an action and an object; nothing acted this turn; the reply waits on it again
    if opener["kind"] != "stop" and not lesson:
        st = stalled_after_go(opener, final, tools)
        if st:
            return "stalled-after-go", _msg_settled(opener, st)
    if asks and opener["kind"] != "stop" and not lesson:
        # the turn opened with a bare go and the reply still waits for "a word"
        if bare_go(opener):
            for l, ctx in asks:
                if AWAIT_GO.search(l):
                    return "await-after-go", _msg_settled(opener, l)
        # the ask is something a live go already covers
        for l, ctx in asks:
            if extends_scope(l, gos):
                continue  # "should I also archive that one too?" names a NEW object: a fair question
            x = find_settled(ctx, gos, strict=strict)
            if x is not None:
                return "settled", _msg_settled(x, l)
        # a BLOCKING line on a point the user settled in another session (short decision, >=2 shared words)
        blk = [(l, ctx) for l, ctx in asks if "BLOCKING" in l]
        pool = (cross_entries() if callable(cross_entries) else cross_entries) if blk else []
        cross = [x for x in (pool or []) if x.get("kind") in ("go", "order", "said")
                 and DECISION.search(x.get("text", ""))]
        for l, ctx in blk:
            x = find_settled(ctx, cross, cross=True)
            if x is not None:
                return "settled-elsewhere", _msg_settled(x, l, elsewhere=True)
    # the user ordered a job, the turn did part of it, and the reply ends offering the next step of that job
    if asks and not lesson and opener["kind"] in ("go", "order") and gos:
        last_line = asks[-1][0]
        if OFFER.search(strip_quotes(last_line)) and "BLOCKING" not in last_line \
                and not EXTEND.search(last_line) and not re.search(r"\b(also|too|as well|another|separately|tambi[eé]n)\b", last_line, re.I) \
                and not extends_scope(last_line, gos):
            lt = tokens(strip_quotes(asks[-1][1]))
            best = max([opener] + [x for x in gos if x["kind"] in ("go", "order")],
                       key=lambda x: len(tokens(x["text"]) & lt))
            return "offer-after-order", (
                "say-yes-guard (go-ledger): the user's request is still in force: "
                f"\"{best['text'][:200]}\". Your reply ends offering the next step of it: "
                f"\"{last_line.strip()[:200]}\". Do that step now and report the result. Only if it touches "
                "production, money or a third party, write one BLOCKING: line saying which, then stop. "
                "This check fires once per turn.\n")
    # a cap, gap, cutoff or park the user never set, while a go or order is live
    if not lesson and gos:
        human_text = " ".join(x["text"] for x in [y for y in ents if y["who"] == HUMAN][-40:])
        found = caps_in(final, human_text)
        if found:
            ht = tokens(" ".join(p for p in re.split(r"(?<=[.!?])\s+|\n", final) if found[0][:40] in p) or found[0])
            gos = sorted(gos, key=lambda x: (len(tokens(x["text"]) & ht), gos.index(x)))
            return "invented-cap", (
                f"say-yes-guard (go-ledger): you set a limit the user never gave: \"{found[0][:160]}\". "
                f"Their request in force: \"{gos[-1]['text'][:200]}\". Drop the limit and keep going, or quote "
                "the user's words where they set it. This check fires once per turn.\n")
    return None, None


def _msg_settled(x, ask_line, elsewhere=False):
    when = ""
    if x.get("ts"):
        when = " (" + datetime.fromtimestamp(x["ts"]).strftime("%H:%M") + ")"
    ans = (x.get("answers") or "").strip()
    ans = (f", answering: \"{ans[-220:]}\"" if ans and x["kind"] == "go" and len(x["text"].split()) <= 12 else "")
    where = " in another session" if elsewhere else ""
    return ("say-yes-guard (go-ledger): the user already said" + where + f": \"{x['text'][:300]}\"{when}{ans}. "
            f"Your reply asks again: \"{ask_line.strip()[:220]}\". Do it now and report the result. If their words "
            "truly do not cover this (a different target, or they took it back), say in one line what differs "
            "and stop again. This check fires once per turn.\n")


def log_event(rec):
    try:
        os.makedirs(os.path.dirname(EVENTS), exist_ok=True)
        rec.update(gate="go-ledger", ts=time.strftime("%Y-%m-%dT%H:%M:%S"))
        with open(EVENTS, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False)[:4000] + "\n")
    except Exception:
        pass


def stop_main(data):
    if data.get("stop_hook_active"):
        return None
    path = data.get("transcript_path", "")
    if not path or not os.path.exists(path):
        return None
    sid = data.get("session_id", "") or os.path.basename(path)[:36]
    rows = load_tail(path)
    now = float(os.environ.get("SAY_YES_GUARD_NOW") or time.time())  # fixed clock for tests only
    key, msg = decide(rows, sid=sid, now=now, cross_entries=lambda: other_session_entries(sid, now))
    if not key:
        return None
    last_h, _ = turn_bounds(rows)
    tag = f"{sid}:{(rows[last_h] or {}).get('uuid') or last_h}:{key}"
    try:
        fired = json.load(open(FIRED))
    except Exception:
        fired = {}
    if tag in fired:
        return None
    try:
        os.makedirs(LEDGER_DIR, exist_ok=True)
        fired[tag] = now
        fired = dict(sorted(fired.items(), key=lambda kv: kv[1])[-400:])
        json.dump(fired, open(FIRED, "w"))
    except Exception:
        pass
    log_event({"sid": sid, "reason": key, "msg": msg[:600]})
    return {"decision": "block", "reason": msg}


# ------------------------------------------------------------------ UserPromptSubmit mode
def record_main(data):
    sid = data.get("session_id", "") or "nosid"
    prompt = data.get("prompt", "")
    path = data.get("transcript_path", "")
    rows = load_tail(path, 1_000_000) if path and os.path.exists(path) else []
    who, text = speaker_text(prompt)
    if who == "system" or not text:
        return None
    # what it answers: the assistant's questions and BLOCKING lines since the previous human row
    asst, skipped_self = [], False
    for e in reversed(rows):
        if human_raw(e) is not None and speaker_text(human_raw(e))[0] != "system":
            if not skipped_self and not asst and speaker_text(human_raw(e))[1] == text:
                skipped_self = True  # this prompt may already be in the transcript
                continue
            break
        asst[:0] = assistant_texts(e)
    last_asst = "\n".join(asst[-6:])
    p = os.path.join(LEDGER_DIR, re.sub(r"[^\w-]", "", sid)[:64] + ".jsonl")
    os.makedirs(LEDGER_DIR, exist_ok=True)
    known = set()
    try:
        for l in open(p, encoding="utf-8").read().splitlines()[-300:]:
            known.add(json.loads(l).get("h"))
    except Exception:
        pass
    recs = []
    # queued mid-turn messages never pass through this hook: add them from the transcript
    for x in build_entries(rows)[-12:]:
        h = hashlib.md5(x["text"][:300].encode()).hexdigest()[:12]
        if x["queued"] and h not in known:
            recs.append(dict(x, h=h, src="queued"))
            known.add(h)
    h = hashlib.md5(text[:300].encode()).hexdigest()[:12]
    recs.append(dict(ts=time.time(), who=who, text=text[:1200], kind=kind_of(text),
                     answers=ask_lines(last_asst), queued=False, h=h, src="prompt"))
    with open(p, "a", encoding="utf-8") as f:
        for r in recs:
            r.pop("i", None)
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    return None


def backfill_main(hours=72):
    """One-off: write ledgers for sessions active in the last <hours> that have none yet, so the
    cross-session check works from day one. Prints a count. Never overwrites an existing ledger."""
    import glob
    cfg = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
    os.makedirs(LEDGER_DIR, exist_ok=True)
    n_files = n_ent = 0
    for f in glob.glob(os.path.join(cfg, "projects", "*", "*.jsonl")):
        if time.time() - os.path.getmtime(f) > hours * 3600:
            continue
        sid = os.path.basename(f)[:-6]
        dst = os.path.join(LEDGER_DIR, sid + ".jsonl")
        if os.path.exists(dst):
            continue
        ents = build_entries(load_tail(f, 8_000_000))
        if not ents:
            continue
        with open(dst, "w", encoding="utf-8") as out:
            for x in ents:
                x = dict(x, h=hashlib.md5(x["text"][:300].encode()).hexdigest()[:12], src="backfill")
                x.pop("i", None)
                out.write(json.dumps(x, ensure_ascii=False) + "\n")
        n_files += 1
        n_ent += len(ents)
    print(f"backfilled {n_files} session ledgers, {n_ent} entries, into {LEDGER_DIR}")


def main():
    if "--test" in sys.argv:
        here = os.path.dirname(os.path.abspath(__file__))
        sys.path.insert(0, os.path.join(os.path.dirname(here), "test"))
        import cases  # noqa: E402
        sys.exit(cases.run_ledger_cases(sys.modules[__name__]))
    if disabled():
        return None
    if "--backfill" in sys.argv:
        backfill_main()
        return None
    data = json.loads(sys.stdin.read() or "{}")
    if "--stop" in sys.argv:
        return stop_main(data)
    return record_main(data)


if __name__ == "__main__":
    try:
        out = main()
    except SystemExit:
        raise
    except Exception:
        out = None
    if out:
        sys.stdout.write(json.dumps(out))
    sys.exit(0)

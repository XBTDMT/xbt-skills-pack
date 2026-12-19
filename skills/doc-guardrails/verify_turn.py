#!/usr/bin/env python3
"""The verify hold, the end-of-turn layer of `verify:` (LINKING § 3): a Stop hook that holds
a turn once when it changed code a quick target covers and neither passed that target's proof since the change nor
said why it cannot run here.

The contract. The project is the git work tree of the session's cwd (outside git, the nearest folder holding
CLAUDE.md). Its doc map's `verify:` names a declaration (`closeout.verify_declaration`); with none the hook is silent,
and one with a problem is one systemMessage, never a hold. The turn is everything after the last prompt the user
typed (an entry whose `origin.kind` is `human`; in a transcript without origins, a user entry of text that is not a
tool result or a tag), read from the session's transcript and its subagents' transcripts; task notifications and
messages from other agents do not start a turn. A path is changed when the turn wrote it with Write, Edit,
MultiEdit or NotebookEdit, or named it in a shell command and the file changed at or after that command (so a
script's edit is seen, a later `git add` or `cat` of it is not a change, and another session's edit this turn never
named is not this turn's), or named it in a command that deletes (`rm`, `git rm`, `mv`) and it is gone. The targets a
change needs are the quick ones whose `paths` match (the one matcher); a path the doc map's `exempt:` names
(generated or vendored files) holds nothing. A target is proved by a run of `closeout.py verify … --run` recorded
after its newest change (the run records each result in the doc-guardrails state folder), or by a shell call after
its last change that ran the declared command whole: read as shell words, so a command inside a quoted string does
not count; as a command of its own, after an operator or at the start, its program possibly named by a path and
possibly behind `env`, `timeout`, `nice` or variable assignments, or a loop variable over it (`for py in python3
/usr/bin/python3; do $py … || exit 1; done`); followed by nothing, an operator or a redirection,
so an added argument that narrows what ran does not count. Proof means it passed (a run that failed, or a claim,
once cleared the hold): a recorded run counts only with exit 0; a shell call counts only
when its result is not an error and nothing after the declared command can hide that command's exit (`| tail`,
`|| true`, `; echo …`, a later line, an unguarded loop or `if`; `&& …` and `|| exit` keep it), and nothing before it
can skip it (`||`, `!`, `if`, `then`, `else`). A target whose `check_proves` is true is proved the same
way by the `check` command. It is answered when one sentence of a report after the change (the session's last text
before the user, a notification or another agent speaks, or its last text; narration between tool calls is not one)
names the target
and says why it cannot run here (cannot, unable, needs, requires, refused, blocked, not available, no device …);
a sentence saying it passed proves nothing. Anything else is held, and each
target at most once per typed prompt (recorded in the state folder), however many times the turn ends; a
continuation (`stop_hook_active`) is never held. `guardrails: off` silences it. It runs nothing and edits nothing in
the project; stdlib only, Python 3.9+, and any failure of its own lets the turn end (one line on stderr)."""
import json
import os
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "closeout"))
import closeout  # noqa: E402
import turn_check  # noqa: E402  (its `_epoch`, one reading of a transcript's time)

WRITE_TOOLS = ("Write", "Edit", "MultiEdit", "NotebookEdit")
EXCUSE_RE = re.compile(r"(?i)\b(cannot|can.t|could ?n.t|could not|unable|needs?|requires?|refused|blocked|not available|"
                       r"no (device|browser|simulator|network|account|credentials|display|gpu|desktop))\b")
SLACK_S = 2.0
HOLDS_KEPT_S = 14 * 86400
# A shell command's words that may name a file: split on whitespace, quotes, brackets and shell operators; a word
# names a file when it holds a `/` or ends in an extension.
WORD_SPLIT = re.compile(r"[\s'\"`()\[\]{}<>|;&,=]+")
FILE_WORD = re.compile(r"^[~\w./@+-]*(/[\w.@+-]+|\.[A-Za-z0-9]{1,8})$")
DELETES = re.compile(r"(^|[\s;&|(])(rm|git\s+rm|mv)\s")
OPERATORS = {"&&", "||", ";", "|", "&", "(", ")", "|&", ";;", "then", "do", "else", "{", "}", "!"}
# Before the declared command, the words after which its exit is the call's exit when it fails (`a && cmd` fails the
# call too; `a || cmd`, `! cmd`, `then cmd` may skip it or hide it).
KEEPS_EXIT_BEFORE = {";", "&&", "|", "|&", "do"}
REDIRECTS = {">", ">>", "<", ">&", "<&", "&>", "&>>", ">|", "<<<"}
WRAPPERS = {"env", "command", "exec", "nice", "nohup", "time"}
ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


def named_files(command):
    """The words of a shell command that may name a file (relative, absolute or `~`), each once."""
    out = []
    for w in WORD_SPLIT.split(command):
        w = w.rstrip(".:")   # a sentence's full stop, never a leading `./`
        if w and FILE_WORD.match(w) and not w.startswith("-") and "://" not in w and w not in out:
            out.append(w)
    return out


def project_root(cwd):
    """The git work tree of `cwd`, else the nearest folder above it holding CLAUDE.md, else None."""
    try:
        r = subprocess.run(["git", "-C", str(cwd), "rev-parse", "--show-toplevel"], capture_output=True,
                           encoding="utf-8", errors="replace", timeout=10,
                           env=dict(os.environ, GIT_OPTIONAL_LOCKS="0"))
        if r.returncode == 0 and r.stdout.strip():
            return Path(r.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        pass
    cur = Path(cwd).resolve()
    for p in [cur] + list(cur.parents):
        if (p / "CLAUDE.md").is_file():
            return p
    return None


def _entries(path):
    out = []
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return out
    for line in text.splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if isinstance(e, dict):
            out.append(e)
    return out


def _is_prompt(entry, origins):
    """A prompt the user typed. With `origins` (the transcript records where each entry came from), an entry whose
    origin is `human`; without, a user entry of text that is neither a tool result nor a tag (a notification)."""
    if entry.get("type") != "user" or entry.get("isMeta") or not isinstance(entry.get("message"), dict):
        return False
    content = entry["message"].get("content")
    if isinstance(content, list) and any(isinstance(p, dict) and p.get("type") == "tool_result" for p in content):
        return False
    if origins:
        origin = entry.get("origin")
        return isinstance(origin, dict) and origin.get("kind") == "human"
    if isinstance(content, str):
        return bool(content.strip()) and not content.lstrip().startswith("<")
    return isinstance(content, list) and any(isinstance(p, dict) and p.get("type") == "text"
                                             and not (p.get("text") or "").lstrip().startswith("<") for p in content)


def _is_tool_result(entry):
    content = (entry.get("message") or {}).get("content") if isinstance(entry.get("message"), dict) else None
    return isinstance(content, list) and any(isinstance(p, dict) and p.get("type") == "tool_result" for p in content)


def _tool_uses(entry):
    if entry.get("type") != "assistant" or not isinstance(entry.get("message"), dict):
        return []
    return [p for p in entry["message"].get("content") or [] if isinstance(p, dict) and p.get("type") == "tool_use"]


def turn_events(transcript):
    """(events, t0): the turn's events in time order, each (kind, value, epoch) with kind `write` (a path), `named`
    (a path a shell command named, and whether that command deletes), `bash` (the command) or `say` (one of the
    session's reports: its last text before the user, a notification or another agent speaks, or its last text); and when the turn began (an ISO time, or "" when the transcript holds no prompt). A shell command's
    named files come just before the command itself, so a call that writes a file and then tests it proves it."""
    main = _entries(transcript)
    origins = any("origin" in e for e in main)
    start = max((i for i, e in enumerate(main) if _is_prompt(e, origins)), default=-1)
    turn = main[start + 1:]
    t0 = main[start].get("timestamp", "") if start >= 0 else ""
    # The session's reports: its last text before the user, a notification or another agent speaks, or the last text
    # of all. Narration between tool calls is not a report.
    reports, pending = set(), []
    for e in turn:
        if e.get("type") == "assistant" and _tool_uses(e):
            pending = []
        elif e.get("type") == "assistant" and not e.get("isSidechain") and any(
                isinstance(p, dict) and p.get("type") == "text" and (p.get("text") or "").strip()
                for p in (e.get("message") or {}).get("content") or []):
            pending.append(id(e))   # texts in a row, with no tool call between, are one report
        elif e.get("type") == "user" and not _is_tool_result(e):
            reports.update(pending)
            pending = []
    reports.update(pending)
    sub = Path(transcript).parent / Path(transcript).stem / "subagents"
    since = turn_check._epoch(t0) if t0 else None
    if sub.is_dir():
        for f in sorted(sub.glob("*.jsonl")):
            try:
                if since is not None and f.stat().st_mtime < since - SLACK_S:
                    continue   # a subagent that finished before the turn began
            except OSError:
                continue
            turn += [e for e in _entries(f) if (e.get("timestamp") or "") >= t0]
    turn.sort(key=lambda e: e.get("timestamp") or "")
    failed, answered_ids = set(), set()
    for e in turn:
        content = (e.get("message") or {}).get("content") if isinstance(e.get("message"), dict) else None
        for p in content if isinstance(content, list) else []:
            if isinstance(p, dict) and p.get("type") == "tool_result" and p.get("tool_use_id"):
                answered_ids.add(p["tool_use_id"])
                if p.get("is_error"):
                    failed.add(p["tool_use_id"])
    events = []
    for e in turn:
        when = turn_check._epoch(e.get("timestamp")) or 0.0
        for use in _tool_uses(e):
            name, inp = use.get("name"), use.get("input") or {}
            if name in WRITE_TOOLS and (inp.get("file_path") or inp.get("notebook_path")):
                events.append(("write", inp.get("file_path") or inp.get("notebook_path"), when))
            elif name == "Bash" and isinstance(inp.get("command"), str):
                deletes = bool(DELETES.search(inp["command"]))
                events += [("named", (tok, deletes), when) for tok in named_files(inp["command"])]
                # A shell call proves only when its result came back and was not an error: an exit other than 0 is
                # an error result, and a call with no result (cut off) proves nothing.
                ok = use.get("id") in answered_ids and use.get("id") not in failed
                events.append(("bash" if ok else "bash-unproved", inp["command"], when))
        if id(e) in reports:
            texts = [p.get("text") or "" for p in e["message"].get("content") or []
                     if isinstance(p, dict) and p.get("type") == "text"]
            events.append(("say", "\n".join(texts), when))
    return events, t0


def resolve_named(events, root):
    """The events with each named file that changed at or after its command turned into a write (at the file's own
    time), each named file a deleting command removed turned into a write (at the command's time), and the other
    named files dropped."""
    out = []
    for kind, value, when in events:
        if kind != "named":
            out.append((kind, value, when))
            continue
        name, deletes = value
        path = Path(os.path.expanduser(name))
        path = path if path.is_absolute() else Path(root) / path
        try:
            if path.is_file():
                mtime = path.stat().st_mtime
                if when and mtime >= when - SLACK_S:
                    out.append(("write", str(path), mtime))
            elif deletes and not path.exists():
                out.append(("write", str(path), when))
        except OSError:
            pass
    return out


def _rel(path, root):
    try:
        return Path(os.path.realpath(path)).relative_to(os.path.realpath(root)).as_posix()
    except ValueError:
        return None


def _lines(text):
    """The shell words of each line of `text` that reads as shell (a heredoc's body, or a line with an open quote, is
    skipped), each line ending in `;`."""
    words = []
    for line in text.splitlines():
        lex = shlex.shlex(line, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        try:
            words += list(lex) + [";"]
        except ValueError:
            continue
    return words


def ran(target_cmd, command):
    """True when `command` ran the declared command whole: as shell words, the declared words appear as a command of
    their own (at the start or after an operator; the program possibly named by a path, `/usr/bin/python3` for
    `python3`; possibly behind variable assignments, `env`, `timeout <limit>`, `nice` and the like), followed by
    nothing, an operator or a redirection, with nothing before it that may skip it and nothing after it that may hide
    its exit (`_exit_kept`). Words inside a quoted string are one word, so a command quoted in a message does not
    count; an extra argument after the command narrows what ran, so it does not count either. Whether the call
    succeeded is the caller's question: `turn_events` gives a call whose result was an error its own kind."""
    want, got = _lines(target_cmd)[:-1], _lines(command)
    if not want:
        return False
    for i in range(len(got)):
        if i and got[i - 1] not in KEEPS_EXIT_BEFORE:
            continue
        j = i
        while j < len(got):
            w = got[j]
            if ASSIGNMENT.match(w) or w in WRAPPERS:
                j += 1
            elif w == "timeout":
                j += 1
                while j < len(got) and got[j].startswith("-"):
                    j += 2 if got[j] in ("-s", "-k", "--signal", "--kill-after") else 1
                j += 1   # the time limit
            else:
                break
        seg = got[j:j + len(want)]
        if len(seg) < len(want):
            continue
        heads = _loop_values(got, j, seg[0]) or [seg[0]]
        head_ok = any(h == want[0] or ("/" not in want[0] and h.endswith("/" + want[0])) for h in heads)
        if not head_ok or seg[1:] != want[1:]:
            continue
        k = j + len(want)
        nxt = got[k] if k < len(got) else ";"
        if (nxt in OPERATORS or nxt.startswith((">", "<", "&>")) or (
                nxt.isdigit() and k + 1 < len(got) and got[k + 1].startswith((">", "<")))) and \
                _exit_kept(got[k:], in_loop=i > 0 and got[i - 1] == "do"):
            return True
    return False


def _exit_kept(rest, in_loop):
    """True when nothing in `rest`, the words after the declared command, can hide its exit: its redirections, then
    optionally `|| exit` (a non-zero code or none), then (in a loop, only after that guard) `; done`, then only `&&`
    chains and the line ends `_lines` adds. A pipe, `||` anything else, `&`, a later command after `;`, or `fi` hides
    it."""
    i = 0
    while i < len(rest):   # redirections, as `_lines` splits them: `2>&1` is `2`, `>&`, `1`; `> log` is `>`, `log`
        if rest[i].isdigit() and i + 1 < len(rest) and rest[i + 1] in REDIRECTS:
            i += 1
        if rest[i] in REDIRECTS and i + 1 < len(rest) and rest[i + 1] not in OPERATORS:
            i += 2
            continue
        break
    guarded = False
    if rest[i:i + 2] == ["||", "exit"]:
        code = rest[i + 2] if i + 2 < len(rest) else ";"
        if code.isdigit():
            if int(code) == 0:
                return False
            i += 3
        else:
            i += 2
        guarded = True
    if in_loop:
        if not guarded:
            return False
        while i < len(rest) and rest[i] == ";":
            i += 1
        if i >= len(rest) or rest[i] != "done":
            return False
        i += 1
    tail = rest[i:]
    while tail and tail[-1] == ";":
        tail = tail[:-1]
    if not tail:
        return True
    if tail[0] != "&&":
        return False
    return not any(w in ("||", "|", "|&", "&", ";") for w in tail)   # a `;` inside is a later command


def _loop_values(words, at, word):
    """When `word` is a loop variable (`$py`, `${py}`) of an enclosing `for py in a b; do`, the loop's values."""
    m = re.fullmatch(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?", word)
    if not m:
        return []
    for i in range(at - 1, -1, -1):
        if words[i] == "for" and i + 2 < len(words) and words[i + 1] == m.group(1) and words[i + 2] == "in":
            vals = []
            for w in words[i + 3:at]:
                if w in (";", "do"):
                    break
                vals.append(w)
            return vals
    return []


def answered(name, texts):
    """True when one sentence of the session's text names the target and says why it cannot run here; a sentence
    saying it passed proves nothing."""
    named = re.compile(r"(?<![\w-])" + re.escape(name) + r"(?![\w-])", re.I)
    return any(named.search(s) and EXCUSE_RE.search(s)
               for text in texts for s in re.split(r"(?<=[.!?])\s+|\n+", text))


def unproved(decl, events, root, exempt=(), records=None):
    """The quick targets the turn's changes need and did not prove or answer, each with the changed paths it covers.
    `events` are turn_events' after resolve_named (a `named` event left in is ignored)."""
    records = records or {}
    out = []
    for tg in decl.get("targets", []):
        if tg.get("tier") != "quick":
            continue
        last, covered, changed_at = -1, [], 0.0
        for i, (kind, value, when) in enumerate(events):
            if kind == "write":
                rel = _rel(value, root)
                if rel and closeout.kind_match(rel, tg["paths"]) and not (exempt and closeout.kind_match(rel, exempt)):
                    try:
                        when = max(when, (Path(root) / rel).stat().st_mtime)
                    except OSError:
                        pass
                    last, covered, changed_at = i, covered + [rel], max(changed_at, when)
        if last < 0:
            continue
        cmds = [tg["command"]] + ([decl["check"]] if tg.get("check_proves") and decl.get("check") else [])
        names = [tg["name"]] + (["check"] if len(cmds) > 1 else [])
        if any(isinstance(records.get(n), list) and len(records[n]) > 1 and isinstance(records[n][0], (int, float))
               and records[n][0] >= changed_at - SLACK_S and records[n][1] == 0 and records[n][1] is not False
               for n in names):
            continue
        after = events[last + 1:]
        if any(kind == "bash" and any(ran(c, value) for c in cmds) for kind, value, _ in after):
            continue
        if answered(tg["name"], [value for kind, value, _ in after if kind == "say"]):
            continue
        out.append((tg, sorted(set(covered))))
    return out


def _holds_path():
    return closeout.state_dir() / "verify-holds.json"


def already_held(transcript, t0, names, now=None):
    """The subset of `names` already held for this transcript's typed prompt `t0`; records `names` as held, and drops
    records older than 14 days. A record that cannot be read or written holds as if none existed."""
    now = time.time() if now is None else now
    path = _holds_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    data = {k: v for k, v in data.items() if isinstance(v, dict) and now - float(v.get("t", 0)) < HOLDS_KEPT_S}
    key = f"{os.path.realpath(str(transcript))}#{t0}"
    seen = set((data.get(key) or {}).get("names") or [])
    data[key] = {"t": now, "names": sorted(seen | set(names))}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass
    return seen & set(names)


def check(payload):
    """The Stop hook's output as a JSON string, or None when there is nothing to say."""
    if payload.get("stop_hook_active"):
        return None
    transcript = payload.get("transcript_path")
    cwd = payload.get("cwd") or os.getcwd()
    if not transcript or not Path(transcript).is_file() or not Path(cwd).exists():
        return None
    root = project_root(cwd)
    dm = closeout.doc_map(root) if root is not None else {}
    if root is None or closeout.guardrails_mode(dm) == "off":
        return None
    exempt = [e.strip().strip("`") for e in (dm.get("exempt") or "").split(",") if e.strip()]
    decl, rel, problems = closeout.verify_declaration(root)
    if problems:
        return json.dumps({"systemMessage": f"verify: {rel} has problems, so nothing is held: " + "; ".join(problems[:3])})
    if decl is None:
        return None
    events, t0 = turn_events(transcript)
    missing = unproved(decl, resolve_named(events, root), root, exempt, closeout.verify_records(root))
    if not missing:
        return None
    seen = already_held(transcript, t0, [tg["name"] for tg, _ in missing])
    missing = [(tg, paths) for tg, paths in missing if tg["name"] not in seen]
    if not missing:
        return None
    lines = []
    for tg, paths in missing:
        needs = f" (it needs {tg['needs']})" if tg.get("needs") else ""
        shown = ", ".join(paths[:4]) + (f" and {len(paths) - 4} more" if len(paths) > 4 else "")
        lines.append(f"- `{tg['name']}` covers {shown}: `{tg['command']}`{needs}")
    runner = f"python3 {HERE.parent / 'closeout' / 'closeout.py'} verify {root} --run --changed " + " ".join(
        sorted({p for _, ps in missing for p in ps}))
    reason = ("verify: this turn changed code a quick target covers, and its proof has not passed since the change "
              f"({rel}):\n" + "\n".join(lines) + f"\nRun `{runner}` (it runs and records them) and report what it "
              "showed; a run that failed, or whose exit a pipe, `|| true` or a later command hid, is not proof. If it "
              "cannot run here, name the target in your message and say why. This is asked once per prompt.")
    return json.dumps({"decision": "block", "reason": reason})


def main():
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        return 0
    try:
        out = check(payload if isinstance(payload, dict) else {})
    except Exception as e:  # the hook must never break a session
        print(f"verify hold skipped: {type(e).__name__}: {e}", file=sys.stderr)
        return 0
    if out:
        print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())

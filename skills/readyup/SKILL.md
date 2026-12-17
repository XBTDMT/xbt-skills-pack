---
name: readyup
description: Typed only — the user runs "/readyup" right after launching a session (`cc opus`, `cc fable`) to set it up in one command - reads the project's pin and handoff, turns eli5 on, turns redman on where the doc map says `redman: on`, and on a project with no doc map asks one question, small or large and long-running.
disable-model-invocation: true
---

# /readyup — set the session up in one command

the user types **`/readyup`** after `cc opus` or `cc fable`; nothing else runs it (`cc` never types it, and no session
starts it on its own). It does four things, in this order, then reports in a few lines.

## 1. Read what the project declares

Run the close-out skill's reader, in the `closeout` folder beside this skill's base directory:

    python3 <this skill's base directory>/../closeout/closeout.py readyup .

It prints JSON: `root`, `doc_map` (where the `## Doc map` was read, or `null`), `redman` (`on` or `off`, as the map
says; `off` when the key is absent or wrong), `pin` and `handoff` (each a `path` and whether it `exists`), and `errors`
(the doc map's ERROR lines), and `redman_hint` (when the doc map does not say `redman:`, the rows its redman ledgers
already hold: `ledgers`, `rows`, `open`; else `null`). Use these values, never a guess from the folder's names. Python missing or the command
failing: say so in one line and go on with steps 2 to 4 from what `CLAUDE.md` says.

## 2. Turn eli5 on

Invoke the **eli5** skill with the Skill tool, unless this session already holds it. It stays on for the session, in
every project. Its receipt closes this command's own report.

## 3. Turn redman on, only where the doc map says so

Where `redman` is `on`: **read `<this skill's base directory>/../redman/SKILL.md` in full with the Read tool and
follow it from now on, as if the user had typed `/redman`.** (Redman is manual only: the Skill tool refuses it, so its
text is read, not invoked. Its `DEEP-RUN.md` is for `/redman <path>` and is not read here.) Say in the report that
redman is on because the doc map says `redman: on`.

Where `redman` is `off` or the key is absent: redman stays off. Never turn it on for any other reason (a large-looking
repo, a long roadmap, a guess); the report says it is off and that `/redman` turns it on for this session, or
`redman: on` in the doc map for every session.

**Where `redman_hint` is not null** (the project kept a redman ledger but its doc map never said `redman:`), the report
ends with one question, with the AskUserQuestion tool: turn redman on here for every session? Name the ledger's rows
and open rows. On yes, add `redman: on` to the `## Doc map` block and follow step 3's first paragraph; on no, add
`redman: off`. Either way the key now speaks, so `/readyup` never asks again here. These two lines are the only edit
it makes to a doc map that exists.

## 4. Pick up, or set up a fresh project

**A doc map exists.** Read the pin (`pin.path`) and the handoff (`handoff.path`) in full when they exist. Do not run
the handoff's start prompt or its arrival commands unless the user asks; this is reading, not resuming work. Then report:

- where things stand: the pin's next action, in its own words, and what the handoff says is open;
- `errors`, one line each, when there are any (the doc map is not edited to quiet them);
- a pin or handoff that is missing, in one line, as a gap for `/closeout` to fill (never created here);
- eli5 on, redman on or off and why.

End with the receipt, and ask nothing unless the pin or the handoff leaves a question for the user, or step 3's hint does.

**No doc map (`doc_map` is null).** Ask the user exactly one question with the AskUserQuestion tool: is this a small
project, or a large and long-running one? (Recommend the one the folder's own facts point to, in a few words.)

- **Small:** eli5 alone. Write nothing. Say that `/readyup` can be run again, or a `## Doc map` added, if it grows.
- **Large and long-running:** create the project's baseline as the close-out skill's `UPDATING.md` § Baseline gives it
  (in the `closeout` folder beside this one; read it before writing), from facts only — every line from disk, a
  command you ran, or the user's words in this session; what is not known goes in the pin's open questions:
  - in `CLAUDE.md` (created if missing), a `## Doc map` block with `roadmap:`, `id form:`, `ledgers:`, `decisions:`,
    `guardrails: report` and **`redman: on`**, one key per line (LINKING § 3, in the doc-guardrails folder);
  - the roadmap it names, written as the user's plan, never one you made (§ Baseline's rule), and the first pin
    (`knowledge/00-CURRENT.md` unless the project keeps its docs elsewhere);
  - not the ledgers or the decisions folder: redman and greenman create each on first use, where the map names it;
  - then run step 1 again, and step 3 (redman is now on).

  Report each file written. Nothing is committed: say so, and that `/closeout` commits it with the first unit of work.

## Never

- Run on its own, or be typed by `cc`: the user types `/readyup`.
- Turn redman on where the doc map does not say `redman: on`, or the user has not just answered yes to step 3's question.
- Edit the doc map (beyond step 3's one key), the pin or the handoff of a project that has them; ask a second setup
  question; create docs on a small project.
- Resume the work the pin describes without the user's word: `/readyup` ends with the report.

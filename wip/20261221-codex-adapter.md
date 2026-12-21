# A Codex adapter

## TL;DR

**Goal:** `adapters/codex.py` runs Codex as a harness, so it can be measured on the same tasks as Claude Code, pi and OpposableThumbs.

**Context:** The Dec 10-11 harness race ran Codex through this adapter on the public 200 and a private seed's 200 (199 of 200 there, best of the field).  It worked but was never committed.

**In:**
- `adapters/codex.py`.
- A test against a stand-in command.
- The README's adapter list and test count.

**Out:**
- Publishing the race's numbers, which were pilots on one trial.

## Decisions

- Codex's shell and its other built-ins are off, so the benchmark's tools are the only way it can act.
- Codex refuses a server listing more than 2,048 tools and starts every server at once, so the adapter puts a bridge in front of the backend: requests pass through unchanged, a few at a time, and a package past the limit is split into `<package>_1`, `<package>_2` and so on.  The bridge ranks and hides nothing.
- The answer is held to the task's shape with Codex's output schema, as Claude Code's is with its JSON schema.

## Done when

- The test passes, and the adapter is the one that ran the race.

## Plan

1. The adapter, its test and the README lines.

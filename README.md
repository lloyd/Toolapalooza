# Toolapalooza

A benchmark for how an agent harness copes with a tool surface too big to show the model and too messy to trust.

## Purpose

Toolapalooza measures harnesses, not models. A seeded, fictional company sits behind thousands of fake tools in many packages, and the harness gets prompts from the people who work there. The model is held fixed and the harness is the variable. It answers four questions, each with a stated confidence. **Scale:** does success hold as the same tasks run against 300, 3,000 and 30,000 tools? **Resistance:** what does each task cost against its known minimum, in calls and tokens (the same idea as [LeastResistance](https://github.com/lloyd/LeastResistance))? **Learning:** does a harness get cheaper on work it has seen before? **Mess:** does it survive duplicate tools, wrong descriptions and deprecations? Because every tool is a declarative spec over one world, it is also a bench for trying tool designs: change a package's style and measure what happens.

## Rules

1. **No documentation.** The only hand-maintained prose in the tree is this README, `wip/`, and the package specs in `packages/*.toml`, which are product: their names and descriptions are what models see. `CLAUDE.md` and `AGENTS.md` say one thing: read the README. Generated artifacts (task sets, rows, reports) are allowed if one command regenerates them and nobody edits them by hand; they live in `out/`, outside the tree. *Why:* every extra prose file is a place for drift to hide. (Amends the Sassy default to name the package specs.)
2. **Comments say why, never what.** No commented-out code, TODOs, changelogs or SOW references in code. *Why:* the code says what.
3. **SOW refs live in commit titles only.** *Why:* `git log --grep` is the archive.
4. **Every non-trivial change has a SOW** in `wip/`, shaped and sized per Sassy v0.2. *Why:* the approver must be able to read what they approve.
5. **Anyone can run it.** Python 3.12 or later and its standard library, run from a clone as `python3 -m tpz`, with nothing to install. The one optional dependency is the `anthropic` SDK, for the Claude provider. *Why:* a benchmark nobody can set up measures nothing.
6. **Determinism is a contract.** One seed gives a byte-identical world, tool catalog and task set on every machine. The backend has no clock and no randomness ("now" is a constant), and nothing depends on Python's `hash()`. *Why:* scoring is exact, and a rerun of a deterministic harness gives identical rows.
7. **Every task is solvable, and its minimum is known.** Each task comes with a reference program that reaches the answer through the tools, checked against the answer read straight from the world; `tpz verify` replays every one over the wire. *Why:* resistance is measured against the reference.
8. **Outcomes only.** Scoring looks at the answer and at the state change in the world, never at which tools a harness chose or how it found them. *Why:* the harness is the variable, and any way of getting there counts.
9. **No model in the benchmark at run time.** The world, tools, tasks and scorer are code. Models appear only inside the harness under test. *Why:* answers are exact and runs are free to repeat.
10. **Prompts never name a tool or package.** They are written from a person's point of view. *Why:* finding the tool is the job.
11. **Mess must be discoverable.** Any defect planted in a tool can be found by probing it. *Why:* mess that cannot be detected is unfair, not hard.
12. **Who rules:** Lloyd Hilaiel accepts SOWs and amendments to Purpose and Rules.

## How it works

Nothing is built yet. `wip/20261206-thin-slice.md` proposes the first slice: one command that runs 30 generated tasks against any harness and scores them.

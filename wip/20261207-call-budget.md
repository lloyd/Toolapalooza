# A call budget tied to each task's minimum

## TL;DR

**Goal:** Fail a task that spends more than three times its minimum calls, so wasted effort costs success.

**Context:** A Haiku pilot passed 81 of 82 hardened tasks at tier L while making three calls for every one needed. Success saturated; only cost moved.

**In:**
- A per-task budget, shown to the harness and enforced by the backend.
- The budget in rows, reports, resume checks and the handoff client.
- The pilot rerun with the budget shown.

**Out:**
- Namesakes in the world.
- A token budget.

## Decisions

- **The budget** is `max(10, 3 x minimum)` calls, where the minimum is the reference program's count at that mess level. The floor of 10 leaves room to look before declining an impossible task, whose minimum is zero. On the pilot's rows, scored after the fact, 11 of 82 tasks went over it at tier L and 2 of 54 at tier S, so it bites harder as the catalog grows.
- **It is told.** Every task message carries `budget`, the catalog reply carries `budget` and `calls`, and the built-in agent's instructions state it. A limit a harness cannot see would test luck.
- **It is enforced.** Past the budget the backend refuses the call with a `budget` error, as it already did at 200. A task that was refused a call fails and ends as `call_budget`, whatever it then answers, the way a task past ten minutes fails.
- **Only backend calls count:** tool calls through MCP or HTTP. Reading the catalog or a tool list costs nothing, since those are how a harness learns the surface and tokens already price them.
- **`--budget X`** sets the factor on `run` and `campaign`; 3 is the default and what official results use, and 0 turns it off, leaving the cap of 200. Runs record it, and a run resumes or serves as `--base` only at the same budget.
- **Reports** gain the share of tasks that ended over budget.
- **Earlier numbers do not carry over,** including the pilot's. None is published.

## Done when

- A task refused a call scores as failed and `call_budget` in a test, and the reference never goes over on four seeds.
- A command harness and the handoff client both see the budget.
- The pilot is rerun at tier L with the budget shown, and the README says what it found.

## Plan

1. Budget in the session, the run, the harnesses and the client.
2. Reports, tests, README.
3. Rerun the pilot.

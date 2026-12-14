# Double the task inventory with six kinds of reasoning

## TL;DR

**Goal:** Give each seed 2,580 tasks, including 258 extreme cases with exact solutions.

**Context:** The five existing sets give 30 + 200 + 1,000 + 40 + 20 tasks. The pilot came close to perfect on the sweep. A long series of identical edits can still be easy to plan.

**In:**
- A reasoning set with 215 requests each for propagation, scheduling, packing, reconciliation, matching and dispatch.
- Five difficulty bands per category, 43 cases per band. The top band covers a tenth of the combined inventory.
- Reference programs, exact scoring, selection, reporting, tests and replay.

**Out:**
- Changing the existing sets, the world, the model or the call cap.
- A claim about measured model failure rates before a campaign runs.

## Decisions

- Count individual requests per seed, including every stream position.
- Give harder cases interacting constraints, competing solutions, counterfactuals and exact multi-record edits. State the tie rules and use integer arithmetic.
- Draw new subjects and parameters deterministically. Reject duplicate requests before adding the persona.
- Keep the difficulty in the id so one prefix selects the hardest cases across categories.

## Done when

- Generation produces 1,290 distinct new requests with equal coverage in each band and category.
- Each answer agrees with the world, edits match the plan and references fit the budget.
- The reference passes over HTTP and scores show all six categories.

## Plan

1. Generate and solve the six kinds of requests.
2. Integrate generation, scoring reports and verification.
3. Check the distribution, edge cases and live replays.

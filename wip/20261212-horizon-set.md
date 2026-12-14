# A horizon set: long jobs through many tools, some of them down

## TL;DR

**Goal:** A `horizon` set of 20 long requests through many distinct tools, some of them dead, to separate harnesses on long-horizon work.

**Context:** The sweep saturates, and the tail is long only by repetition, a median of 2 distinct tools a task.

**In:**
- 20 generators, one task each per seed, with object answers scored field by field.
- Two dead tools a task, each with another way round in its package.
- `verify`, tests and the README.

**Out:**
- Follow-up requests.
- Live aliases across the catalog: they change every tier's count, so want their own SOW.

## Decisions

- Most tasks cross three or more packages; every one mixes reading with deciding, and most hinge on a condition read from the world (a date overlap, a threshold, who is out).
- Every write is pinned down by the prompt: anything a task creates has every field stated, so the expected state change is exact.
- A dead tool stays listed with its definition unchanged and fails with `unavailable`, naming no replacement, so it is found only by calling it (Rule 11). Only a search, count or get with a list of the same records, or an action with an update that writes the same fields, can go down; creates, lists and updates never do, and two dead tools never take each other's way round.
- The reference routes around a dead tool as a careful harness would, listing once and keeping the rows until something writes those records, so the minimum counts the detour and not the failed probe.
- An alert's title and a webhook's address name the repository it is on. They named the one at the same place in the list of names, never the right one, which running this set showed; the fix changes only those two fields, draws nothing new, and moves the sweep's minimum from 642 calls to 641.
- Families are the existing ones (`aggregate`, `join` for the read-only, `fanout` for the rest), so analysis needs no change; ids are `horizon-<family>-NN`.
- An object answer matches when it has exactly the schema's fields and each matches under its own type.

## Done when

- `tpz gen --set horizon` gives 20 tasks with a median of at least 9 distinct tools and 25 calls at the least, none over 100.
- `verify` passes on the horizon set on its four seeds, and the set is the same at every tier.
- Tests cover the set's shape and replay part of it, a dead tool and its way round, and object answers.

## Plan

1. Object answers in the scorer; the generators; measure.
2. Dead tools in the engine, the reference and the runner.
3. Verify, tests, README.

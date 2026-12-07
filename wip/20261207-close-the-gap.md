# Close the gap between tier X and its profile

## TL;DR

**Goal:** Tier X's tools and a new task set sit closer to the enterprise profile where `tpz shape` shows them apart.

**Context:** Tier X matches the profile's size. Its definitions weigh a third as much, it rarely creates, and no task runs past 21 calls.

**In:**
- Tools: documented flags, dry runs on writes, creating inside a group's slice, more domain verbs.
- A `tail` task set whose calls per task follow the profile's upper half.
- `tpz shape` showing both.

**Out:**
- Follow-up requests, which need a conversation; confirmation and second-factor marks; anything on names, which the report does not measure.

## Decisions

- Tiers S, M and L keep their definitions: the new keys are set only on tier X's namespaces.
- A flag is accepted and changes nothing but the call's handling, and says so. A dry run reports what a write would do and writes nothing.
- A record made through a group's slice stays in that slice.
- Long tasks are bulk changes and audits at the scope of a project, a team or the company, since those are the ones no single call can do.
- The call cap stays at 200, so a tail task's minimum stops at 66.

## Done when

- `tpz shape` shows a median definition within a third of the profile's, creating within three points, and over 10,000 distinct verbs.
- The tail set's calls reach the profile's 90th percentile, and `verify` passes on it at tiers S and X.
- Tests cover a flag, a dry run, a create inside a slice and the tail set.

## Plan

1. Engine keys and the generator; measure.
2. The tail set; verify.
3. README.

# Claude Code drops a server named workspace

## TL;DR

**Goal:** The Claude Code adapter connects every package, and the pilot's numbers are corrected.

**Context:** Claude Code silently skips an MCP server named `workspace`, so 49 tools were missing from the first pilot at both tiers.

**In:**
- Rename the reserved name in the adapter and fail a task when a package does not connect.
- Rerun tier S, and the tier L tasks the fault could touch.

**Out:**
- A full tier L rerun.

## Decisions

- Only the reserved name changes, to `workspace-pkg`; every other package keeps its name.
- The README says the tier L figure joins two runs.

## Done when

- The adapter test passes and the README carries the corrected result.

## Plan

1. Fix, rerun, record.

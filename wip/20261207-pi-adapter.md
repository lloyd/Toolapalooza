# A pi adapter, for a baseline against OpposableThumbs

## TL;DR

**Goal:** `adapters/pi.py` runs pi as a harness, so pi and OpposableThumbs can be compared on the same tasks and model.

**Context:** The first strategy experiments need a baseline between the two harnesses at tier S. OpposableThumbs has an adapter; pi has none and no MCP client.

**In:**
- `adapters/pi.py` and `adapters/pi_mcp.ts`, a pi extension that makes every MCP tool a pi tool.
- A test against a stand-in command.

**Out:**
- The baseline run itself, which waits for a model key.

## Decisions

- The bridge is flat: one pi tool per MCP tool, nothing ranked or hidden. Anything smarter would be a contestant of its own.
- pi's own tools, skills and context files are off, as with Claude Code.

## Done when

- The test passes and a one-task run reaches the model call.

## Plan

1. The extension, the adapter and its test.
2. The baseline, in a session that has a model key.

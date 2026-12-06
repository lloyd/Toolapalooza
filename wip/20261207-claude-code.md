# Claude Code as a harness: is 30,000 tools hard for it?

## TL;DR

**Goal:** Claude Code runs the benchmark with its own tool management, and we learn whether 31,000 tools hurt it.

**Context:** The pilot went through a navigation client we wrote, so it measured that client. The project's hypothesis is that a real harness does badly at tier L.

**In:**
- `adapters/claude_code.py`: a fresh headless Claude Code per task, one MCP server per package.
- The 82 pilot tasks at tiers S and L, mess 3.

**Out:**
- Other harnesses, three trials, private seeds, the persistent track.

## Decisions

- Claude Code gets no built-in tools but its own tool search, no settings and no memory, so nothing but the catalog can reach the world.
- The prompt carries the request, the call budget and the answer's schema, and nothing about how to look.
- The answer comes back through Claude Code's structured output, so no parsing of prose decides a score.
- Tokens are what Claude Code reports, cached ones included, since holding the catalog is the cost in question.
- The model is Haiku, the cheaper official model; one trial on the public seed, so this is a pilot.

## Done when

- A test drives the adapter against a stand-in `claude` command.
- The 82 tasks have run at S and L, and the README says what happened to success, calls and tokens.

## Plan

1. The adapter and its test.
2. Run tier L, then tier S.
3. Record the result.

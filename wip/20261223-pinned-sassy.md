# Pin Sassy and turn on its review

## TL;DR

**Goal:** CI runs one pinned release of Sassy, and Gemini reviews each pull request for what it can't check.

**Context:** Toolapalooza measures how agent harnesses cope with huge, messy tool surfaces. Its CI ran whatever was on Sassy's `main`, so a change there could break it.

**In:**
- The shared workflow in CI, at `v0.3.3`, with `gemini-4-carbon`.
- `actions/checkout` v7, since v4 runs on a deprecated Node.

**Out:**
- Fixing older gaps between the README and the code.
- Blocking on what the review finds.

## Decisions

- Pinned, so a change to Sassy reaches this project only when it changes the tag.
- The review is advice. Its key is the `SASSY_LLM_KEY` secret, and pull requests from forks don't get it.

## Done when

- CI passes on the pull request, with a review comment on it.

## Plan

1. The workflow and the README.
2. Close.

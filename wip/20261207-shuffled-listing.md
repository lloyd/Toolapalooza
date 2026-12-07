# The one endpoint lists namespaces in the seed's order

## TL;DR

**Goal:** The all-tools endpoint lists namespaces in an order drawn from the seed, and the README puts search on the harness's side.

**Context:** Claude Code loads only the first 10,000 tools of a server, so listing by name decided which tasks it could do.

**In:**
- Namespace order on the one endpoint drawn from the seed; a namespace's tools stay together.
- README: the order, and a search-and-help gateway as a possible contestant, not part of the benchmark.

**Out:**
- Rerunning Claude Code at tier X.

## Decisions

- The benchmark serves the raw surface and never ranks or searches it; anything that helps find a tool is a harness.
- One seed gives one order, so runs on a seed stay comparable and a private seed moves the cut.

## Done when

- A test shows two seeds list in different orders and one seed lists the same twice.

## Plan

1. Order, test, README.

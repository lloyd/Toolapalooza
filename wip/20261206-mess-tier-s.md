# Mess and tier S: 300 tools that lie a little

## TL;DR

**Goal:** Tasks run against tier S (6 packages, about 300 tools) with planted mess on a 0 to 3 dial.

**Context:** Toolapalooza measures how harnesses cope with huge, messy tool surfaces. Phase 0 runs 30 tasks on 53 clean tools. Phase 1 adds mess and the first tier, so mess is measured apart from size.

**In:**
- Spec format v1, three new packages and stale twins.
- Injectors for the eight defects, scaled by `--mess`, each discoverable.
- The 200-task sweep set, token resistance, wrong-twin rate and a model-free search probe.

**Out:**
- Tiers M and L, real-spec seeding, streams.

## Decisions

- Tier S holds every package; a spec names its tier, so M and L only add files.
- The dial scales each defect's share linearly: mess 3 is the full proposed share, mess 0 none. Which tools get a defect is drawn from the seed, so private seeds move the mess too.
- Package styles (naming, ids, dates, paging, errors) are the surface, not planted mess, and stay fixed across the dial.
- Twins are read-only mirrors of another package's entity, served from a stale copy of the world. Every mirror record carries `synced_at`, a week old.
- A versioned tool keeps its name as v1 and gains a v2. v1 marks its replies `deprecated` and leaves fields out, or fails, naming v2.
- Undocumented paging returns fewer items than the page size says, and every reply still shows what it returned.
- Reference programs name tools logically; mess resolves them to the working one, so minimum calls include what the mess costs.
- Every new entity type is generated after the existing ones, so phase 0's world and its 30 tasks stay byte-identical; they become the `smoke` set.
- Token resistance divides by a named oracle run on the same seed, mess and model.
- The default run is the sweep set at mess 3.

## Done when

- `python3 -m tpz tools` lists 6 packages; at mess 3 the catalog has between 280 and 320 tools.
- `verify` passes for the smoke and sweep sets at mess 0 and 3, on four seeds.
- `python3 -m tpz probe` shows search recall lower at mess 3 than at mess 0.
- The search baseline on one model scores measurably lower at mess 3 than at mess 0 (paired interval excludes zero), run by whoever holds the keys.

## Plan

1. World: new entity types and the stale view.
2. Engine: spec format v1, `count`, mirrors, the mess layer.
3. Packages: extend three, write three.
4. Tasks: a stale answer from replaying each reference on the stale view, new generators, the sweep set.
5. Metrics, the probe, CLI flags, tests and README.
6. The model run for the exit check.

# Open decisions: the corpus, paraphrases, the model

## TL;DR

**Goal:** Settle the design's open decisions and build what each one was blocking.

**Context:** The benchmark runs end to end. Four things still waited on a decision: real specs, prompt paraphrases, the official model, and the realism checks.

**In:**
- A corpus fetched on demand, the realism comparison run against it, and mess shares measured from it.
- Frozen model paraphrases of prompts, made at generation time and checked.
- The decisions recorded in the README.

**Out:**
- The official campaign and the two realism checks that need people.

## Decisions

- **Corpus.** Real specs come from the APIs.guru OpenAPI directory, which is published CC0. `tpz corpus fetch` downloads a fixed, evenly spaced sample into `out/corpus`; nothing from it is committed or redistributed. It feeds measurement, not the catalog: the catalog stays synthesized, so one seed still gives one catalog on every machine.
- **Mess shares.** Missing descriptions, descriptions that restate the name, and bloated schemas are measured on the corpus by `tpz corpus measure`, and the measured rates replace the proposals where the corpus can show them. Twins, versions, wrong descriptions and silent page limits cannot be read off a spec and keep the design's proposals.
- **Realism.** Where the distribution comparison shows synthesized definitions far from real ones, the synthesis vocabulary is tuned toward the corpus. The blind test and the task review still need people; a read of the sampled tasks is done now as a pre-screen and says so.
- **Paraphrases.** `tpz paraphrase --provider ...` asks a model to reword each prompt once and writes a file keyed by seed, set and prompt. A paraphrase is kept only if every quoted title, name, number and date of the original survives and no tool or package name appears; otherwise the original stands. Runs take the file with `--paraphrases`; without it prompts are the generated ones. The file is generated, lives in `out/`, and is frozen by whoever publishes with it.
- **Model.** Official runs use `claude-opus-5-5`; a second, smaller model, `claude-haiku-5-5`, is published beside it, since surface shape is likely to matter more for small models.
- **The rest, as the design proposed:** one twin is authoritative; no clarifying questions; state is wiped between streams; Python throughout.

## Done when

- `tpz corpus fetch` and `tpz corpus measure` run, and the README carries the measured numbers.
- `tpz paraphrase` works against a scripted model in the tests, and a run takes its file.
- The README records the decisions.

## Plan

1. Corpus fetch, measure, realism comparison, tuning.
2. Paraphrases.
3. Tests, README.

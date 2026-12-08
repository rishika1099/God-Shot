# Project structure and development

[Back to the README](../README.md)

## Project structure

```text
godshot/
  __main__.py    CLI
  config.py      Environment and model IDs
  schema.py      Shared contracts
  cache.py       Disk cache for API responses
  ingest.py      Upload and frame extraction
  extract.py     Argon scene extraction
  geometry.py    Projection and scene math
  checks.py      Geometric check generation
  verify.py      Decisions API verifier
  correct.py     Argon correction
  pipeline.py    Verify-and-correct loop
  render.py      Animated overhead map
  compose.py     9:16 reel and comparison video
  edit.py        Map edits and text instructions
  reshoot.py     Omni generation and scoring
  reproject.py   Depth, pose, and novel-view guide
  direct.py      Analyst, director, and critic agents
  web/           FastAPI app and browser UI
eval/            Clips manifest, labels, and evaluation
tests/           Unit and integration tests
.claude/specs/   Feature specs and status board
```

## Development

```bash
ruff check .
```

```bash
pytest
```

Work is organized as specs in [`.claude/specs/`](../.claude/specs/). Use a branch named `<owner>/<spec>-<slug>` and open a PR. `main` changes only through group-approved PRs. See [CLAUDE.md](../CLAUDE.md#git-workflow-own-branches-group-approved-prs).

| Owner | Area | Specs |
|---|---|---|
| **Prajesh** | Foundation, ingest, Omni re-shoot | S00, S01, S12 |
| **Siva** | Geometry, Decisions verifier, web UI, scoring | S03, S05, S09, S11 |
| **Akash** | Extraction, renderer, reel, Direct agents | S02, S07, S08, S14 |
| **Rishika** | Checks, correction loop, eval data, charts, pitch | S04, S06, S10, S13 |

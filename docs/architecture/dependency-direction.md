# Dependency Direction

Startup-sensitive entry points and lightweight readers keep heavy,
branch-specific dependencies inside the path that needs them. Importing a shared
model or reading completed evidence must not load scientific computation or
RAW/DLL code through an unused capability. Delaying an import does not permit a
forbidden dependency.

`[tool.importlinter]` in `pyproject.toml` is the source for every enforced edge;
this section states the shape and does not restate the contracts.

- Domain algorithms depend only on arrays, typed configuration/context and small
  domain models; never on UI, workbook builders, CLI scripts, process backends,
  report renderers, or RAW/CSV adapters. Adapters, I/O, rendering and entry
  points depend inward.
- `applications/` is the outermost composition layer and owns a run from
  configuration to publication; `extractor.run` is the public root entry into
  it. Entry points pass typed intent, not flattened execution arguments.
- `execution/` and `untargeted_execution/` schedule, store and clean up. Runtime
  wraps scientific completion without changing its result.
- `xic_inspector` reads completed evidence only.
- Keep a compatibility facade only for a real external consumer.
- Shared models or protocols are justified when they prevent an import cycle or
  schema drift.

## Repository Gates

`[tool.importlinter]` in `pyproject.toml` owns the static dependency floor
(`import-contracts` hook). `scripts/check_architecture_census.py` owns what
import contracts cannot express (`internal-defense-growth` and
`architecture-census` hooks); each failure line names its rule. When one fails:

- Type unparsed input as `object` or `Any`, or admit it at its parser, instead
  of re-checking a declared type.
- Parse input at its ingress and check computed results at the decision owner,
  not in `__post_init__` or a helper it calls.
- A grown construction hook has no suppression flag: remove the unnecessary
  machinery or get an explicit maintainer decision; the agent does not grant
  its own exception.

A dependency ignore is temporary migration debt: it needs a named owner and
rationale, and unmatched-ignore alerting must remove it when the edge closes.

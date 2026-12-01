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
  configuration to publication. Entry points pass typed intent, not flattened
  execution arguments.
- `execution/` and `untargeted_execution/` schedule, store and clean up. Runtime
  wraps scientific completion without changing its result.
- `xic_inspector` reads completed evidence only.
- Keep a compatibility facade only for a real external consumer.
- Shared models or protocols are justified when they prevent an import cycle or
  schema drift.

## Repository Gates

Import contracts fail in the `import-contracts` hook.
`scripts/check_architecture_census.py` owns what import contracts cannot express.
The `architecture-census` hook and CI lint job each run it once. It scans current
tracked files, with pre-commit providing the staged versions during a commit;
it does not compare against Git history. Each failure line names its rule. When
one fails:

- Type unparsed input as `object` or `Any`, or admit it at its parser, instead
  of re-checking a declared type.
- Parse input at its ingress and check computed results at the decision owner,
  not in `__post_init__` or a helper it calls.
- `__init_subclass__` definitions are not allowed in `xic_extractor`. Remove
  the construction hook or get an explicit maintainer decision to change the
  gate; there is no per-hook exception.

A dependency ignore is temporary migration debt: it needs a named owner and
rationale, and unmatched-ignore alerting must remove it when the edge closes.

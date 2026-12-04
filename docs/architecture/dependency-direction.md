# Dependency Direction

Startup-sensitive entry points and lightweight readers keep heavy,
branch-specific dependencies inside the path that needs them. Importing a shared
model or reading completed evidence must not load scientific computation or
RAW/DLL code through an unused capability. Delaying an import does not permit a
forbidden dependency.

`[tool.importlinter]` in `pyproject.toml` enforces every dependency edge and
`scripts/check_architecture_census.py` what import contracts cannot express;
each failure names its rule and remedy. What neither can check:

- `applications/` is the outermost composition layer and owns a run from
  configuration to publication. Entry points pass typed intent, not flattened
  execution arguments.
- `execution/` and `untargeted_execution/` schedule, store and clean up. Runtime
  wraps scientific completion without changing its result.
- Keep a compatibility facade only for a real external consumer.
- Shared models or protocols are justified when they prevent an import cycle or
  schema drift.
- A dependency ignore is temporary migration debt with a named owner and
  rationale.

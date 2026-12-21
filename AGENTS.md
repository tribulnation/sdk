# AGENTS.md


## Overview

- `sdk`: abstract SDK interface
- `impl`: exchange-specific implementations

## Contributing

@CONTRIBUTING.md

### Python Guidelines

@.agents/rules/python.md

<!-- BEGIN vendored from workspace/.agents — do not edit; run `python scripts/sync.py agents` -->
## Simplicity bar (how Marcel writes code)

1. Public API is only what was agreed, with one way to do each thing.
2. No options or knobs nobody asked for.
3. Delete leftovers; don't move them.
4. Fix problems at the root: no `hasattr`, `Any`, cast or type-ignore workarounds.
5. Precise types.
6. Short and direct: no wrapper, factory or lambda where a plain call does it.
7. Test through the public API; fake only the external boundary.
8. Short docstrings.
9. Smallest diff that does the job.

## Shared rules

- Writing, reviewing or refactoring Python code: read `.agents/rules/python.md`.
- Writing, reviewing or refactoring TypeScript code: read `.agents/rules/typescript.md`.
- Building or changing any UI (internal tools, product apps, landing pages): read `.agents/rules/ui.md`.
<!-- END vendored -->

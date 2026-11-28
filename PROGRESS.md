# Progress

Handoff notes between build runs (Nov 28–29 2026).

## Status

**Run 1 (Nov 28, 10:40 AM Phoenix): first build.** The action works end to end.

Done:
- Package `code_to_docs` (Python 3.11+, uv, hatchling), strict mypy, ruff.
- tree-sitter parsers: Python (functions, async, classes, nested classes, methods,
  decorators, docstrings, `__all__`, receiver stripping, syntax-error tolerance) and
  JS/TS/TSX (functions, arrows, function/class expressions, classes with
  access modifiers and `#private`, interfaces, type aliases, enums, overloads,
  `declare`, default exports, `export { }` clauses, JSDoc attach/detach, `@file`).
- Claude generator: one Messages API request per module, `output_config.format`
  JSON schema (`ModuleDoc`), `effort`, server-side refusal fallback, error mapping
  (fatal: 401/403/404; per-module: 429, other 4xx/5xx, network, refusal,
  max_tokens, schema mismatch).
- Offline generator from Google/reST/JSDoc docstrings (no key needed).
- Manifest cache (`docs/api/.code-to-docs.json`), deterministic renderer with
  GitHub anchors, index page, stale-page cleanup, write-if-changed.
- Publishing: `mode: pr` (force-updated owned branch + create/update PR via REST),
  `mode: commit`, `mode: none`; outputs, step summary, annotations.
- Composite `action.yml` (setup-uv + `uv run --frozen`), CI (lint, mypy, tests on
  3.11–3.13, offline action smoke test), example workflow, sample output, README
  with Mermaid diagrams and design decisions.

## Tests

170 passed (pytest), 97% line coverage. ruff + ruff format + mypy --strict clean.
LLM is always mocked: real Anthropic SDK over an `httpx2.MockTransport`.

## Next steps

1. Check the first CI run on GitHub (action smoke test uses `uv run --python 3.12`).
2. Document class attributes / dataclass fields / TS class properties and
   module-level constants (new `SymbolKind.ATTRIBUTE`/`CONSTANT`).
3. Chunk very large files instead of skipping (split by top-level symbol).
4. Prompt caching for the shared system prompt + schema when modules are many.
5. Optional `changed-only` mode for PR events (comment a docs preview on the PR).
6. Dogfood: workflow in this repo that documents `src/` (offline when no secret).
7. Final polish pass + README screenshot/GIF of a generated PR (last run).

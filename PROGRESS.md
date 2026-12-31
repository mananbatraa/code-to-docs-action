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

**Run 2 (Nov 28, 4:40 PM Phoenix): values, check mode, dogfooding.**

Done:
- `SymbolKind.CONSTANT` / `ATTRIBUTE`. Python: UPPER_CASE, annotated or
  `__all__`-listed module assignments, PEP 695 `type` and `TypeAlias` aliases,
  class-body fields/enum members; attribute docstrings (string after) or `#:`
  comments; skips TypeVar/ParamSpec, dunders, unpacking, chained targets.
  JS/TS: `const` values (exported; UPPER_CASE only in scripts), class
  properties (TS `public_field_definition`, JS `field_definition`), arrow
  properties as methods. Long initializers truncated (`truncate_value`).
- `EXTRACTOR_VERSION` (now 2) in the cache key; `PROMPT_VERSION` 2.
- Renderer: "Constants" section; attributes rendered under their class but
  kept out of the contents list; no "Returns" for values.
- `mode: check`: no generation, no writes, no key/token; reports outdated
  modules, files that would change, pages that would be removed; exit 1,
  annotations, step summary. `CheckOnlyGenerator` + `claude_fingerprint()`.
- Dogfood: `docs/api/` is this repo's own reference (offline), CI job
  "API docs are up to date" runs the action with `mode: check`.
  **After changing anything in `src/`, run `scripts/update-docs.sh`** or CI fails.
- README: check-mode usage, "what counts as API", updated limitations.

**Run 3 (Nov 28, 10:40 PM Phoenix): large files, PR comments.**

Done:
- Chunking (`docgen/chunking.py`): modules over `max-symbols-per-request` (40)
  or `max-chars-per-request` (80k) are documented in chunks of whole top-level
  symbols, each with the module preamble (docstring + imports, capped 8k) and
  only its own source lines; `SymbolBatch` schema per chunk, then one
  `ModuleOverview` request for summary/overview (map then reduce). Any request
  that stops at `max_tokens` is halved by inventory size and retried down to a
  single symbol. Small modules keep the single-request path (no cache churn).
  `max-file-bytes` default raised 200 KB to 500 KB.
- `pr-comment: true` (check mode): one sticky PR comment found by a hidden
  marker (`<!-- code-to-docs:check -->`), paginated search capped at 10 pages;
  created only when stale, updated on every re-run, flips to "up to date".
  PR number from `GITHUB_REF` (`refs/pull/N/merge`). 403 on forks only warns.
  Dogfood CI job uses it (`pull-requests: write`).
- Test guarding that every `action.yml` input is passed as `INPUT_*`.

**Run 4 (Nov 29, 10:40 AM Phoenix): concurrent chunks.**

Done:
- Chunks of one module (and max-tokens halves) are documented concurrently,
  reassembled in source order; overview request only after every chunk.
- `max-concurrency` is now one request budget: `ClaudeDocGenerator` holds a
  `BoundedSemaphore`, taken only around the HTTP call, so module workers and
  chunk workers together never exceed it (no deadlock from nested fan-out).
- On a chunk failure, unstarted chunks are cancelled; a fatal error (401/403/
  404) wins over a per-chunk error so the run still stops.
- Tests: barrier-based proof of parallelism, peak-in-flight bound across three
  chunked modules in the pipeline, ordering with a slow first chunk, fatal
  precedence; both regressions (sequential chunks, no shared slots) verified to
  fail the tests. README "One concurrency budget" design note; action.yml text.
- CI green on run 3's commits.

**Run 5 (Nov 29, 4:40 PM Phoenix): huge classes.**

Done:
- A top-level class over a chunk budget on its own is cut into *slices* of whole
  members (`chunking.Part`); each slice repeats the class header (decorators,
  signature, docstring, capped at 4k chars) marked "context only" after the
  first, the class entry is documented by the first slice only, nested classes
  travel whole. Slices pack with neighbouring symbols like any other part, and
  the header is counted in each slice's char budget.
- Max-tokens halving now reaches into a lone class, down to a single member.
- Chunk prompts that contain a slice get a short note; chunks of whole symbols
  keep their exact prompt (no `PROMPT_VERSION` bump, no cache churn).
- Two chunking tests updated for the new behaviour (a class over budget used to
  stay whole); added 13 tests (coverage/order for every budget, header context,
  truncation, one-member classes, TS classes, halving, prompt note, end to end).
- CI green on run 4's commits.

**Run 6 (Nov 29, 10:40 PM Phoenix): final polish, instance attributes.**

Done:
- Python `self.name = ...` assignments in `__init__` (also inside if/elif/else,
  try/except/finally, with, for, while, match blocks; not nested functions or
  classes) are documented as attributes. Receiver is `__init__`'s first
  parameter; first assignment wins; a class-body declaration wins; dunders,
  `self.a.b`, other objects and chained targets are skipped. A restated
  parameter (`self.url = url`) shows no value. `EXTRACTOR_VERSION` 3.
- Class children are kept in source order; the renderer lists fields before
  methods. Chunking groups a member with the members nested in its lines
  (`_units`), so slices and max-tokens halving never separate `__init__` from
  its attributes and the excerpt sends its lines once.
- Five chunking/parser tests updated for the larger inventory (budgets raised by
  one so each still tests what it did); 7 tests added.
- Regenerated `docs/api` and `examples/sample-output`; README "what counts as
  API", slicing note and limitations updated.
- CI green on run 5's commits.

**Improvement run (Dec 7 2026, 3:20 AM Phoenix): Go support.**

Done:
- `parsing/golang.py` on tree-sitter-go 0.25: exported = upper-case first letter;
  struct -> CLASS with field ATTRIBUTEs (multi-name, embedded named after their
  type, struct tags in the signature), interface -> INTERFACE with method-set
  METHODs (type sets/embedded stay in the signature), other named types and
  `type A = B` -> TYPE_ALIAS, package-level const/var -> CONSTANT (implicit
  `iota` repetition keeps the previous type; `_` skipped). Generic signatures,
  variadic params, unnamed params skipped, receivers stripped.
- Methods nest under their receiver type when it is in the same file (any order);
  otherwise top-level METHOD `Type.Method`, rendered under Functions.
- go doc comment rules: group directly above, package comment, `//go:` directives
  dropped, block comments, trailing `// comment` fallback, single-spec group
  comment. Line ranges start at the doc comment.
- Chunking: a whole part's excerpt and char count include *detached* members
  (children outside the owner's lines); the class header ends before the first
  member inside it. No change for Python/JS (no cache churn, EXTRACTOR_VERSION 3).
- Renderer: "Structs" section title and "Errors" label for Go, `go` fences.
- Defaults: include `**/*.go`; exclude `**/*_test.go`, `**/vendor/**`,
  `**/testdata/**`.
- `tests/fixtures/go_project`, `examples/sample-output-go`, CI action smoke step
  on the Go package, README.

**Improvement run (Dec 12 2026, 3:20 AM Phoenix): Rust support.**

Done:
- `parsing/rust.py` on tree-sitter-rust 0.24: plain `pub` = public (and every
  enclosing inline `mod` public); `pub(crate)`/`pub(super)`/`pub(in ..)` are not.
  struct/union -> CLASS with named-field ATTRIBUTEs (`Cache.capacity`; tuple and
  unit structs keep fields in the signature), enum -> ENUM with variant
  ATTRIBUTEs, trait -> INTERFACE with METHODs + associated type/const ATTRIBUTEs
  (inherit trait visibility), `type` -> TYPE_ALIAS, const/static -> CONSTANT,
  fn -> FUNCTION (async flag, `self` skipped, patterns kept as names),
  `macro_rules!` -> FUNCTION `name!` (public iff `#[macro_export]`, crate root).
- Inherent impl members nest under the type when it is in the same scope (any
  order, `Type::method`); otherwise top-level METHOD. Trait impls skipped.
  Members of a private type are private. Inline `mod` qualifies as `m::Item`;
  `#[cfg(test)]` modules and `mod x;` skipped.
- Docs: `///` and `/** */` above the item, across attributes and plain comments;
  `//!`/`/*! */` module docs; rustdoc-style common-indent removal. Attributes kept
  as `#[...]` decorators (lint levels and `#[doc]` dropped); renderer shows them
  without the `@`. Line ranges start at the first doc comment/attribute.
- `docstrings.py`: rustdoc sections (`# Arguments`, `# Returns`, `# Errors`,
  `# Panics` -> "Panics: ..." raises, `# Examples` code fences only, hidden `# `
  lines dropped); other headings -> bold in prose; headings inside fences ignored.
  Offline generator fingerprint v2 (cache keys change once).
- Renderer: Structs / Traits / "Types and enums" titles and Errors label for Rust.
- Defaults: include `**/*.rs`; exclude `**/target/**`, `**/benches/**`.
- `tests/fixtures/rust_project` (a real crate: `cargo test` passes incl. doc test),
  `examples/sample-output-rust`, `scripts/update-samples.sh` (regenerates the Go
  and Rust samples), CI smoke steps (action on the crate + `cargo test`), README.

**Improver run (Dec 18, 3:20 AM Phoenix): Java.** `parsing/java.py` (tree-sitter-java
0.23):
- class/record -> CLASS, interface/`@interface` -> INTERFACE, enum -> ENUM; fields
  (one per declarator), interface constants, enum constants, record components and
  annotation elements -> ATTRIBUTE children; methods/constructors -> METHOD
  children; nested types nest as `Outer.Inner`. Enum constant bodies, local and
  anonymous classes are not descended into.
- Overloads: methods/constructors are qualified with erased parameter types
  (`Cache.get(K, Function)`, `Map.Entry[]`, `Object...`), so qualified names stay
  unique. Compact record constructor shows the canonical signature.
- Visibility (Javadoc default): top-level `public`; members `public`/`protected`,
  or not `private` in interfaces/annotation types; enclosing types must be API.
- Docs: closest `/** */` (HTML + inline tags -> Markdown: `{@code}`, `{@link}`,
  `{@literal}`, `{@value}`, `<pre>{@code}</pre>` fences, `<p>`, `<ul>/<li>`,
  `<b>/<i>/<code>`, entities; unknown `<...>` kept so `List<String>` survives) or a
  run of `///` Markdown comments (JEP 467). Record components take their doc from
  the record's `@param`. `package-info.java` doc -> module docstring. Annotations
  -> decorators (`@Override`, `@SuppressWarnings` dropped).
- `docstrings.py`: Javadoc `@throws IOException text` (no braces) -> "IOException:
  text"; offline fingerprint v3.
- Renderer: "Enums" title for Java. Defaults: include `**/*.java`; exclude
  `*Test.java`, `*Tests.java`, `*IT.java`, `.gradle/`.
- `tests/fixtures/java_project` (javac -Werror + javadoc -Xdoclint:all clean on
  JDK 25), `examples/sample-output-java`, CI smoke steps, README.

**Improver run (Dec 26, 3:20 AM Phoenix): package pages (Go, Java).**
- `packages.py`: groups modules by directory + `package` clause (`ModuleInfo.package`,
  set by the parsers; majority wins, two files minimum) and merges a type's methods
  from every file. `render_package` writes `<dir>/README.md` (`PACKAGE.md` in the
  repository root): signatures + tables linking to the file pages. No extra requests, no
  manifest or cache-key change (`EXTRACTOR_VERSION` still 3).
- File pages link to their package, and a method declared away from its type links to
  the type. The index has a Packages table. Python/JS/Rust output is unchanged.
- Removal is judged on parsed files plus the manifest, so a failed generation never
  deletes a page; a `README.md` without our marker is neither overwritten nor deleted.
- Compared with `go doc -all` for five standard library packages: nothing missing.

**Improver run (Dec 31, 7:10 PM India time): Rust crate page.**
- `crates.py`: `find_targets` reads `Cargo.toml` (lib name, path, edition); `_load` builds
  the module tree; `_Resolver` resolves `use` paths; `_PublicApi` walks breadth first from
  the root, so the first path found is a shortest one. `render_crate` writes
  `<dir of lib.rs>/README.md` (`PACKAGE.md` in the repository root).
- `parsing/rust.py` also yields `ModuleInfo.scope` (declared visibility, `use`, `mod`);
  `Symbol.is_hidden` marks `#[doc(hidden)]`. File pages list the same symbols as before,
  so `EXTRACTOR_VERSION` is still 3 and nothing is regenerated.
- The pipeline passes every parsed Rust file, not just the documented ones: a `lib.rs` of
  only `mod` and `pub use` has no page but decides what is public.
- Compared with `cargo doc`'s `all.html` for 13 published crates: the only items missing
  are generated by macros or declared in other crates.

## Tests

418 passed (pytest), 98% line coverage (render.py 100%). ruff + ruff format + mypy --strict clean;
docs freshness check clean.
LLM is always mocked: real Anthropic SDK over an `httpx2.MockTransport`.
CI green on run 1's commits and the constants commit.

## Next steps

1. (done in run 4) concurrent chunks.
2. (done in run 5) split one huge class by methods.
3. Prompt caching only pays off above the model's minimum cacheable prefix;
   the system prompt + schema are below it today, so skipped on purpose.
4. (done) CI on run 5's commits is green.
5. (done in run 6) final polish. The build schedule is over; ideas if work
   resumes: tag a `v1` release for `uses: ...@v1`, a README screenshot of a real
   generated PR, attributes first set outside `__init__`, (done Dec 7) Go;
   (done Dec 12) Rust; (done Dec 18) Java; (done Dec 26) Go/Java package
   pages; (done Dec 31) Rust crate page; next: `mod` inside `cfg_if!`, group Go constructors
   (`New`) under the type they return, or Kotlin.

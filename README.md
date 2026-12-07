# code-to-docs

[![CI](https://github.com/mananbatraa/code-to-docs-action/actions/workflows/ci.yml/badge.svg)](https://github.com/mananbatraa/code-to-docs-action/actions/workflows/ci.yml)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

A GitHub Action that keeps a Markdown API reference in sync with your code. It
parses **Python, JavaScript, TypeScript and Go** with [tree-sitter], extracts every
public function, class, method, interface, type alias, enum, constant and
attribute with its exact signature, asks **Claude** to explain what each one
does, and opens a pull request with the result.

- **Signatures come from the parser, prose comes from the model.** The model never
  writes a signature, so it cannot document an API that does not exist.
- **Only changed files cost tokens.** A content-hash manifest stores the model's
  output; unchanged files are re-rendered from it for free, and produce no diff.
- **Structured output.** Claude answers in a JSON schema (summary, description,
  parameters, returns, raises, example per symbol), validated with pydantic.
- **One reviewable PR.** Each run force-updates a single `code-to-docs/update`
  branch and PR, so docs never land on `main` without review (or use `mode: commit`).
- **Works without a key.** `offline: true` builds the same pages from existing
  docstrings and JSDoc, useful for forks and for trying it out.
- **A CI gate for stale docs.** `mode: check` makes no API calls and writes
  nothing; it fails the job (with file annotations) when the committed docs no
  longer match the code. This repository [documents itself](docs/api/README.md)
  and checks it on every push.

[tree-sitter]: https://tree-sitter.github.io/tree-sitter/

## Quick start

1. Add an `ANTHROPIC_API_KEY` secret to your repository.
2. In **Settings → Actions → General → Workflow permissions**, enable
   *Allow GitHub Actions to create and approve pull requests*.
3. Add `.github/workflows/api-docs.yml`:

```yaml
name: API docs
on:
  push:
    branches: [main]
    paths-ignore: ["docs/api/**"]
  workflow_dispatch:

permissions:
  contents: write
  pull-requests: write

concurrency:
  group: api-docs
  cancel-in-progress: false

jobs:
  docs:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: mananbatraa/code-to-docs-action@main
        with:
          anthropic-api-key: ${{ secrets.ANTHROPIC_API_KEY }}
          paths: src
```

The next push to `main` opens a pull request titled *docs: update API reference*
with one page per module under `docs/api/` plus an index at `docs/api/README.md`.
See [`examples/api-docs.yml`](examples/api-docs.yml) and the
[sample output](examples/sample-output/README.md) (generated in offline mode from
the [test fixtures](tests/fixtures/sample_project)), and the
[Go sample output](examples/sample-output-go/README.md) for a small
[generic Go package](tests/fixtures/go_project/cache).

### Fail pull requests whose docs are stale

If you would rather have contributors commit docs with their change (for example
generated locally with `code-to-docs generate`), gate pull requests instead:

```yaml
on: pull_request
jobs:
  api-docs:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: mananbatraa/code-to-docs-action@main
        with:
          mode: check   # no API key, no token, writes nothing
          paths: src
          base-branch: main   # source links in the pages point at main
```

Check mode uses the same model/effort settings as the run that generated the
docs to recognise them, so keep `model`, `effort` and `offline` in sync.

To also tell the author on the pull request itself, add `pr-comment: true` and
grant `permissions: pull-requests: write`. The action then keeps **one** comment
per pull request (found again by a hidden marker): it is posted when docs go
stale, edited on every re-run, and flipped to "up to date" once they are fixed.
Pull requests whose docs were never stale get no comment at all. On forks the
token is read-only, so the comment is skipped with a warning and the check
result is unchanged.

## What a page looks like

````markdown
### `total`

```typescript
function total(items: LineItem[], discount = 0): number
```

Compute the total price of the items.

**Parameters:**

| Name | Type | Default | Description |
| --- | --- | --- | --- |
| `items` | `LineItem[]` |  | Items in the cart. |
| `discount` |  | `0` | Fraction to take off, between 0 and 1. |

**Returns:** The total after discount.

**Throws:**

- RangeError: When discount is outside [0, 1].
````

Each page has a summary, an overview, a table of contents with GitHub-compatible
anchors, sections for classes, interfaces, types and functions, and `[source]`
links to the exact lines (when the repository is known).

## Architecture

```mermaid
flowchart LR
    subgraph Action["GitHub Action (composite, uv)"]
        CLI["cli.py<br/>inputs → Settings"]
        D["discovery.py<br/>glob include/exclude"]
        P["parsing/<br/>tree-sitter Python · JS · TS · TSX · Go"]
        C[("docs/api/.code-to-docs.json<br/>manifest: key → ModuleDoc")]
        G["docgen/<br/>ClaudeDocGenerator ·<br/>DocstringDocGenerator"]
        R["render.py<br/>Markdown + index"]
        PUB["publish.py<br/>git commit/push · PR"]
    end
    API[["Claude API<br/>structured outputs"]]
    GH[["GitHub REST API"]]

    CLI --> D --> P -->|ModuleInfo| C
    C -->|cache miss| G
    G <-->|JSON schema| API
    G -->|ModuleDoc| C
    C -->|cache hit / new| R --> PUB
    PUB --> GH
```

One run, step by step:

```mermaid
sequenceDiagram
    participant W as Workflow
    participant A as code-to-docs
    participant M as Manifest
    participant C as Claude
    participant G as GitHub
    W->>A: push to main
    A->>A: discover + parse every source file (tree-sitter)
    loop each module with public symbols
        A->>M: key = sha256(generator fingerprint, visibility, source)
        alt key unchanged
            M-->>A: cached ModuleDoc
        else changed or new
            A->>C: inventory + source, output_config.format = ModuleDoc schema
            C-->>A: ModuleDoc JSON (validated)
        end
    end
    A->>A: render pages + index, delete pages of removed files
    alt docs changed
        A->>G: force-push code-to-docs/update, create or update PR
    end
```

| Module | Responsibility |
| --- | --- |
| [`parsing/`](src/code_to_docs/parsing) | tree-sitter grammars → language-neutral `ModuleInfo` / `Symbol` (name, kind, signature, parameters, return type, docstring/JSDoc, decorators, line range, visibility). |
| [`discovery.py`](src/code_to_docs/discovery.py) | Walks `paths`, applies gitignore-style `**` globs, always excludes the output dir. |
| [`docgen/claude.py`](src/code_to_docs/docgen/claude.py) | One Messages API request per module (or per chunk of a large one) with `output_config.format` (JSON schema) and `effort`; maps API errors to retryable/fatal. |
| [`docgen/chunking.py`](src/code_to_docs/docgen/chunking.py) | Splits large modules into chunks of whole top-level symbols (or slices of one huge class), each sent with the module preamble. |
| [`docgen/offline.py`](src/code_to_docs/docgen/offline.py) | Same output shape from Google-style, reST and JSDoc docstrings. |
| [`cache.py`](src/code_to_docs/cache.py) | Manifest committed next to the docs; decides which modules need the model. |
| [`render.py`](src/code_to_docs/render.py) | Pure, deterministic Markdown rendering; merges parser facts with model prose by `qualified_name`. |
| [`pipeline.py`](src/code_to_docs/pipeline.py) | Orchestration, thread pool, write-if-changed, stale-page cleanup. |
| [`publish.py`](src/code_to_docs/publish.py) | `git` commit/push and the GitHub REST calls for the PR. |

## Inputs

| Input | Default | Description |
| --- | --- | --- |
| `anthropic-api-key` | | Claude API key. Required unless `offline` is true. |
| `github-token` | `${{ github.token }}` | Token for pushing and the PR. |
| `mode` | `pr` | `pr`, `commit` (push to the triggering branch), `none` (just write files) or `check` (fail if committed docs are stale; no API calls, no key needed). |
| `paths` | `.` | Directories/files to scan (comma or newline separated). |
| `include` | all supported extensions | Globs of files to document. |
| `exclude` | tests, `node_modules`, `dist`, `build`, `*.d.ts`, … | Globs to skip; replaces the defaults. |
| `extend-exclude` | | Globs to skip in addition to the defaults. |
| `output-dir` | `docs/api` | Where pages are written. |
| `include-private` | `false` | Also document `_private` / non-exported / `private` / `#` members. |
| `offline` | `false` | Docstrings only, no API calls. |
| `model` | latest Claude Opus (see [`action.yml`](action.yml)) | Claude model ID. |
| `effort` | `medium` | `low` … `max`; trades thoroughness for cost. |
| `max-tokens` | `16000` | Output token cap per request. |
| `max-symbols-per-request` | `40` | Larger modules are documented in several requests ([chunking](#large-files)). |
| `max-chars-per-request` | `80000` | Same, measured in characters of source. |
| `max-concurrency` | `4` | Most Claude API requests in flight at once, shared by modules and the chunks of large modules. |
| `max-retries` | `4` | SDK retries on 429/5xx/network errors (exponential backoff). |
| `max-file-bytes` | `500000` | Larger files are skipped with a warning instead of truncated. |
| `pr-comment` | `false` | Check mode on pull requests: keep one comment listing stale docs. |
| `fail-on-error` | `true` | Fail the step and skip publishing if any module fails. |
| `base-branch` | triggering branch | Branch the docs describe (PR base, source links). |
| `pr-branch` | `code-to-docs/update` | Branch the action owns and force-pushes. |
| `pr-title`, `commit-message` | `docs: update API reference` | |
| `commit-author-name`, `commit-author-email` | `github-actions[bot]` | |

## Outputs

| Output | Description |
| --- | --- |
| `changed` | `true` if anything under `output-dir` changed (in `check` mode: would change). |
| `files` | Changed files, one per line. |
| `generated-count` | Modules sent to the model this run (cache hits excluded). |
| `failed-count` | Modules that failed. |
| `commit-sha` | The docs commit, if any. |
| `pr-number`, `pr-url` | The opened or updated pull request. |

A run summary table is also written to the job's step summary, and per-file
problems show up as annotations.

## Design decisions

**tree-sitter instead of `ast` or the TypeScript compiler.** One parsing model for
every language, no Node toolchain in the action, and error tolerance: a file with
a syntax error still yields every symbol tree-sitter could recover (and a warning),
instead of failing the run.

**What counts as API.** Functions, classes, methods, interfaces, type aliases and
enums always. Values only when they look deliberate: in Python, module-level names
that are UPPER_CASE, annotated, listed in `__all__` or declared as type aliases
(`log = logging.getLogger()` is not documented, `TypeVar`s are skipped), plus
class-body fields such as dataclass/pydantic fields and enum members, and instance
attributes that `__init__` sets on `self` (also inside `if`/`try`/`with` blocks;
the first assignment wins, and a class-body declaration wins over both), with
PEP 257 attribute docstrings or Sphinx `#:` comments. In JS/TS, exported `const` values and
class properties; arrow-function properties are documented as methods because
that is how they are called. In Go, exported names (upper-case first letter) are
public: functions, struct types (fields, including embedded ones and struct tags,
are their attributes), interfaces (their method set), other named types and
aliases, and package-level `const`/`var` names (an implicit `iota` repetition keeps
the previous spec's type). Doc comments follow `go doc`: the comment group directly
above a declaration, the package comment above `package`, `//go:` directives
dropped, and a trailing `// comment` when there is nothing above.

**Go methods live under their type.** A method declared in the same file as its
receiver type is nested under that type, whatever the order in the file; a
method whose type is in another file of the package is listed under Functions as
`Type.Method`. Chunking knows a member can sit outside its owner's lines: a
type's excerpt is its own lines plus each method's, and line ranges start at the
doc comment, so the model always sees it.

**The model writes prose, never facts.** Claude receives the source plus an
*inventory* of extracted symbols and must return one entry per `qualified_name`.
The renderer takes names, signatures, types, defaults and line numbers from the
parser and only the descriptions from the model; entries for names that do not
exist are dropped. A hallucination can make a sentence wrong, never the API.

**Structured outputs over free-form Markdown.** The response is constrained to the
`ModuleDoc` JSON schema (`output_config.format`), then validated again. That makes
the output renderable in one consistent layout, cacheable as data, and testable.

**Content-addressed cache committed with the docs.** The key is
`sha256(generator fingerprint, visibility, extractor version, source)`, where the
fingerprint covers model, effort and prompt version. Changing any of them
regenerates exactly the affected pages. The manifest stores the structured output, so layout changes to
the renderer re-render everything without a single API call.

**Deterministic rendering, branch links.** Pages are a pure function of their
inputs and are only written when their content changes. Source links point at the
branch, not the commit SHA, so an unrelated commit does not touch every page.

**One owned PR branch.** Each run rebuilds `code-to-docs/update` from the base
branch and force-pushes it, then updates the open PR (or opens one). Reviewers see
one PR that always reflects the latest code instead of a pile of stale ones.
Pushes made with `GITHUB_TOKEN` do not trigger workflows, so there is no loop.

**Check mode reuses the cache key.** Freshness is decided with the same key a real
run uses, so `mode: check` needs neither an API key nor a token: a module is stale
when its key no longer matches the manifest, and a page is stale when re-rendering
it from the manifest would change it (which also catches hand edits). That makes
it safe on pull requests from forks.

**Partial failure is normal.** A rate-limited or refused module is reported (step
summary, annotation, PR body) and keeps its previous prose; the rest of the run
continues. Bad credentials or an unknown model are fatal and stop the run early.
Files over `max-file-bytes` are skipped with a warning rather than silently truncated.

<a id="large-files"></a>
**Large files are chunked, not truncated.** A module over
`max-symbols-per-request` symbols or `max-chars-per-request` characters is split
into chunks of whole top-level symbols, so a class normally travels with its
methods. A class too large for one request on its own is cut into *slices* of whole
members instead; every slice repeats the class header (decorators, signature,
docstring) so the model still knows what it is documenting, the class entry itself
is documented by the first slice only, nested classes are never cut, and an
`__init__` always travels with the attributes it sets. Each chunk is sent with the module preamble (docstring and imports, so types still
resolve) and only its own source lines; a final small request writes the module
summary and overview from the chunk summaries (map, then reduce). If a response
still stops at `max-tokens`, that request is halved and retried, down to a single
symbol or a single class member, so one dense class does not fail a whole file. Small modules keep the
single-request path, so chunking never changes their output or cache keys.

**One concurrency budget.** Modules are documented in parallel, and so are the
chunks of a large module, but both draw from one pool of `max-concurrency`
request slots held only for the length of an HTTP call. A run with one huge file
and a few small ones uses the whole budget instead of sending the huge file's
chunks one by one, and the number of open API requests never exceeds the input,
which keeps rate limits predictable. Chunk results are reassembled in source
order, and a fatal error (bad key, unknown model) in any chunk still stops the run.

**Model choice and cost.** Defaults to the latest Claude Opus model at `medium` effort, one
request per changed module, and enables the API's server-side refusal fallback.
Steady-state cost scales with how much code changes per push, not repo size.

## Run it locally

```bash
uv sync
# Docs from docstrings only, no key needed:
uv run code-to-docs generate --offline --paths src --output-dir docs/api
# With Claude:
ANTHROPIC_API_KEY=sk-ant-... uv run code-to-docs generate --paths src
# See what the parser extracts:
uv run code-to-docs inspect src/code_to_docs/render.py
```

Locally `mode` defaults to `none` (files only). Every action input can also be
passed as an `INPUT_<NAME>` environment variable.

## Development

```bash
uv sync
uv run pytest            # unit + integration tests, LLM mocked
uv run ruff check . && uv run ruff format --check .
uv run mypy              # strict
```

Tests never call the real API: the Claude generator is exercised through the real
Anthropic SDK with a mocked HTTP transport (so the exact request body is asserted),
and publishing runs against real git repositories with a local bare `origin` and a
mocked GitHub REST API. CI runs the suite on Python 3.11–3.13, runs the action
itself, offline, against the sample project, and runs it in `check` mode against
this repository's own [`docs/api`](docs/api/README.md). After changing `src/`,
refresh those docs with `scripts/update-docs.sh`.

## Limitations

- Languages: Python, JavaScript (incl. JSX), TypeScript (incl. TSX), Go. CommonJS
  `module.exports` is not tracked; files without ES exports document every
  top-level declaration. Go is documented file by file, so a type's methods from
  other files of its package appear on those files' pages; `_test.go`, `vendor/`
  and `testdata/` are excluded by default.
- Instance attributes are found in `__init__` only; one first set in another
  method (`self.x = ...` in `connect()`) is not documented, so declare it in the
  class body to include it.
- Files over `max-file-bytes` (500 KB by default) are skipped; anything smaller
  is chunked. A single function, or a single class member, is never cut mid-body,
  so one whose documentation does not fit a response at your `max-tokens` fails
  with a clear error.

## License

[MIT](LICENSE)

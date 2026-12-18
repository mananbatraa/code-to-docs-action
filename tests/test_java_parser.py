"""Java support: extraction, overloads, visibility, Javadoc, rendering and chunking."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from code_to_docs.cli import EXIT_OK, main
from code_to_docs.config import DEFAULT_EXCLUDE, DEFAULT_INCLUDE
from code_to_docs.discovery import discover
from code_to_docs.docgen.chunking import plan_chunks
from code_to_docs.docgen.docstrings import parse_docstring
from code_to_docs.docgen.offline import DocstringDocGenerator
from code_to_docs.models import Language, ModuleInfo, Parameter, Symbol, SymbolKind
from code_to_docs.parsing import language_for, parse_source, parser_for
from code_to_docs.parsing.java import JavaParser, erase, javadoc_to_markdown
from code_to_docs.render import render_module
from tests.conftest import FIXTURES

JAVA_PROJECT = FIXTURES / "java_project"
PACKAGE = JAVA_PROJECT / "src/main/java/dev/codetodocs/cache"


def parse(src: str, path: str = "src/Example.java") -> ModuleInfo:
    return parse_source(path, src)


def fixture(name: str) -> ModuleInfo:
    return parse((PACKAGE / name).read_text(), f"cache/{name}")


def by_name(module: ModuleInfo) -> dict[str, Symbol]:
    return {s.qualified_name: s for s in module.walk()}


def public_names(module: ModuleInfo) -> list[str]:
    return [s.qualified_name for s in module.public_only().walk()]


# -- registry ---------------------------------------------------------------------


def test_java_is_registered() -> None:
    assert language_for("src/Main.java") is Language.JAVA
    assert language_for("LEGACY.JAVA") is Language.JAVA
    assert isinstance(parser_for(Language.JAVA), JavaParser)
    assert Language.JAVA.display_name == "Java"
    assert Language.JAVA.fence == "java"


# -- the fixture package ------------------------------------------------------------


def test_fixture_class_inventory_and_overloads() -> None:
    module = fixture("BoundedCache.java")
    assert not module.has_syntax_errors
    assert module.docstring is None  # the package doc lives in package-info.java
    names = {name: s.is_public for name, s in by_name(module).items()}
    assert names == {
        "BoundedCache": True,
        "BoundedCache.DEFAULT_CAPACITY": True,
        "BoundedCache.stats": True,  # protected: subclasses see it
        "BoundedCache.capacity": False,
        "BoundedCache.policy": False,
        "BoundedCache.clock": False,
        "BoundedCache.entries": False,
        "BoundedCache.listeners": False,
        "BoundedCache.BoundedCache()": True,
        "BoundedCache.BoundedCache(int, EvictionPolicy)": True,
        "BoundedCache.BoundedCache(int, EvictionPolicy, Clock)": False,  # package-private
        "BoundedCache.get(K)": True,
        "BoundedCache.get(K, Function)": True,
        "BoundedCache.put(K, V)": True,
        "BoundedCache.put(K, V, Duration)": True,
        "BoundedCache.addListener(CacheListener)": True,
        "BoundedCache.size()": True,
        "BoundedCache.stats()": True,
        "BoundedCache.remove(K, EvictionPolicy.Cause)": False,
        "BoundedCache.Entry": False,
        "BoundedCache.Entry.value": False,
        "BoundedCache.Entry.expiresAt": False,
        "BoundedCache.Entry.expired(long)": False,
    }


def test_fixture_signatures_and_docs() -> None:
    symbols = by_name(fixture("BoundedCache.java"))
    cache = symbols["BoundedCache"]
    assert cache.kind is SymbolKind.CLASS
    assert cache.signature == "public final class BoundedCache<K, V>"
    assert cache.start_line == 13  # the Javadoc, not the license comment above it
    assert cache.docstring is not None
    assert cache.docstring.startswith(
        "A thread-safe cache that holds at most `capacity` entries.\n\n"
        "When it is full, the `EvictionPolicy` picks"
    )
    assert "```java\nBoundedCache<String, Integer> cache = new BoundedCache<>(2" in cache.docstring
    assert 'cache.get("a"); // Optional[1]\n```' in cache.docstring

    loader = symbols["BoundedCache.get(K, Function)"]
    assert loader.kind is SymbolKind.METHOD
    assert loader.name == "get"
    assert loader.signature == (
        "public synchronized V get(K key, "
        "java.util.function.Function<? super K, ? extends V> loader)"
    )
    assert loader.parameters == (
        Parameter("key", "K"),
        Parameter("loader", "java.util.function.Function<? super K, ? extends V>"),
    )
    assert loader.returns == "V"

    ctor = symbols["BoundedCache.BoundedCache(int, EvictionPolicy)"]
    assert ctor.name == "BoundedCache"
    assert ctor.returns is None
    assert ctor.signature == "public BoundedCache(int capacity, EvictionPolicy policy)"

    constant = symbols["BoundedCache.DEFAULT_CAPACITY"]
    assert constant.kind is SymbolKind.ATTRIBUTE
    assert constant.signature == "public static final int DEFAULT_CAPACITY = 128"
    assert constant.returns == "int"
    assert constant.docstring == "The capacity used by `BoundedCache()`."


def test_fixture_interface_with_markdown_doc_comments() -> None:
    symbols = by_name(fixture("CacheListener.java"))
    listener = symbols["CacheListener"]
    assert listener.kind is SymbolKind.INTERFACE
    assert listener.decorators == ("FunctionalInterface",)
    on_evict = symbols["CacheListener.onEvict(K, V, EvictionPolicy.Cause)"]
    assert on_evict.is_public  # interface members are public unless private
    assert on_evict.docstring == (
        "Called when an entry is evicted.\n\n"
        "Runs under the cache's lock, so it must not call back into the cache.\n\n"
        "@param key the evicted key\n@param value the evicted value\n"
        "@param cause why the entry left"
    )
    assert on_evict.start_line == 11
    assert symbols["CacheListener.noop()"].signature == ("static <K, V> CacheListener<K, V> noop()")


def test_fixture_enum_constants_and_nested_enum() -> None:
    module = fixture("EvictionPolicy.java")
    policy = module.symbols[0]
    assert policy.kind is SymbolKind.ENUM
    assert public_names(module) == [
        "EvictionPolicy",
        "EvictionPolicy.LRU",
        "EvictionPolicy.FIFO",
        "EvictionPolicy.description()",
        "EvictionPolicy.Cause",
        "EvictionPolicy.Cause.SIZE",
        "EvictionPolicy.Cause.EXPIRED",
    ]
    symbols = by_name(module)
    lru = symbols["EvictionPolicy.LRU"]
    assert lru.kind is SymbolKind.ATTRIBUTE
    assert lru.signature == 'LRU("least recently used")'
    assert lru.docstring == "Least recently used: reads move an entry to the back of the line."
    # An enum constructor is always private.
    assert not symbols["EvictionPolicy.EvictionPolicy(String)"].is_public


def test_fixture_record_components_and_canonical_constructor() -> None:
    symbols = by_name(fixture("CacheStats.java"))
    record = symbols["CacheStats"]
    assert record.kind is SymbolKind.CLASS
    assert record.signature == "public record CacheStats(long hits, long misses, int size)"
    hits = symbols["CacheStats.hits"]
    assert hits.kind is SymbolKind.ATTRIBUTE
    assert hits.signature == "long hits"
    assert hits.docstring == "lookups that found a live entry"  # from the record's @param
    compact = symbols["CacheStats.CacheStats(long, long, int)"]
    assert compact.signature == "public CacheStats(long hits, long misses, int size)"
    assert [p.name for p in compact.parameters] == ["hits", "misses", "size"]
    builder = symbols["CacheStats.Builder"]
    assert builder.is_public
    assert [c.qualified_name for c in builder.children if c.is_public] == [
        "CacheStats.Builder.Builder()",
        "CacheStats.Builder.build(int)",
    ]


def test_package_info_is_the_module_docstring() -> None:
    module = fixture("package-info.java")
    assert module.symbols == ()
    assert module.docstring == (
        "A small bounded in-memory cache with pluggable eviction.\n\n"
        "Start with `BoundedCache`; listen to evictions with\n`CacheListener`."
    )
    assert not module.is_empty


# -- visibility ---------------------------------------------------------------------

VISIBILITY_SRC = """\
package p;

class Hidden {
    public void notApi() {}
}

public class Api {
    public int a;
    protected int b;
    int c;
    private int d;

    class PackageNested {
        public void m() {}
    }

    protected static class ProtectedNested {
        public void m() {}
        protected void n() {}
        void o() {}
    }

    public interface Port {
        void send();
        private void helper() {}
        int LIMIT = 3;
        class Nested {}
    }

    public @interface Tag {
        String value() default "";
        int weight();
    }
}

public sealed interface Shape permits Circle {}
"""


def test_visibility_rules() -> None:
    module = parse(VISIBILITY_SRC)
    assert public_names(module) == [
        "Api",
        "Api.a",
        "Api.b",
        "Api.ProtectedNested",
        "Api.ProtectedNested.m()",
        "Api.ProtectedNested.n()",
        "Api.Port",
        "Api.Port.send()",
        "Api.Port.LIMIT",
        "Api.Port.Nested",  # interface members are implicitly public
        "Api.Tag",
        "Api.Tag.value",
        "Api.Tag.weight",
        "Shape",
    ]
    symbols = by_name(module)
    assert not symbols["Hidden.notApi()"].is_public  # the enclosing type is not public
    assert not symbols["Api.PackageNested.m()"].is_public
    assert symbols["Api.Tag"].kind is SymbolKind.INTERFACE
    assert symbols["Api.Tag"].signature == "public @interface Tag"
    assert symbols["Api.Tag.value"].kind is SymbolKind.ATTRIBUTE
    assert symbols["Api.Tag.value"].signature == 'String value() default ""'
    assert symbols["Shape"].signature == "public sealed interface Shape permits Circle"


# -- declarations ---------------------------------------------------------------------


def test_fields_with_several_declarators_and_array_dimensions() -> None:
    module = parse(
        "public class F {\n"
        "    /** Bounds. */\n"
        "    public static final int MIN = 0, MAX = 10;\n"
        "    public int[] grid[];\n"
        "    public final String text =\n"
        '        "a long initializer " + "that keeps going "\n'
        '            + "well past eighty characters, really";\n'
        "}\n"
    )
    symbols = by_name(module)
    assert symbols["F.MIN"].signature == "public static final int MIN = 0"
    assert symbols["F.MAX"].signature == "public static final int MAX = 10"
    assert symbols["F.MIN"].docstring == symbols["F.MAX"].docstring == "Bounds."
    assert symbols["F.MIN"].start_line == 2
    assert symbols["F.grid"].signature == "public int[] grid[]"
    assert symbols["F.grid"].returns == "int[][]"
    assert symbols["F.text"].signature.endswith("…")
    assert len(symbols["F.text"].signature) < 130


def test_overloads_get_distinct_names_from_erased_parameter_types() -> None:
    module = parse(
        "import java.util.*;\n"
        "public class O {\n"
        "    public void add(int x) {}\n"
        "    public void add(long x) {}\n"
        "    public void add(List<String> xs) {}\n"
        "    public void add(Map.Entry<String, int[]>[] es) {}\n"
        "    public void add(String first, Object... rest) {}\n"
        "    public void add(@Deprecated final java.util.Set<?> s) {}\n"
        "    public <T extends Comparable<T>> T max(T a, T b) { return a; }\n"
        "}\n"
    )
    assert [s.qualified_name for s in module.symbols[0].children] == [
        "O.add(int)",
        "O.add(long)",
        "O.add(List)",
        "O.add(Map.Entry[])",
        "O.add(String, Object...)",
        "O.add(Set)",
        "O.max(T, T)",
    ]
    names = [s.qualified_name for s in module.walk()]
    assert len(names) == len(set(names))
    varargs = by_name(module)["O.add(String, Object...)"]
    assert varargs.parameters == (Parameter("first", "String"), Parameter("rest", "Object..."))


@pytest.mark.parametrize(
    ("type_text", "erased"),
    [
        ("int", "int"),
        ("Map<K, List<V>>[]", "Map[]"),
        ("java.util.List<T>", "List"),
        ("java.util.Map.Entry<K, V>", "Map.Entry"),
        ("String...", "String..."),
        ("int[][]", "int[][]"),
        ("byte[]...", "byte[]..."),
        ("@Nullable String", "String"),
        ("@A(x = 1) Foo<Bar>", "Foo"),
    ],
)
def test_erase(type_text: str, erased: str) -> None:
    assert erase(type_text) == erased


def test_annotations_become_decorators_and_leave_the_signature() -> None:
    module = parse(
        "public class A {\n"
        "    @Override\n"
        '    @SuppressWarnings("unchecked")\n'
        '    @Deprecated(since = "2.0", forRemoval = true)\n'
        '    public String toString() { return ""; }\n'
        "    @SafeVarargs public final void each(@NonNull String... xs) {}\n"
        "}\n"
    )
    symbols = by_name(module)
    to_string = symbols["A.toString()"]
    assert to_string.decorators == ('Deprecated(since = "2.0", forRemoval = true)',)
    assert to_string.signature == "public String toString()"
    assert to_string.start_line == 2
    each = symbols["A.each(String...)"]
    assert each.decorators == ("SafeVarargs",)
    assert each.signature == "public final void each(@NonNull String... xs)"


def test_abstract_methods_and_generic_classes() -> None:
    module = parse(
        "public abstract class Repo<T extends Entity, ID>\n"
        "        extends Base<T> implements AutoCloseable, Iterable<T> {\n"
        "    public abstract Optional<T> find(ID id) throws IOException, SQLException;\n"
        "}\n"
    )
    repo = module.symbols[0]
    assert repo.signature == (
        "public abstract class Repo<T extends Entity, ID> extends Base<T> "
        "implements AutoCloseable, Iterable<T>"
    )
    find = repo.children[0]
    assert find.qualified_name == "Repo.find(ID)"
    assert find.signature == (
        "public abstract Optional<T> find(ID id) throws IOException, SQLException"
    )


def test_enum_constant_with_body_and_annotations() -> None:
    module = parse(
        "public enum Op {\n"
        "    /** Adds. */\n"
        '    PLUS("+") { int apply(int a, int b) { return a + b; } },\n'
        '    @Deprecated MINUS("-") { int apply(int a, int b) { return a - b; } };\n'
        "    Op(String s) {}\n"
        "    abstract int apply(int a, int b);\n"
        "}\n"
    )
    symbols = by_name(module)
    assert symbols["Op.PLUS"].signature == 'PLUS("+")'
    assert symbols["Op.PLUS"].docstring == "Adds."
    assert symbols["Op.MINUS"].signature == 'MINUS("-")'
    assert symbols["Op.MINUS"].decorators == ("Deprecated",)
    # The constants' class bodies are implementation detail, not API.
    assert "Op.PLUS.apply(int, int)" not in symbols


# -- doc comments ---------------------------------------------------------------------


def test_doc_comment_rules() -> None:
    module = parse(
        "/* License header: not docs. */\n"
        "package p;\n"
        "\n"
        "/** Real docs. */\n"
        "// an ordinary comment between docs and declaration\n"
        "public class A {\n"
        "    /* plain block comment */\n"
        "    public void plain() {}\n"
        "\n"
        "    /**/\n"
        "    public void empty() {}\n"
        "\n"
        "    /// First markdown line.\n"
        "    ///   indented continuation\n"
        "\n"
        "    /// Second run wins: it is the closest.\n"
        "    public void markdown() {}\n"
        "\n"
        "    /** Old. */\n"
        "    /** New. */\n"
        "    public void two() {}\n"
        "}\n"
    )
    assert module.docstring is None  # a plain comment above `package` is not a doc
    symbols = by_name(module)
    assert symbols["A"].docstring == "Real docs."
    assert symbols["A"].start_line == 4
    assert symbols["A.plain()"].docstring is None
    assert symbols["A.empty()"].docstring is None
    assert symbols["A.markdown()"].docstring == "Second run wins: it is the closest."
    assert symbols["A.markdown()"].start_line == 16
    assert symbols["A.two()"].docstring == "New."


def test_markdown_doc_comment_keeps_relative_indentation() -> None:
    module = parse(
        "public class A {\n"
        "    /// Steps:\n"
        "    ///\n"
        "    /// ```java\n"
        "    /// if (ok) {\n"
        "    ///     run();\n"
        "    /// }\n"
        "    /// ```\n"
        "    public void m() {}\n"
        "}\n"
    )
    assert by_name(module)["A.m()"].docstring == (
        "Steps:\n\n```java\nif (ok) {\n    run();\n}\n```"
    )


def test_javadoc_to_markdown_inline_tags() -> None:
    comment = (
        "/**\n"
        " * See {@link java.util.Map.Entry#getKey() the key}, {@link #get(Object)},\n"
        " * {@linkplain Cache caches}, {@link Cache#put}, {@value #MAX} and {@code Map<K, V>}.\n"
        " * {@inheritDoc} {@literal a<b>} {@code {nested}} {@systemProperty user.home}\n"
        ' * {@index cache "cache entry"} and an unbalanced {@code brace\n'
        " */"
    )
    assert javadoc_to_markdown(comment) == (
        "See the key, `get(Object)`,\n"
        "caches, `Cache.put`, `MAX` and `Map<K, V>`.\n"
        " a<b> `{nested}` `user.home`\n"
        'cache "cache entry and an unbalanced {@code brace'
    )


def test_javadoc_to_markdown_html() -> None:
    comment = (
        "/**\n"
        " * Summary with <b>bold</b>, <i>italic</i>, <code>code</code> and List<String>.\n"
        " * <p>\n"
        ' * Second paragraph &lt;escaped&gt; &amp; <a href="https://x">a link</a>.<br>\n'
        " * Next line.\n"
        " * <ul>\n"
        " *   <li>one</li>\n"
        " *   <li>two {@code x<y>}</li>\n"
        " * </ul>\n"
        " * <pre>\n"
        " *   if (a &lt; b) {\n"
        " *       swap();\n"
        " *   }\n"
        " * </pre>\n"
        " * <pre>{@code\n"
        " * Map<String, List<Integer>> m = new HashMap<>();\n"
        " * }</pre>\n"
        " * @param x the {@code x}\n"
        " */"
    )
    assert javadoc_to_markdown(comment) == (
        "Summary with **bold**, *italic*, `code` and List<String>.\n\n"
        "Second paragraph <escaped> & a link.\n"
        "Next line.\n\n"
        "- one\n"
        "- two `x<y>`\n\n"
        "```java\nif (a < b) {\n    swap();\n}\n```\n\n"
        "```java\nMap<String, List<Integer>> m = new HashMap<>();\n```\n\n"
        "@param x the `x`"
    )


@pytest.mark.parametrize("comment", ["/***/", "/** */", "/**\n *\n */"])
def test_empty_javadoc(comment: str) -> None:
    assert javadoc_to_markdown(comment) is None


def test_javadoc_block_tags_parse() -> None:
    doc = parse_docstring(
        "Loads it.\n\n"
        "@param <T> the type\n"
        "@param path where to read\n"
        "    from disk\n"
        "@return the value\n"
        "@throws IOException if the file cannot be read\n"
        "@throws java.io.UncheckedIOException when wrapped\n"
        "@exception IllegalStateException\n"
        "@throws {TypeError} JSDoc style still works\n"
        "@throws Will throw when the input is empty\n"
        "@since 1.2"
    )
    assert doc.summary == "Loads it."
    assert doc.params == {"path": "where to read from disk"}
    assert doc.returns == "the value"
    assert doc.raises == [
        "IOException: if the file cannot be read",
        "java.io.UncheckedIOException: when wrapped",
        "IllegalStateException",
        "TypeError: JSDoc style still works",
        "Will throw when the input is empty",
    ]


# -- discovery and rendering ----------------------------------------------------------


def test_default_globs_include_java_and_skip_tests_and_build_output(tmp_path: Path) -> None:
    assert "**/*.java" in DEFAULT_INCLUDE
    root = tmp_path / "repo"
    shutil.copytree(JAVA_PROJECT, root)
    for extra in (
        "src/test/java/dev/codetodocs/cache/BoundedCacheTest.java",
        "src/main/java/dev/codetodocs/cache/CacheTests.java",
        "src/main/java/dev/codetodocs/cache/CacheIT.java",
        "target/generated-sources/Gen.java",
        "build/generated/Gen.java",
        ".gradle/caches/X.java",
    ):
        (root / extra).parent.mkdir(parents=True, exist_ok=True)
        (root / extra).write_text("class X {}\n")
    found = discover(root, (".",), DEFAULT_INCLUDE, DEFAULT_EXCLUDE, "docs/api")
    assert [f.path.rsplit("/", 1)[-1] for f in found] == [
        "BoundedCache.java",
        "CacheListener.java",
        "CacheStats.java",
        "EvictionPolicy.java",
        "package-info.java",
    ]


def test_render_java_module() -> None:
    module = fixture("EvictionPolicy.java").public_only()
    page = render_module(module, DocstringDocGenerator().generate(module))
    assert "<sub>Java</sub>" in page
    assert "## Enums" in page and "## Types" not in page
    assert "```java\npublic enum EvictionPolicy\n```" in page
    assert "#### `EvictionPolicy.LRU`" in page
    assert "Cause.SIZE" in page

    module = fixture("BoundedCache.java").public_only()
    page = render_module(module, DocstringDocGenerator().generate(module))
    assert "## Classes" in page
    assert "#### `BoundedCache.put(K, V, Duration)`" in page
    assert "| `ttl` | `Duration` | how long the entry lives; `null` for forever |" in page
    assert "**Throws:**\n\n- IllegalArgumentException: if `capacity` is not positive" in page
    assert "**Returns:** the cached or computed value" in page
    # Overloads and the field/method pair get distinct anchors.
    assert "(#boundedcachegetk)" in page and "(#boundedcachegetk-function)" in page
    assert "(#boundedcachestats-1)" in page
    assert "remove" not in page and "Entry" not in page

    module = fixture("CacheListener.java").public_only()
    page = render_module(module, DocstringDocGenerator().generate(module))
    assert "`@FunctionalInterface`" in page
    assert "| `cause` | `EvictionPolicy.Cause` | why the entry left |" in page


# -- chunking -------------------------------------------------------------------------


def test_big_class_is_sliced_by_members() -> None:
    methods = "\n".join(
        f"    /** Method {i}. */\n    public int m{i}(int x) {{ return x + {i}; }}\n"
        for i in range(12)
    )
    module = parse(f"/** Big. */\npublic class Big {{\n{methods}}}\n")
    chunks = plan_chunks(module, max_symbols=5, max_chars=100_000)
    assert len(chunks) > 1
    flat = [s.qualified_name for c in chunks for s in c.walk()]
    assert set(flat) == {s.qualified_name for s in module.walk()}


# -- end to end -----------------------------------------------------------------------


def test_offline_generate_documents_a_java_package(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    shutil.copytree(JAVA_PROJECT, root)
    env = {
        "GITHUB_WORKSPACE": str(root),
        "GITHUB_OUTPUT": str(tmp_path / "output.txt"),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"),
        "INPUT_OFFLINE": "true",
    }
    assert main(["generate"], env) == EXIT_OK
    docs = root / "docs/api/src/main/java/dev/codetodocs/cache"
    page = (docs / "BoundedCache.java.md").read_text()
    assert "### `BoundedCache`" in page
    assert "#### `BoundedCache.get(K, Function)`" in page
    stats = (docs / "CacheStats.java.md").read_text()
    assert "lookups that found a live entry" in stats
    index = (root / "docs/api/README.md").read_text()
    assert "| Java | A small bounded in-memory cache with pluggable eviction. |" in index


@pytest.mark.parametrize(
    "src",
    [
        "",
        "package p;\n",
        "/** Only package docs. */\npackage p;\n",
        "import java.util.List;\n",
        "module m { requires java.base; }\n",
        "public class Broken { void m( }\n",
        "void main() { System.out.println(1); }\n",  # Java 25 compact source file
    ],
)
def test_small_and_odd_files(src: str) -> None:
    module = parse(src)
    assert all(s.qualified_name for s in module.walk())


def test_record_component_docs_span_lines_and_stop_at_the_next_tag() -> None:
    module = parse(
        "/**\n"
        " * A point.\n"
        " *\n"
        " * @param x the horizontal\n"
        " *          coordinate\n"
        " * @param y the vertical one\n"
        " * @see Line\n"
        " *      not part of y\n"
        " */\n"
        "public record Point(int x, int y, int... rest) {}\n"
    )
    symbols = by_name(module)
    assert symbols["Point.x"].docstring == "the horizontal coordinate"
    assert symbols["Point.y"].docstring == "the vertical one"
    assert symbols["Point.rest"].docstring is None
    assert symbols["Point.rest"].signature == "int... rest"

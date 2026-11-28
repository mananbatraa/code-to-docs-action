from __future__ import annotations

import pytest

from code_to_docs.models import Language, ModuleInfo, Parameter, SymbolKind
from code_to_docs.parsing import parse_source
from code_to_docs.parsing.javascript import JavaScriptParser
from tests.conftest import FIXTURES


def parse(src: str, path: str = "mod.ts") -> ModuleInfo:
    return parse_source(path, src)


def test_typescript_fixture() -> None:
    path = FIXTURES / "sample_project/web/cart.ts"
    module = parse(path.read_text(), "web/cart.ts")
    assert module.language is Language.TYPESCRIPT
    assert module.docstring == "Shopping cart helpers."
    assert [s.qualified_name for s in module.walk()] == [
        "LineItem",
        "total",
        "Cart",
        "Cart.items",
        "Cart.add",
        "Cart.reset",
        "Cart.empty",
        "formatPrice",
        "internalHelper",
    ]
    public = [s.qualified_name for s in module.public_only().walk()]
    assert "Cart.reset" not in public  # private method
    assert "Cart.items" not in public  # private field
    assert "internalHelper" not in public  # not exported from a module with exports

    total = module.symbols[1]
    assert total.signature == "function total(items: LineItem[], discount = 0): number"
    assert total.parameters == (Parameter("items", "LineItem[]"), Parameter("discount", None, "0"))
    assert total.returns == "number"
    assert total.docstring is not None
    assert total.docstring.startswith("Compute the total price of the items.")
    assert "@throws {RangeError}" in total.docstring


def test_interface_keeps_full_text() -> None:
    (iface,) = parse("export interface P {\n  a: string;\n  b?: number;\n}\n").symbols
    assert iface.kind is SymbolKind.INTERFACE
    assert iface.signature == "interface P {\n  a: string;\n  b?: number;\n}"


def test_long_type_declarations_are_truncated() -> None:
    body = "\n".join(f"  f{i}: string;" for i in range(60))
    (iface,) = parse(f"export interface Big {{\n{body}\n}}\n").symbols
    assert iface.signature.endswith("// …")
    assert iface.signature.count("\n") == 40


def test_type_alias_and_enum() -> None:
    module = parse("export type Id = string | number;\nexport enum Color { Red, Green }\n")
    alias, enum = module.symbols
    assert alias.kind is SymbolKind.TYPE_ALIAS
    assert alias.signature == "type Id = string | number;"
    assert enum.kind is SymbolKind.ENUM


def test_arrow_functions_and_function_expressions() -> None:
    src = (
        "export const add = async (a: number, b: number = 1): Promise<number> => a + b;\n"
        "export const id = x => x;\n"
        "export const legacy = function (y) { return y; };\n"
        "export const notAFunction = 42;\n"
    )
    module = parse(src)
    add, ident, legacy, value = module.symbols
    assert add.signature == "async add(a: number, b: number = 1): Promise<number>"
    assert add.is_async
    assert add.parameters == (Parameter("a", "number"), Parameter("b", "number", "1"))
    assert ident.signature == "id(x)"
    assert ident.parameters == (Parameter("x"),)
    assert legacy.signature == "legacy(y)"
    assert value.kind is SymbolKind.CONSTANT
    assert value.signature == "const notAFunction = 42"


def test_optional_and_rest_parameters() -> None:
    (fn,) = parse("export function f(a?: string, ...rest: number[]) {}\n").symbols
    assert fn.parameters == (Parameter("a?", "string"), Parameter("...rest", "number[]"))


def test_destructured_parameters_javascript() -> None:
    (fn,) = parse("function f({ a, b }, [c], d = 2, ...e) {}\n", "x.js").symbols
    assert [p.name for p in fn.parameters] == ["{ a, b }", "[c]", "d", "...e"]
    assert fn.parameters[2].default == "2"


def test_class_members() -> None:
    src = (
        "export abstract class Repo<T> extends Base implements Store {\n"
        "  /** Create it. */\n"
        "  constructor(private readonly db: Db) { super(); }\n"
        "  async get(id: string): Promise<T> { return this.db.get(id); }\n"
        "  protected hidden(): void {}\n"
        "  #secret() {}\n"
        "  static create(): Repo<any> { return null as any; }\n"
        "  get size(): number { return 0; }\n"
        "  abstract save(item: T): void;\n"
        "}\n"
    )
    module = parse(src)
    cls = module.symbols[0]
    assert cls.signature == "abstract class Repo<T> extends Base implements Store"
    members = {c.name: c for c in cls.children}
    assert set(members) == {"constructor", "get", "hidden", "#secret", "create", "size", "save"}
    assert members["constructor"].docstring == "Create it."
    assert members["get"].is_async
    assert members["get"].returns == "Promise<T>"
    assert members["create"].signature == "static create(): Repo<any>"
    assert members["size"].signature == "get size(): number"
    assert members["save"].signature == "abstract save(item: T): void"
    assert not members["hidden"].is_public
    assert not members["#secret"].is_public
    public = [c.name for c in module.public_only().symbols[0].children]
    assert public == ["constructor", "get", "create", "size", "save"]


def test_script_without_exports_documents_everything() -> None:
    path = FIXTURES / "sample_project/web/util.js"
    module = parse(path.read_text(), "web/util.js")
    assert module.language is Language.JAVASCRIPT
    assert [s.name for s in module.public_only().symbols] == ["debounce", "once"]
    debounce = module.symbols[0]
    assert debounce.docstring is not None and debounce.docstring.startswith("Debounce")
    assert debounce.parameters[1] == Parameter("wait", None, "100")


def test_export_clause_marks_local_declarations_public() -> None:
    module = parse("function a() {}\nfunction b() {}\nexport { a };\n")
    assert [s.name for s in module.public_only().symbols] == ["a"]


def test_reexport_from_other_module_does_not_export_locals() -> None:
    module = parse("function a() {}\nexport { a } from './other';\n")
    assert module.public_only().symbols == ()


def test_default_exports() -> None:
    module = parse("export default function () { return 1; }\n", "x.js")
    (fn,) = module.symbols
    assert fn.name == "default"
    assert fn.signature == "export default function ()"
    module = parse("export default class Widget {}\n", "x.js")
    assert module.symbols[0].name == "Widget"
    assert module.symbols[0].kind is SymbolKind.CLASS
    module = parse("export default (a, b) => a + b;\n", "x.js")
    assert module.symbols[0].signature == "export default default(a, b)"


def test_class_expression_assigned_to_const() -> None:
    (cls,) = parse("export const Thing = class { run() {} };\n").symbols
    assert cls.kind is SymbolKind.CLASS
    assert cls.name == "Thing"
    assert cls.signature == "class Thing"
    assert [c.qualified_name for c in cls.children] == ["Thing.run"]


def test_jsdoc_must_be_adjacent() -> None:
    src = "/** Detached. */\n\nexport function a() {}\n/** Attached. */\nexport function b() {}\n"
    module = parse(src)
    a, b = module.symbols
    assert a.docstring is None
    assert b.docstring == "Attached."
    assert module.docstring == "Detached."


def test_plain_comments_are_not_docs() -> None:
    (fn,) = parse("// not jsdoc\nexport function a() {}\n").symbols
    assert fn.docstring is None


def test_jsdoc_cleanup() -> None:
    src = "/**\n * Line one.\n *\n * Line two.\n */\nexport function a() {}\n"
    assert parse(src).symbols[0].docstring == "Line one.\n\nLine two."


def test_generator_and_declare_function() -> None:
    module = parse("export function* gen() {}\ndeclare function ext(a: string): void;\n")
    assert [s.name for s in module.symbols] == ["gen", "ext"]
    assert module.symbols[1].signature == "function ext(a: string): void"


def test_overload_signatures() -> None:
    module = parse(
        "export function f(a: string): string;\n"
        "export function f(a: number): number;\n"
        "export function f(a: any) { return a; }\n"
    )
    assert [s.signature for s in module.symbols] == [
        "function f(a: string): string",
        "function f(a: number): number",
        "function f(a: any)",
    ]


def test_tsx_component() -> None:
    src = (
        "/** Greets someone. */\n"
        "export function Hello({ name }: { name: string }) {\n"
        "  return <div>Hello {name}</div>;\n"
        "}\n"
    )
    module = parse(src, "Hello.tsx")
    assert module.language is Language.TSX
    assert not module.has_syntax_errors
    (fn,) = module.symbols
    assert fn.docstring == "Greets someone."
    assert fn.parameters == (Parameter("{ name }", "{ name: string }"),)


def test_jsx_in_javascript() -> None:
    module = parse("export const App = () => <main />;\n", "App.jsx")
    assert not module.has_syntax_errors
    assert module.symbols[0].name == "App"


def test_decorators_are_kept_out_of_signature() -> None:
    src = "@Component({ selector: 'x' })\nexport class Widget {\n  @Input() size = 1;\n}\n"
    module = parse(src)
    (cls,) = module.symbols
    assert cls.name == "Widget"
    assert cls.signature == "class Widget"
    assert cls.decorators == ("Component({ selector: 'x' })",)


def test_rejects_python_language() -> None:
    with pytest.raises(ValueError):
        JavaScriptParser(Language.PYTHON)

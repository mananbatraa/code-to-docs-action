"""Constants, type aliases, class attributes (extractor v2) and instance attributes (v3)."""

from __future__ import annotations

from code_to_docs.docgen import DocstringDocGenerator
from code_to_docs.docgen.schema import ModuleDoc, SymbolDoc
from code_to_docs.models import ModuleInfo, Symbol, SymbolKind
from code_to_docs.parsing import parse_source
from code_to_docs.parsing.base import MAX_VALUE_CHARS, truncate_value
from code_to_docs.render import render_module


def by_name(module: ModuleInfo) -> dict[str, Symbol]:
    return {s.qualified_name: s for s in module.walk()}


PY = '''\
"""Settings."""
import logging
from typing import TypeAlias, TypeVar

log = logging.getLogger(__name__)
T = TypeVar("T")
P = typing.ParamSpec("P")

#: How many times a request is retried.
#: Zero disables retries.
MAX_RETRIES: int = 3

TIMEOUT = 30.0
"""Seconds before a request is abandoned."""

level: str = "info"
_SECRET = "x"
a, b = 1, 2
X = Y = 0
type Pair = tuple[int, int]
Vector: TypeAlias = "list[float]"
__version__ = "1.0"


class Color(Enum):
    RED = 1
    """Stop."""
    GREEN = 2


@dataclass
class Config:
    """Runtime config."""

    name: str
    retries: int = MAX_RETRIES
    _cache: dict[str, int] = field(default_factory=dict)
    __slots__ = ("name",)

    def load(self) -> None:
        self.extra = 1
'''


def test_python_module_level_values() -> None:
    syms = by_name(parse_source("cfg.py", PY))
    assert "log" not in syms  # lower-case, unannotated: implementation detail
    assert "T" not in syms and "P" not in syms  # typing machinery
    assert "a" not in syms and "X" not in syms  # unpacking / chained targets
    assert "__version__" not in syms

    retries = syms["MAX_RETRIES"]
    assert retries.kind is SymbolKind.CONSTANT
    assert retries.signature == "MAX_RETRIES: int = 3"
    assert retries.returns == "int"
    assert retries.docstring == "How many times a request is retried.\nZero disables retries."
    assert (retries.start_line, retries.end_line) == (11, 11)

    assert syms["TIMEOUT"].docstring == "Seconds before a request is abandoned."
    assert syms["level"].kind is SymbolKind.CONSTANT  # annotated: part of the API
    assert syms["level"].docstring is None
    assert not syms["_SECRET"].is_public

    pair, vector = syms["Pair"], syms["Vector"]
    assert pair.kind is vector.kind is SymbolKind.TYPE_ALIAS
    assert pair.signature == "type Pair = tuple[int, int]"
    assert vector.signature == 'Vector: TypeAlias = "list[float]"'


def test_python_class_attributes() -> None:
    syms = by_name(parse_source("cfg.py", PY))
    assert [c.name for c in syms["Config"].children] == ["name", "retries", "_cache", "load"]
    name, retries, cache = syms["Config"].children[:3]
    assert name.kind is SymbolKind.ATTRIBUTE
    assert name.qualified_name == "Config.name"
    assert name.signature == "name: str"
    assert retries.signature == "retries: int = MAX_RETRIES"
    assert not cache.is_public
    assert "Config.extra" not in syms  # instance attributes are not declarations

    red, green = syms["Color"].children
    assert red.signature == "RED = 1"
    assert red.docstring == "Stop."
    assert green.docstring is None


def test_python_dunder_all_exports_lower_case_values() -> None:
    module = parse_source("m.py", '__all__ = ["registry"]\nregistry = {}\nother = []\n')
    syms = by_name(module)
    assert syms["registry"].is_public
    assert "other" not in syms


def test_python_attribute_docstring_must_follow_directly() -> None:
    module = parse_source("m.py", 'LIMIT = 1\n\n\n"""Not attached."""\n')
    assert module.symbols[0].docstring is None


def test_long_values_are_truncated() -> None:
    value = "[" + ", ".join(str(i) for i in range(100)) + "]"
    (sym,) = parse_source("m.py", f"NUMBERS = {value}\n").symbols
    shown = sym.signature.removeprefix("NUMBERS = ")
    assert len(shown) <= MAX_VALUE_CHARS
    assert shown.endswith("…")
    assert truncate_value("{\n  a: 1,\n  b: 2\n}") == "{ a: 1, b: 2 }"


TS = """\
/** Largest page size the API accepts. */
export const MAX_PAGE = 100;
export const DEFAULTS: Options = {
  page: 1,
};
export let counter = 0;
export const { a, b } = obj;
const hidden = 1;

export class Client {
  /** Base URL of the API. */
  readonly baseUrl: string;
  private token?: string;
  static VERSION = "2";
  #inflight = 0;
  @Input() label = "client";
  /** Called on every response. */
  onResponse = async (res: Response): Promise<void> => {};

  get(path: string): Promise<Response> {}
}
"""


def test_typescript_constants() -> None:
    module = parse_source("client.ts", TS)
    syms = by_name(module)
    assert "counter" not in syms  # `let` is mutable state, not a constant
    assert "a" not in syms  # destructuring
    assert syms["MAX_PAGE"].signature == "const MAX_PAGE = 100"
    assert syms["MAX_PAGE"].docstring == "Largest page size the API accepts."
    assert syms["DEFAULTS"].signature == "const DEFAULTS: Options = { page: 1, }"
    assert syms["DEFAULTS"].returns == "Options"
    assert syms["DEFAULTS"].end_line == 5
    assert not syms["hidden"].is_public  # not exported from a module


def test_typescript_class_fields() -> None:
    syms = by_name(parse_source("client.ts", TS))
    names = [c.name for c in syms["Client"].children]
    assert names == ["baseUrl", "token", "VERSION", "#inflight", "label", "onResponse", "get"]
    base = syms["Client.baseUrl"]
    assert base.kind is SymbolKind.ATTRIBUTE
    assert base.signature == "readonly baseUrl: string"
    assert base.returns == "string"
    assert base.docstring == "Base URL of the API."
    assert not syms["Client.token"].is_public
    assert not syms["Client.#inflight"].is_public
    assert syms["Client.VERSION"].signature == 'static VERSION = "2"'
    label = syms["Client.label"]
    assert label.decorators == ("Input()",)
    assert label.signature == 'label = "client"'

    handler = syms["Client.onResponse"]
    assert handler.kind is SymbolKind.METHOD
    assert handler.signature == "onResponse(res: Response): Promise<void>"
    assert handler.is_async
    assert handler.docstring == "Called on every response."
    assert [p.name for p in handler.parameters] == ["res"]


def test_javascript_field_definitions_and_script_constants() -> None:
    src = (
        "const API_URL = 'x';\nconst el = document.body;\nclass Counter { count = 0; static #n; }\n"
    )
    module = parse_source("app.js", src)
    syms = by_name(module)
    assert syms["API_URL"].is_public  # script: UPPER_CASE constants are its API
    assert not syms["el"].is_public
    assert syms["Counter.count"].signature == "count = 0"
    assert not syms["Counter.#n"].is_public
    assert [s.qualified_name for s in module.public_only().walk()] == [
        "API_URL",
        "Counter",
        "Counter.count",
    ]


def test_render_constants_section_and_attributes() -> None:
    src = '"""Mod."""\nLIMIT: int = 5\n\nclass Box:\n    size: int = 1\n    """Edge length."""\n'
    module = parse_source("box.py", src)
    doc = DocstringDocGenerator().generate(module)
    page = render_module(module, doc)
    assert page.index("## Classes") < page.index("## Constants")
    assert "### `LIMIT`" in page
    assert "```python\nLIMIT: int = 5\n```" in page
    assert "#### `Box.size`" in page
    assert "Edge length." in page
    assert "- [`LIMIT`](#limit)" in page
    assert "[`Box.size`]" not in page  # attributes stay out of the contents


def test_values_never_render_returns() -> None:
    module = parse_source("m.py", "LIMIT: int = 5\n")
    doc = ModuleDoc(
        summary="",
        overview="",
        symbols=[
            SymbolDoc(
                qualified_name="LIMIT",
                summary="Upper bound.",
                description="",
                parameters=[],
                returns="an int",
                raises=[],
                example="",
            )
        ],
    )
    page = render_module(module, doc)
    assert "Upper bound." in page
    assert "Returns" not in page


INIT = '''\
class Client:
    """A client."""

    timeout: float = 3.0

    def __init__(self, base_url: str, retries: int = 3, *, debug: bool = False) -> None:
        self.base_url = base_url
        """Root URL every request is relative to."""
        self.retries: int = retries
        #: Open sessions by host.
        self.sessions = {}
        self.timeout = 5.0
        self._lock = None
        self.retries = 0
        if debug:
            self.trace = []
        try:
            self.socket = None
        except OSError:
            pass

        def callback() -> None:
            self.hidden = 1

        self.config.verbose = debug
        other.x = 1
        self.a = self.b = 2
        self.__dict__ = {}

    def get(self, path: str) -> None:
        self.last_path = path
'''


def test_python_instance_attributes_set_in_init() -> None:
    module = parse_source("client.py", INIT)
    (client,) = module.symbols
    assert [c.qualified_name for c in client.children] == [
        "Client.timeout",
        "Client.__init__",
        "Client.base_url",
        "Client.retries",
        "Client.sessions",
        "Client._lock",
        "Client.trace",
        "Client.socket",
        "Client.get",
    ]
    symbols = by_name(module)
    base_url = symbols["Client.base_url"]
    assert base_url.kind is SymbolKind.ATTRIBUTE
    assert base_url.signature == "base_url"  # a restated parameter is not shown
    assert base_url.docstring == "Root URL every request is relative to."
    assert base_url.start_line == base_url.end_line == 7
    assert symbols["Client.retries"].signature == "retries: int"  # first assignment wins
    assert symbols["Client.sessions"].signature == "sessions = {}"
    assert symbols["Client.sessions"].docstring == "Open sessions by host."
    # The class-body declaration wins over the assignment in __init__.
    assert symbols["Client.timeout"].signature == "timeout: float = 3.0"
    assert symbols["Client.trace"].signature == "trace = []"
    assert not symbols["Client._lock"].is_public
    assert "Client._lock" not in [s.qualified_name for s in module.public_only().walk()]


def test_instance_attributes_use_the_receiver_name_and_skip_static_init() -> None:
    src = (
        "class A:\n"
        "    def __init__(this, x):\n"
        "        this.x = x\n"
        "        self.y = 1\n"
        "class B:\n"
        "    def __init__():\n"
        "        pass\n"
        "class C:\n"
        "    @some_decorator\n"
        "    def __init__(self):\n"
        "        self.z = 2\n"
    )
    names = [s.qualified_name for s in parse_source("m.py", src).walk()]
    assert "A.x" in names
    assert "A.y" not in names
    assert [n for n in names if n.startswith("B.")] == ["B.__init__"]
    assert "C.z" in names


def test_nested_class_init_attributes_belong_to_the_nested_class() -> None:
    src = (
        "class Outer:\n"
        "    class Inner:\n"
        "        def __init__(self):\n"
        "            self.value = 1\n"
        "    def __init__(self):\n"
        "        self.inner = None\n"
    )
    names = [s.qualified_name for s in parse_source("m.py", src).walk()]
    assert names == [
        "Outer",
        "Outer.Inner",
        "Outer.Inner.__init__",
        "Outer.Inner.value",
        "Outer.__init__",
        "Outer.inner",
    ]


def test_render_lists_fields_before_methods() -> None:
    module = parse_source("client.py", INIT)
    doc = DocstringDocGenerator().generate(module)
    page = render_module(module, doc)
    order = [
        page.index("#### `Client.timeout`"),
        page.index("#### `Client.base_url`"),
        page.index("#### `Client.socket`"),
        page.index("#### `Client.__init__`"),
        page.index("#### `Client.get`"),
    ]
    assert order == sorted(order)
    assert "Root URL every request is relative to." in page
    assert "[`Client.base_url`]" not in page  # attributes stay out of the contents

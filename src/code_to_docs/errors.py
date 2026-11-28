"""Exception hierarchy. Every error raised on purpose by this package derives from
:class:`CodeToDocsError`, so the CLI can turn it into a clean message and exit code."""


class CodeToDocsError(Exception):
    """Base class for all expected failures."""


class ConfigError(CodeToDocsError):
    """Invalid or missing configuration (action inputs, env vars, CLI flags)."""


class ParseError(CodeToDocsError):
    """A source file could not be read or parsed."""


class DocGenerationError(CodeToDocsError):
    """The documentation model failed for one module. Other modules can continue."""


class FatalGenerationError(DocGenerationError):
    """The documentation model cannot work at all (bad credentials, no access).

    Raised instead of :class:`DocGenerationError` so the pipeline stops early rather
    than failing every remaining module the same way.
    """


class PublishError(CodeToDocsError):
    """Committing, pushing or opening the pull request failed."""

"""Django template engines for text that operators (not developers) write.

Templates edited at runtime (email templates, webhook messages) render against objects that carry
secrets, so they get a smaller language than Django's default. `restrict_engine` is the single
definition of what is removed; use it for any engine that renders operator-written templates.
"""

from collections.abc import Iterable
from typing import Final, override

from django.template import Context, Library, Node, Template
from django.template.base import FilterExpression, Parser, Token
from django.template.defaultfilters import join as django_join
from django.template.defaulttags import ForNode, do_for
from django.template.engine import Engine
from post_office.template.backends.post_office import PostOfficeTemplates

# `include` and `debug` read files and dump the whole context. The rest allocate or repeat output
# proportional to an argument the author controls (`lorem`, padding, `stringformat`, `wordwrap`),
# or double a value per use (`add`, `cycle`, `widthratio`, `filter`), or turn a literal into a
# sequence to loop over (`make_list`). `partialdef` / `partial` render a block again at every
# reference, so nested ones grow the output exponentially with no loop for `loop_cost_error` to count.
_DROPPED_TAGS = frozenset({"include", "debug", "lorem", "widthratio", "filter", "cycle", "partialdef", "partial"})
_DROPPED_FILTERS = frozenset({"ljust", "rjust", "center", "stringformat", "add", "make_list", "wordwrap"})

# Cost grows with the product of nested loop lengths, so source size does not bound it.
MAX_LOOP_DEPTH: Final[int] = 2


class TemplatePlaceholder(str):
    """The `-name-` text a preview prints for a variable it has no value for.

    The variable may really be a list, so a loop over it is not an error: it loops zero times.
    """


class _NonTextExpression(FilterExpression):
    """A `{% for %}` sequence that refuses to be a string.

    Iterating a string turns a short source into a long sequence (a literal, `{% with %}`, `default`,
    `firstof`...), and a string is never a meaningful email loop. The refusal is at render time so it
    covers every way of producing one.
    """

    @override
    def resolve(self, context: Context, ignore_failures: bool = False) -> object:
        value = super().resolve(context, ignore_failures)
        if isinstance(value, TemplatePlaceholder):
            return []
        if isinstance(value, str):
            raise ValueError("Templates cannot loop over text.")
        return value


# Registered under Django's own names and flags: they replace the builtin `for` and `join`.
_replacements = Library()


@_replacements.tag("for")
def _do_for_non_text(parser: Parser, token: Token) -> ForNode:
    node = do_for(parser, token)
    # Rebuilt from the source token: the node reads `sequence` only through `resolve`, and the
    # voter-variable check reads its filters, both of which the subclass keeps.
    node.sequence = _NonTextExpression(node.sequence.token, parser)
    return node


@_replacements.filter("join", is_safe=True, needs_autoescape=True)
def _join_non_text(value: object, arg: str, autoescape: bool = True) -> str:
    """`join` that leaves a string as it is instead of joining its characters, which multiplies its length.

    Not an error, unlike `for`: previews fill every printed variable with a placeholder string, and
    `{{ items|join:", " }}` must still render there.
    """
    if isinstance(value, str):
        return value
    return django_join(value, arg, autoescape)


def _without_dropped(library: Library) -> Library:
    # Copy: the builtin libraries are process-wide, and the admin templates still need them.
    restricted = Library()
    restricted.tags = {
        name: _replacements.tags.get(name, tag) for name, tag in library.tags.items() if name not in _DROPPED_TAGS
    }
    restricted.filters = {
        name: _replacements.filters.get(name, flt)
        for name, flt in library.filters.items()
        if name not in _DROPPED_FILTERS
    }
    return restricted


def restrict_engine(engine: Engine) -> Engine:
    """Drop the risky built-in tags and filters from `engine`.

    Callers also decide which libraries `{% load %}` may reach (the engine's `libraries` option,
    which holds only what they list) and which loaders `{% extends %}` may read from.
    """
    engine.template_builtins = [_without_dropped(library) for library in engine.template_builtins]
    return engine


def loop_cost_error(template: Template) -> str | None:
    """Why `template` could take unbounded time to render, or None.

    Loops nested deeper than `MAX_LOOP_DEPTH` make render time exponential in the source size.
    """

    def check(nodes: Iterable[Node], depth: int) -> str | None:
        for node in nodes:
            inner_depth = depth
            if isinstance(node, ForNode):
                inner_depth += 1
                if inner_depth > MAX_LOOP_DEPTH:
                    return f"Templates cannot nest loops more than {MAX_LOOP_DEPTH} deep."
            # Node.child_nodelists is Django's own list of a tag's nested node lists (get_nodes_by_type walks it too).
            for attribute in node.child_nodelists:
                if (error := check(getattr(node, attribute, None) or [], inner_depth)) is not None:
                    return error
        return None

    return check(template.nodelist, 0)


class RestrictedPostOfficeTemplates(PostOfficeTemplates):
    """post_office's engine (inline images) limited to the libraries listed in its OPTIONS."""

    @override
    def __init__(self, params: dict[str, object]) -> None:
        super().__init__(params)
        restrict_engine(self.engine)

    @override
    def get_templatetag_libraries(self, custom_libraries: dict[str, str]) -> dict[str, str]:
        # The parent starts from every installed app's libraries (cache, i18n, admin tags...).
        return dict(custom_libraries)

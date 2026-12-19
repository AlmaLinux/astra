"""Django template engines for text that operators (not developers) write.

Templates edited at runtime (email templates, webhook messages) render against objects that carry
secrets, so they get a smaller language than Django's default. `restrict_engine` is the single
definition of what is removed; use it for any engine that renders operator-written templates.
"""

from typing import override

from django.template import Library
from django.template.engine import Engine
from post_office.template.backends.post_office import PostOfficeTemplates

# `include` and `debug` read files and dump the whole context; `lorem` and the padding filters
# allocate output proportional to an argument the author controls.
_DROPPED_TAGS = frozenset({"include", "debug", "lorem"})
_DROPPED_FILTERS = frozenset({"ljust", "rjust", "center"})


def _without_dropped(library: Library) -> Library:
    # Copy: the builtin libraries are process-wide, and the admin templates still need them.
    restricted = Library()
    restricted.tags = {name: tag for name, tag in library.tags.items() if name not in _DROPPED_TAGS}
    restricted.filters = {name: flt for name, flt in library.filters.items() if name not in _DROPPED_FILTERS}
    return restricted


def restrict_engine(engine: Engine) -> Engine:
    """Drop the risky built-in tags and filters from `engine`.

    Callers also decide which libraries `{% load %}` may reach (the engine's `libraries` option,
    which holds only what they list) and which loaders `{% extends %}` may read from.
    """
    engine.template_builtins = [_without_dropped(library) for library in engine.template_builtins]
    return engine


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

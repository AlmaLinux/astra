from django.core.paginator import Page, Paginator


def paginate(items: object, page: str | None, per_page: int) -> tuple[Page, dict[str, object]]:
    """The requested page of ``items`` (a list or queryset) and its /api/v1/ pagination payload.

    The payload carries only the page position; the Vue pager (`shared/pagination.ts`)
    derives the page window and the "Showing X-Y of Z" range from it.
    """
    paginator = Paginator(items, per_page)
    page_obj = paginator.get_page(page)
    return page_obj, {
        "count": paginator.count,
        "page": page_obj.number,
        "num_pages": paginator.num_pages,
        "page_size": per_page,
    }

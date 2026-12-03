from django import template

register = template.Library()

WINDOW = 5


@register.simple_tag
def page_window(page):
    """Пять номеров вокруг текущей страницы, как окно в paralbook."""
    pages = page.paginator.num_pages
    current = page.number
    if pages <= WINDOW:
        return list(range(1, pages + 1))
    start = max(1, min(current - WINDOW // 2, pages - WINDOW + 1))
    return list(range(start, start + WINDOW))

import re

from django import template
from django.utils.html import escape, format_html, format_html_join

register = template.Library()
TOKEN = re.compile(
    r"\[([^\[\]\r\n]+)\]\((https://(?:[a-z0-9-]+\.)*dnd\.su(?:[/?#][^\s<>\"'()]*)?)\)"
    r"|\*\*([^*\r\n]+)\*\*",
    re.IGNORECASE,
)


def split_source(value):
    source = str(value or "")
    body, _, last_line = source.rstrip().rpartition("\n")
    match = TOKEN.fullmatch(last_line.strip())
    if match and match[1] == "Источник на dnd.su":
        return body.rstrip(), match[2]
    return source, None


@register.simple_tag
def item_title(name, description):
    _, url = split_source(description)
    if url:
        return format_html(
            '<a class="item-source-title" href="{}" target="_blank" rel="noopener noreferrer">{}</a>',
            url, name or "",
        )
    return escape(name or "")


@register.filter
def item_description(value):
    source, _ = split_source(value)
    parts = []
    previous = 0
    for match in TOKEN.finditer(source):
        parts.append(escape(source[previous:match.start()]))
        label, url, bold = match.groups()
        if url:
            parts.append(format_html(
                '<a href="{}" target="_blank" rel="noopener noreferrer">{}</a>', url, label,
            ))
        else:
            parts.append(format_html("<strong>{}</strong>", bold))
        previous = match.end()
    parts.append(escape(source[previous:]))
    return format_html_join("", "{}", ((part,) for part in parts))

import json
import re

from django import template
from django.utils.html import escape, format_html, format_html_join

register = template.Library()
TOKEN = re.compile(
    r"\[([^\[\]\r\n]+)\]\((https://(?:[a-z0-9-]+\.)*dnd\.su(?:[/?#][^\s<>\"'()]*)?)\)"
    r"|\*\*([^*\r\n]+)\*\*",
    re.IGNORECASE,
)
ACTION_TOKEN = re.compile(TOKEN.pattern + r"|\[\[([ВСМ])\]\]", TOKEN.flags)
SPELL_COMPONENTS = {
    "В": ("🗣️", "Вербальный компонент"),
    "С": ("✋", "Соматический компонент"),
    "М": ("💎", "Материальный компонент"),
}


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


def _render_description(value, token):
    source, _ = split_source(value)
    parts = []
    previous = 0
    for match in token.finditer(source):
        parts.append(escape(source[previous:match.start()]))
        label, url, bold = match.group(1, 2, 3)
        if url:
            parts.append(format_html(
                '<a href="{}" target="_blank" rel="noopener noreferrer">{}</a>', url, label,
            ))
        elif bold is not None:
            parts.append(format_html("<strong>{}</strong>", bold))
        else:
            symbol, component = SPELL_COMPONENTS[match[4].upper()]
            parts.append(format_html(
                '<span class="spell-component" role="img" aria-label="{}" title="{}">{}</span>',
                component, component, symbol,
            ))
        previous = match.end()
    parts.append(escape(source[previous:]))
    return format_html_join("", "{}", ((part,) for part in parts))


@register.filter
def item_description(value):
    return _render_description(value, TOKEN)


@register.filter
def action_description(value):
    return _render_description(value, ACTION_TOKEN)


@register.simple_tag
def spell_component_data():
    return json.dumps(SPELL_COMPONENTS, ensure_ascii=False)

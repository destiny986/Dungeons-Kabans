from django.template import Context, Template


def render(description):
    template = Template("{% load item_description %}{{ value|item_description|linebreaksbr }}")
    return template.render(Context({"value": description}))


def test_item_links_and_emphasis_in_multiline_description():
    actual = render(
        "**Применение**\nВариант [музыкального инструмента]"
        "(https://next.dnd.su/equipment/14380-musical-instrument)."
    )
    assert actual == (
        '<strong>Применение</strong><br>Вариант '
        '<a href="https://next.dnd.su/equipment/14380-musical-instrument" '
        'target="_blank" rel="noopener noreferrer">музыкального инструмента</a>.'
    )


def test_item_markup_escapes_text_and_ignores_unsupported_links():
    actual = render(
        '<img src=x> **<b>** [<i>](https://dnd.su/?a=1&b=2) '
        '[a](javascript:alert) [b](https://dnd.su.evil.example/)'
    )
    assert '&lt;img src=x&gt; <strong>&lt;b&gt;</strong>' in actual
    assert '?a=1&amp;b=2"' in actual
    assert '>&lt;i&gt;</a>' in actual
    assert '[a](javascript:alert) [b](https://dnd.su.evil.example/)' in actual


def test_standalone_source_is_used_as_item_title_link():
    url = "https://next.dnd.su/equipment/234-holy-water"
    description = f"Описание\r\n\r\n[Источник на dnd.su]({url})\r\n"
    assert render(description) == "Описание"
    template = Template("{% load item_description %}{% item_title name value %}")
    assert template.render(Context({"name": "Святая вода", "value": description})) == (
        f'<a class="item-source-title" href="{url}" target="_blank" '
        'rel="noopener noreferrer">Святая вода</a>'
    )
    assert template.render(Context({"name": "<b>", "value": description + "Другой текст"})) == "&lt;b&gt;"

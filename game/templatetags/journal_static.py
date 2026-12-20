from pathlib import Path

from django import template
from django.conf import settings
from django.contrib.staticfiles import finders
from django.templatetags.static import static

register = template.Library()


@register.simple_tag
def journal_static(path):
    url = static(path)
    if settings.IS_LOCAL and settings.DEBUG:
        source = finders.find(path)
        if source:
            info = Path(source).stat()
            return f'{url}?v={info.st_mtime_ns:x}-{info.st_size:x}'
    return url

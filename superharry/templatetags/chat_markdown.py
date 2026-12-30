from django import template
from django.utils.safestring import mark_safe

from superharry.markdown import render_assistant_markdown


register = template.Library()


@register.filter
def assistant_markdown(source):
    return mark_safe(render_assistant_markdown(source))

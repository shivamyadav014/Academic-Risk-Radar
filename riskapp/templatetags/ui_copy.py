from django import template

from riskapp.ui_copy import ui_copy

register = template.Library()


@register.simple_tag
def ui_copy_as():
    return ui_copy()

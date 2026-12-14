from django import template

from riskapp.ui_copy import ui_copy

register = template.Library()


@register.filter
def risk_factor_label(value):
    normalized = str(value).strip().lower()
    if normalized == 'lms_activity':
        return 'LMS activity'
    return normalized.replace('_', ' ').title()


@register.simple_tag
def ui_copy_as():
    return ui_copy()

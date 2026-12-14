from datetime import date

from django import template

from interventions.models import Intervention
from interventions.session_dates import intervention_session_date as get_intervention_session_date

register = template.Library()


@register.filter
def intervention_session_date(intervention: Intervention) -> date:
    return get_intervention_session_date(intervention)

from datetime import date

from .models import Intervention


def intervention_session_date(intervention: Intervention) -> date:
    return intervention.intervention_date

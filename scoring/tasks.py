from __future__ import annotations

from celery import shared_task
from django.utils import timezone

from profiles.services import institution_ids_with_students

from .services import run_scoring_cohort


@shared_task(bind=True)
def score_cohort(
    self,
    institution_id: int | None = None,
    department: str | None = None,
    run_key: str | None = None,
) -> dict:
    """Score one tenant or every tenant using restart-safe daily run keys."""
    institution_ids = (
        [institution_id]
        if institution_id is not None
        else institution_ids_with_students()
    )
    base_key = run_key or f'nightly:{timezone.localdate().isoformat()}'
    totals = {'scored': 0, 'insufficient': 0, 'skipped': 0, 'alerts': 0}
    run_ids = []
    for tenant_id in institution_ids:
        tenant_key = tenant_id if tenant_id is not None else 'unassigned'
        result = run_scoring_cohort(
            tenant_id,
            department=department,
            run_key=f'{base_key}:{tenant_key}:{department or "all"}',
        )
        run_ids.append(result['run_id'])
        for key in totals:
            totals[key] += result[key]
    return {
        **totals,
        'status': 'completed',
        'run_ids': run_ids,
    }

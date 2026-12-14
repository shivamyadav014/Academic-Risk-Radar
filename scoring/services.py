"""Service-level wrappers and cohort orchestration for scoring."""

from __future__ import annotations

from uuid import uuid4

from django.utils import timezone

from profiles.services import count_institution_students, student_id_batches

from .engine import Factor, band_for_score, compute_risk_score
from .models import RiskSnapshot, ScoringRun


def evaluate_snapshot(factors: list[dict]) -> dict:
    """Convert factor dictionaries into a banded snapshot payload."""
    engine_factors = [
        Factor(
            name=item.get('name', 'unknown'),
            weight=float(item.get('weight', 0.0)),
            contribution=float(item.get('contribution', 0.0)),
            source_refs=item.get('source_refs', []),
        )
        for item in factors
    ]
    score, ranked = compute_risk_score(engine_factors)
    return {
        'score': score,
        'band': band_for_score(score),
        'ranked_factors': ranked,
    }


def run_scoring_cohort(
    institution_id: int | None,
    *,
    department: str | None = None,
    run_key: str | None = None,
    batch_size: int = 500,
) -> dict[str, int | str]:
    """Score one tenant in bounded batches and persist run progress."""
    from riskapp.services import active_risk_model, score_students

    run_key = run_key or f'scoring:{uuid4()}'
    model = active_risk_model(institution_id)
    run, _ = ScoringRun.objects.get_or_create(
        run_key=run_key,
        defaults={
            'model_version': model,
            'institution_id': institution_id,
            'status': ScoringRun.STATUS_QUEUED,
        },
    )
    if run.institution_id != institution_id:
        raise ValueError('A scoring run key cannot be reused across institutions.')
    model = run.model_version
    if run.status == ScoringRun.STATUS_COMPLETED:
        return {
            'run_id': run.pk,
            'status': run.status,
            'scored': run.scored_students,
            'insufficient': run.insufficient_data_students,
            'skipped': max(
                run.total_students - run.scored_students - run.insufficient_data_students,
                0,
            ),
            'alerts': 0,
        }

    total = count_institution_students(institution_id, department)
    run.status = ScoringRun.STATUS_RUNNING
    run.total_students = total
    run.processed_students = 0
    run.scored_students = RiskSnapshot.objects.filter(
        run_key=run_key,
        status=RiskSnapshot.STATUS_SCORED,
    ).count()
    run.insufficient_data_students = RiskSnapshot.objects.filter(
        run_key=run_key,
        status=RiskSnapshot.STATUS_INSUFFICIENT_DATA,
    ).count()
    run.started_at = timezone.now()
    run.finished_at = None
    run.error_message = ''
    run.save(update_fields=[
        'status', 'total_students',
        'processed_students', 'scored_students', 'insufficient_data_students',
        'started_at', 'finished_at', 'error_message',
    ])

    scored = run.scored_students
    insufficient = run.insufficient_data_students
    alerts = 0
    processed = 0
    try:
        for student_ids in student_id_batches(institution_id, department, batch_size):
            result = score_students(
                students=student_ids,
                model=model,
                run_key=run_key,
            )
            scored += result['scored']
            insufficient += result['insufficient']
            alerts += result['alerts']
            processed += len(student_ids)
            ScoringRun.objects.filter(pk=run.pk).update(
                processed_students=processed,
                scored_students=scored,
                insufficient_data_students=insufficient,
            )
        run.status = ScoringRun.STATUS_COMPLETED
        run.processed_students = processed
        run.scored_students = scored
        run.insufficient_data_students = insufficient
        run.finished_at = timezone.now()
        run.save(update_fields=[
            'status', 'processed_students', 'scored_students',
            'insufficient_data_students', 'finished_at',
        ])
    except Exception as exc:
        run.status = ScoringRun.STATUS_FAILED
        run.processed_students = processed
        run.scored_students = scored
        run.insufficient_data_students = insufficient
        run.error_message = str(exc)[:4000]
        run.finished_at = timezone.now()
        run.save(update_fields=[
            'status', 'processed_students', 'scored_students', 'insufficient_data_students',
            'error_message', 'finished_at',
        ])
        raise

    return {
        'run_id': run.pk,
        'status': run.status,
        'scored': scored,
        'insufficient': insufficient,
        'skipped': max(total - scored - insufficient, 0),
        'alerts': alerts,
    }

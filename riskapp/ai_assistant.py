"""Privacy-conscious AI support guidance for existing risk snapshots.

The risk score remains entirely rules-based.  This module can use an optional
external LLM to phrase the existing evidence in plain language, but it never
sends student names, identifiers, email addresses, courses, source rows, or
free-text intervention notes to that provider.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Any

import requests
from django.conf import settings

from .risk_engine import recommended_actions

logger = logging.getLogger(__name__)

_EMAIL_PATTERN = re.compile(r"\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b")
_PHONE_PATTERN = re.compile(r"\b(?:\+?\d[\d\s().-]{7,}\d)\b")
_STUDENT_REFERENCE_PATTERN = re.compile(r"\b[A-Za-z]{1,6}[-_ ]?\d{3,}\b")


@dataclass(frozen=True)
class SupportGuidance:
    """A response that can be rendered without retaining a chat transcript."""

    answer: str
    provider: str
    used_external_provider: bool
    notice: str = ''
    priority_label: str = ''
    priority_detail: str = ''
    focus_cards: tuple[dict[str, str], ...] = ()
    check_in_question: str = ''
    plan_steps: tuple[str, ...] = ()
    follow_up: str = ''


_SIGNAL_LABELS = {
    'attendance': 'Attendance',
    'assessment': 'Assessment',
    'assignment': 'Assignment',
    'lms_activity': 'LMS engagement',
}

_EVIDENCE_LABELS = {
    'attendance': 'Recorded attendance',
    'assessment': 'Recorded assessment',
    'assignment': 'Recorded assignment completion',
    'lms_activity': 'Recorded LMS activity',
}

_CHECK_IN_QUESTIONS = {
    'attendance': (
        'What is making it harder to attend scheduled sessions, and what would make '
        'next week’s attendance more manageable?'
    ),
    'assessment': (
        'Which topic or assessment step feels least clear right now, and what support '
        'would help you begin?'
    ),
    'assignment': (
        'Which upcoming task feels hardest to start, and what is one small first step '
        'we can agree today?'
    ),
    'lms_activity': (
        'Is anything making it difficult to access or use the course materials, and '
        'what would help this week?'
    ),
    'general': 'What would make the next week of study feel more manageable for you?',
}

_FOCUS_STARTERS = {
    'attendance': 'Review the timetable and agree a realistic attendance goal for the next week.',
    'assessment': 'Identify one topic to review and agree a short, scheduled study block.',
    'assignment': 'Break the next task into a first small step and agree when it will be started.',
    'lms_activity': 'Check access to the course site and agree one material to review before the next check-in.',
    'general': 'Ask which part of the current study workload would benefit most from support.',
}


def _as_number(value: Any) -> float | None:
    try:
        return round(float(value), 1)
    except (TypeError, ValueError):
        return None


def _ranked_factors(snapshot) -> list[dict[str, Any]]:
    factors = snapshot.contributing_factors or {}
    ranked = factors.get('ranked')
    if isinstance(ranked, list):
        return [factor for factor in ranked if isinstance(factor, dict)]

    # Older snapshots stored a simple factor-to-value map.  Keep them useful
    # without asking an AI provider to infer details that were never recorded.
    return [
        {'name': name, 'observed_value': value, 'weighted_contribution': value}
        for name, value in factors.items()
        if name in {'attendance', 'assessment', 'assignment', 'lms_activity'}
        and _as_number(value) is not None
    ]


def deidentified_snapshot_summary(snapshot) -> dict[str, Any]:
    """Return the minimal, identifier-free evidence allowed outside the app."""
    source = snapshot.contributing_factors or {}
    indicators = []
    for factor in _ranked_factors(snapshot)[:4]:
        name = str(factor.get('name', '')).strip()
        if name not in {'attendance', 'assessment', 'assignment', 'lms_activity'}:
            continue
        indicator = {'signal': name}
        for source_key, target_key in (
            ('observed_value', 'observed_percent'),
            ('weighted_contribution', 'risk_points'),
            ('source_record_count', 'source_record_count'),
        ):
            value = _as_number(factor.get(source_key))
            if value is not None:
                indicator[target_key] = value
        indicators.append(indicator)

    trends: list[dict[str, Any]] = []
    raw_trends = source.get('trends', {})
    if isinstance(raw_trends, dict):
        for name, trend in raw_trends.items():
            if name not in {'attendance', 'assessment', 'assignment', 'lms_activity'}:
                continue
            if not isinstance(trend, dict):
                continue
            drop = _as_number(trend.get('drop_percentage'))
            if drop is not None:
                trends.append({'signal': name, 'drop_percentage': drop})

    return {
        'support_band': snapshot.band,
        'indicator_score': _as_number(snapshot.score),
        'model_version': str(snapshot.model_version.version_name),
        'indicators': indicators,
        'deterioration_signals': trends,
    }


def _redact_question(question: str) -> str:
    """Remove common identifiers before an optional external request."""
    redacted = _EMAIL_PATTERN.sub('[redacted email]', question)
    redacted = _PHONE_PATTERN.sub('[redacted phone]', redacted)
    return _STUDENT_REFERENCE_PATTERN.sub('[redacted reference]', redacted)


def _local_guidance(summary: dict[str, Any], question: str) -> str:
    factors = summary['indicators']
    factor_names = [str(factor['signal']).replace('_', ' ') for factor in factors[:3]]
    focus = ', '.join(factor_names) if factor_names else 'the available academic indicators'
    score = summary.get('indicator_score')
    band = str(summary.get('support_band', 'unknown')).title()
    first_line = f'The current support signal is {band}'
    if score is not None:
        first_line += f' (indicator score {score:.1f}/100)'
    first_line += f'. Start the conversation with {focus}.'

    actions = recommended_actions([
        {'name': factor['signal']} for factor in factors
    ])
    next_steps = [f"• {item['action']}" for item in actions[:3]]
    if not next_steps:
        next_steps.append('• Ask what is making coursework harder right now and agree one practical next step.')
    trend_names = [trend['signal'].replace('_', ' ') for trend in summary['deterioration_signals']]
    trend_line = (
        f'Also explore the recent change in {", ".join(trend_names)}.'
        if trend_names else
        'There is no recorded material deterioration signal in the available snapshot.'
    )
    question_line = (
        'Use the selected question as a conversation prompt, while avoiding sensitive personal details.'
        if question else
        'Keep the check-in collaborative: ask what support would be useful before suggesting actions.'
    )
    return '\n\n'.join([first_line, trend_line, question_line, 'Suggested next steps:\n' + '\n'.join(next_steps)])


def _normalise_focus_area(focus_area: str, summary: dict[str, Any]) -> str:
    """Use a requested signal when available, otherwise use strongest evidence."""
    available = [str(factor.get('signal')) for factor in summary['indicators']]
    if focus_area in _SIGNAL_LABELS and focus_area in available:
        return focus_area
    return available[0] if available else 'general'


def _priority_for_band(band: str) -> tuple[str, str, str]:
    priorities = {
        'high': (
            'High priority',
            'Arrange a supportive check-in within 2 school days.',
            'Agree a follow-up in 2–3 school days.',
        ),
        'elevated': (
            'Prompt check-in',
            'Arrange a supportive check-in within 5 school days.',
            'Agree a follow-up within 1 school week.',
        ),
        'watch': (
            'Routine check-in',
            'Discuss this support plan within the next 1–2 weeks.',
            'Review the agreed step at the next check-in.',
        ),
        'low': (
            'Maintain support',
            'Use this in the next normal academic check-in.',
            'Review progress in the next normal check-in.',
        ),
    }
    return priorities.get(band.casefold(), priorities['watch'])


def _structured_plan(summary: dict[str, Any], question: str, focus_area: str) -> dict[str, Any]:
    """Build explainable, signal-specific support-plan fields for the UI."""
    selected = _normalise_focus_area(focus_area, summary)
    priority_label, priority_detail, follow_up = _priority_for_band(str(summary.get('support_band', 'watch')))
    cards = []
    for factor in summary['indicators'][:3]:
        signal = str(factor.get('signal', ''))
        if signal not in _SIGNAL_LABELS:
            continue
        observed = factor.get('observed_percent')
        evidence = _EVIDENCE_LABELS[signal]
        if observed is not None:
            evidence += f': {float(observed):.1f}%'
        else:
            evidence += ' is included in the latest snapshot.'
        if signal == selected:
            evidence += ' This is the selected focus.'
        cards.append({'label': _SIGNAL_LABELS[signal], 'evidence': evidence})

    actions = recommended_actions([{'name': selected}])
    recommended_step = actions[0]['action'] if actions else _FOCUS_STARTERS[selected]
    first_step = _FOCUS_STARTERS[selected]
    plan_steps = (
        f'Start the check-in with: {_CHECK_IN_QUESTIONS[selected]}',
        first_step,
        recommended_step,
        'Agree one practical next step with the student and record a follow-up date.',
    )
    return {
        'priority_label': priority_label,
        'priority_detail': priority_detail,
        'focus_cards': tuple(cards),
        'check_in_question': question.strip() or _CHECK_IN_QUESTIONS[selected],
        'plan_steps': plan_steps,
        'follow_up': follow_up,
    }


def _request_openai_guidance(summary: dict[str, Any], question: str, focus_area: str) -> str:
    """Call the Responses API only with a de-identified summary."""
    response = requests.post(
        'https://api.openai.com/v1/responses',
        headers={
            'Authorization': f'Bearer {settings.OPENAI_API_KEY}',
            'Content-Type': 'application/json',
        },
        json={
            'model': settings.OPENAI_MODEL,
            'instructions': (
            'You are an academic support assistant. Use only the supplied, de-identified '
            'rules-based risk summary. Do not infer facts that are not present. Do not make '
            'disciplinary, admissions, grading, eligibility, mental-health, or medical decisions. '
            'Offer 3 short, practical, student-centred support steps and one respectful check-in '
            'question. State that a mentor or instructor makes the final support decision. '
            'Never request, repeat, or invent personal identifiers.'
            ),
            'input': json.dumps({
                'academic_signal_summary': summary,
                'support_team_question': _redact_question(question),
                'selected_support_focus': focus_area,
            }),
        },
        timeout=settings.AI_ASSISTANT_TIMEOUT_SECONDS,
    )
    response.raise_for_status()
    payload = response.json()
    answer = str(payload.get('output_text') or '').strip()
    if not answer:
        answer = '\n'.join(
            str(content.get('text', '')).strip()
            for output in payload.get('output', [])
            if output.get('type') == 'message'
            for content in output.get('content', [])
            if content.get('type') == 'output_text'
        ).strip()
    if not answer:
        raise ValueError('The AI provider returned an empty response.')
    return answer


def generate_support_guidance(
    snapshot,
    *,
    question: str = '',
    focus_area: str = 'general',
    use_external_ai: bool = False,
) -> SupportGuidance:
    """Generate advisory text; errors always fall back to local transparent guidance."""
    summary = deidentified_snapshot_summary(snapshot)
    plan = _structured_plan(summary, question, focus_area)
    if use_external_ai and settings.AI_OPENAI_ENABLED:
        try:
            return SupportGuidance(
                answer=_request_openai_guidance(summary, question, focus_area),
                provider='OpenAI',
                used_external_provider=True,
                notice='Only a de-identified indicator summary was sent to the configured AI provider.',
                **plan,
            )
        except Exception:  # A support view must remain available if the provider is down.
            logger.warning('AI support provider unavailable; using local guidance.', exc_info=True)
            return SupportGuidance(
                answer=_local_guidance(summary, question),
                provider='Local evidence summary',
                used_external_provider=False,
                notice='The external AI service was unavailable, so a local evidence-based summary is shown.',
                **plan,
            )

    notice = 'This is a local explanation of the existing transparent risk model.'
    if use_external_ai:
        notice = 'OpenAI is not configured for this environment, so a local evidence-based summary is shown.'
    return SupportGuidance(
        answer=_local_guidance(summary, question),
        provider='Local evidence summary',
        used_external_provider=False,
        notice=notice,
        **plan,
    )

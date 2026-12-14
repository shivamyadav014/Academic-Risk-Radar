from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import requests
from django.conf import settings

logger = logging.getLogger(__name__)


class AIProviderError(Exception):
    status_code = 503


class AIProviderNotConfigured(AIProviderError):
    pass


class AIProviderAuthenticationError(AIProviderError):
    pass


class AIProviderRateLimitError(AIProviderError):
    status_code = 429


@dataclass(frozen=True)
class ProviderResponse:
    text: str
    model: str
    input_tokens: int | None = None
    output_tokens: int | None = None


def estimated_cost_usd(input_tokens: int | None, output_tokens: int | None) -> Decimal | None:
    input_rate = settings.OPENAI_INPUT_COST_PER_MILLION
    output_rate = settings.OPENAI_OUTPUT_COST_PER_MILLION
    if input_tokens is None or output_tokens is None or input_rate is None or output_rate is None:
        return None
    return (
        Decimal(input_tokens) * input_rate + Decimal(output_tokens) * output_rate
    ) / Decimal(1_000_000)


def _output_text(payload: dict[str, Any]) -> str:
    direct_text = payload.get('output_text')
    if isinstance(direct_text, str) and direct_text.strip():
        return direct_text.strip()
    outputs = payload.get('output')
    if not isinstance(outputs, list):
        return ''
    return '\n'.join(
        str(content.get('text', '')).strip()
        for output in outputs
        if isinstance(output, dict) and output.get('type') == 'message'
        for content in output.get('content', [])
        if isinstance(content, dict) and content.get('type') == 'output_text'
    ).strip()


def _token_count(usage: dict[str, Any], key: str) -> int | None:
    value = usage.get(key)
    return value if isinstance(value, int) and value >= 0 else None


class OpenAIResponsesProvider:
    def generate(self, *, instructions: str, input_payload: dict[str, Any]) -> ProviderResponse:
        if not settings.AI_OPENAI_ENABLED:
            raise AIProviderNotConfigured

        try:
            response = requests.post(
                'https://api.openai.com/v1/responses',
                headers={
                    'Authorization': f'Bearer {settings.OPENAI_API_KEY}',
                    'Content-Type': 'application/json',
                },
                json={
                    'model': settings.OPENAI_MODEL,
                    'instructions': instructions,
                    'input': json.dumps(input_payload, ensure_ascii=False),
                    'max_output_tokens': settings.OPENAI_MAX_OUTPUT_TOKENS,
                    'store': False,
                },
                timeout=settings.AI_ASSISTANT_TIMEOUT_SECONDS,
            )
        except requests.Timeout as exc:
            logger.warning('Chatbot provider timed out.')
            raise AIProviderError from exc
        except requests.RequestException as exc:
            logger.warning('Chatbot provider request failed.')
            raise AIProviderError from exc

        if response.status_code in {401, 403}:
            logger.warning('Chatbot provider rejected server credentials.')
            raise AIProviderAuthenticationError
        if response.status_code == 429:
            logger.warning('Chatbot provider rate limit reached.')
            raise AIProviderRateLimitError
        if response.status_code >= 400:
            logger.warning(
                'Chatbot provider returned an error.',
                extra={'provider_status_code': response.status_code},
            )
            raise AIProviderError

        try:
            payload = response.json()
        except ValueError as exc:
            logger.warning('Chatbot provider returned invalid JSON.')
            raise AIProviderError from exc

        if not isinstance(payload, dict):
            raise AIProviderError
        answer = _output_text(payload)
        if not answer or len(answer) > 8000:
            logger.warning('Chatbot provider returned an invalid answer.')
            raise AIProviderError
        usage = payload.get('usage')
        usage = usage if isinstance(usage, dict) else {}
        return ProviderResponse(
            text=answer,
            model=settings.OPENAI_MODEL,
            input_tokens=_token_count(usage, 'input_tokens'),
            output_tokens=_token_count(usage, 'output_tokens'),
        )

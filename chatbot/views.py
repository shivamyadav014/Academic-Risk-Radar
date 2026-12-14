from __future__ import annotations

import json
import logging
import uuid

from django.conf import settings
from django.core.cache import cache
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST

from governance.permissions import role_required
from profiles.models import UserProfile

from .models import ChatMessage, Conversation
from .services.ai_provider import (
    AIProviderAuthenticationError,
    AIProviderError,
    AIProviderRateLimitError,
    estimated_cost_usd,
)
from .services.context import build_academic_context
from .services.response import generate_chat_reply, local_grounded_reply, validate_chat_reply

logger = logging.getLogger(__name__)

CHATBOT_ROLES = ('student', 'mentor', 'instructor', 'hod', 'dean', 'admin')
MAX_MESSAGE_LENGTH = 2000
MAX_REQUEST_BYTES = 16_384
MAX_HISTORY_MESSAGES = 12


def _rate_limited(user_id: int) -> bool:
    key = f'chatbot:rate:{user_id}'
    if cache.add(key, 1, timeout=settings.CHATBOT_RATE_WINDOW_SECONDS):
        return False
    try:
        count = cache.incr(key)
    except ValueError:
        cache.set(key, 1, timeout=settings.CHATBOT_RATE_WINDOW_SECONDS)
        count = 1
    return count > settings.CHATBOT_RATE_LIMIT


def _json_payload(request):
    content_length = request.META.get('CONTENT_LENGTH')
    if content_length:
        try:
            if int(content_length) > MAX_REQUEST_BYTES:
                return None, JsonResponse({'error': 'Request is too large.'}, status=413)
        except ValueError:
            return None, JsonResponse({'error': 'Invalid request size.'}, status=400)
    if request.content_type != 'application/json':
        return None, JsonResponse({'error': 'Send a JSON request.'}, status=415)
    if len(request.body) > MAX_REQUEST_BYTES:
        return None, JsonResponse({'error': 'Request is too large.'}, status=413)
    try:
        payload = json.loads(request.body)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None, JsonResponse({'error': 'Invalid JSON request.'}, status=400)
    if not isinstance(payload, dict):
        return None, JsonResponse({'error': 'Invalid request body.'}, status=400)
    return payload, None


def _serialize_conversation(conversation: Conversation) -> dict[str, str]:
    return {
        'id': str(conversation.pk),
        'title': conversation.title or 'New conversation',
        'created_at': conversation.created_at.isoformat(),
        'updated_at': conversation.updated_at.isoformat(),
    }


def _serialize_message(message: ChatMessage) -> dict[str, str]:
    return {
        'id': str(message.pk),
        'role': message.role,
        'content': message.content,
        'created_at': message.created_at.isoformat(),
    }


@role_required(*CHATBOT_ROLES)
@require_http_methods(['GET', 'POST'])
def conversations(request):
    if request.method == 'GET':
        items = Conversation.objects.filter(user=request.user).order_by('-updated_at')[:50]
        return JsonResponse({'conversations': [_serialize_conversation(item) for item in items]})

    profile = UserProfile.objects.filter(user_id=request.user.pk).only('institution_id').first()
    conversation = Conversation.objects.create(
        user=request.user,
        institution_id=profile.institution_id if profile else None,
    )
    return JsonResponse({'conversation': _serialize_conversation(conversation)}, status=201)


@role_required(*CHATBOT_ROLES)
@require_http_methods(['GET', 'DELETE'])
def conversation_detail(request, conversation_id):
    conversation = get_object_or_404(Conversation, pk=conversation_id, user=request.user)
    if request.method == 'DELETE':
        conversation.delete()
        return HttpResponse(status=204)

    messages = list(
        conversation.messages.order_by('-created_at', '-pk')[:100]
    )
    messages.reverse()
    return JsonResponse({
        'conversation': _serialize_conversation(conversation),
        'messages': [_serialize_message(message) for message in messages],
    })


@role_required(*CHATBOT_ROLES)
@require_POST
def send_message(request, conversation_id):
    conversation = get_object_or_404(Conversation, pk=conversation_id, user=request.user)
    payload, error = _json_payload(request)
    if error is not None:
        return error

    content = payload.get('message')
    if not isinstance(content, str) or not content.strip():
        return JsonResponse({'error': 'Enter a message before sending.'}, status=400)
    content = content.strip()
    if len(content) > MAX_MESSAGE_LENGTH:
        return JsonResponse(
            {'error': f'Messages must be {MAX_MESSAGE_LENGTH} characters or fewer.'},
            status=413,
        )
    if not settings.AI_ASSISTANT_ENABLED:
        return JsonResponse({'error': 'The academic assistant is disabled for this environment.'}, status=503)
    if _rate_limited(request.user.pk):
        return JsonResponse(
            {'error': 'You are sending messages too quickly. Please wait and try again.'},
            status=429,
            headers={'Retry-After': str(settings.CHATBOT_RATE_WINDOW_SECONDS)},
        )

    client_message_id = payload.get('client_message_id')
    if client_message_id:
        try:
            client_message_id = uuid.UUID(str(client_message_id))
        except (ValueError, TypeError, AttributeError):
            return JsonResponse({'error': 'Invalid message identifier.'}, status=400)
    else:
        client_message_id = uuid.uuid4()

    user_message, created = ChatMessage.objects.get_or_create(
        conversation=conversation,
        client_message_id=client_message_id,
        role=ChatMessage.ROLE_USER,
        defaults={'content': content},
    )
    if not created and user_message.content != content:
        return JsonResponse({'error': 'This message identifier was already used.'}, status=409)

    existing_reply = ChatMessage.objects.filter(reply_to=user_message).first()
    if existing_reply is not None:
        return JsonResponse({
            'user_message': _serialize_message(user_message),
            'assistant_message': _serialize_message(existing_reply),
            'provider': existing_reply.provider,
        })

    if created:
        if not conversation.title:
            conversation.title = ' '.join(content.split())[:100]
        conversation.updated_at = timezone.now()
        conversation.save(update_fields=['title', 'updated_at'])

    context = build_academic_context(request.user, content)
    if context.refusal or not settings.AI_OPENAI_ENABLED:
        answer = local_grounded_reply(context)
        provider_name = 'policy' if context.refusal else 'local'
        model_name = ''
        input_tokens = output_tokens = None
        cost = None
    else:
        prior_messages = list(
            conversation.messages.exclude(pk=user_message.pk).order_by('-created_at', '-pk')[
                :MAX_HISTORY_MESSAGES
            ]
        )
        prior_messages.reverse()
        history = [
            {'role': message.role, 'content': message.content}
            for message in prior_messages
        ]
        try:
            provider_response = generate_chat_reply(content, context, history)
            answer = validate_chat_reply(provider_response.text, context)
        except AIProviderRateLimitError:
            logger.info('Chatbot provider rate limit reached for an authenticated request.')
            return JsonResponse(
                {'error': 'The assistant is busy. Please wait briefly and retry.'},
                status=429,
                headers={'Retry-After': '30'},
            )
        except (AIProviderAuthenticationError, AIProviderError):
            logger.warning(
                'Chatbot provider unavailable.',
                extra={'user_id': request.user.pk, 'conversation_id': str(conversation.pk)},
            )
            return JsonResponse(
                {'error': 'The assistant could not respond right now. Please retry shortly.'},
                status=503,
            )
        provider_name = 'openai'
        model_name = provider_response.model
        input_tokens = provider_response.input_tokens
        output_tokens = provider_response.output_tokens
        cost = estimated_cost_usd(input_tokens, output_tokens)

    assistant_message = ChatMessage.objects.create(
        conversation=conversation,
        role=ChatMessage.ROLE_ASSISTANT,
        content=answer,
        reply_to=user_message,
        provider=provider_name,
        model=model_name,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        estimated_cost_usd=cost,
    )
    conversation.updated_at = timezone.now()
    conversation.save(update_fields=['updated_at'])
    return JsonResponse({
        'user_message': _serialize_message(user_message),
        'assistant_message': _serialize_message(assistant_message),
        'provider': provider_name,
    }, status=201 if created else 200)

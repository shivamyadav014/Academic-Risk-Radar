from __future__ import annotations

import base64

from celery import shared_task
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile

from .services import import_source_file


@shared_task
def process_import_file(
    encoded_content: str,
    filename: str,
    content_type: str,
    source_type: str,
    user_id: int,
) -> dict[str, int | str]:
    content = base64.b64decode(encoded_content, validate=True)
    user = get_user_model().objects.get(pk=user_id, is_active=True)
    uploaded_file = SimpleUploadedFile(filename, content, content_type=content_type)
    log = import_source_file(uploaded_file, source_type, user.username, user)
    return {
        'import_id': log.pk,
        'status': log.status,
        'processed_records': log.processed_records,
        'quarantined_records': log.quarantined_records,
    }

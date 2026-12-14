from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from interventions.models import Intervention, MentorChatRequest
from profiles.models import FacultyMentor
from riskapp.models import ActionNote, DataReviewRequest, Message, StudentAssignmentNote

DEMO_TEXTS = ("nj", "hi", "gfgrsf", "fvdf", "b b")
TEXT_REPLACEMENT = "Support check-in"
DEMO_EMAIL = "mentor.demo@example.com"
EMAIL_REPLACEMENT = "mentor@example.invalid"
TEXT_FIELDS = (
    (Intervention, ("summary", "identified_issue", "action_agreed", "outcome")),
    (MentorChatRequest, ("message",)),
    (Message, ("subject", "body")),
    (ActionNote, ("text",)),
    (StudentAssignmentNote, ("text",)),
    (DataReviewRequest, ("message",)),
)


class Command(BaseCommand):
    help = "Preview or replace known demo-only text and email values."

    def add_arguments(self, parser):
        mode = parser.add_mutually_exclusive_group(required=True)
        mode.add_argument("--dry-run", action="store_true", help="Show matching rows without changing data.")
        mode.add_argument("--apply", action="store_true", help="Replace matching demo values.")
        parser.add_argument(
            "--include-emails",
            action="store_true",
            help="Include matching email fields in the preview or replacement.",
        )
        parser.add_argument(
            "--i-have-a-backup",
            action="store_true",
            help="Acknowledge that a database backup exists before applying changes.",
        )

    def handle(self, *args, **options):
        apply_changes = options["apply"]
        if apply_changes and not options["i_have_a_backup"]:
            raise CommandError("--apply requires --i-have-a-backup.")
        replacements = 0

        with transaction.atomic():
            for model, fields in TEXT_FIELDS:
                for field in fields:
                    for value in DEMO_TEXTS:
                        matches = model.objects.filter(**{f"{field}__iexact": value})
                        rows = list(matches.values_list("pk", field))
                        for row_id, stored_value in rows:
                            action = "Replace" if apply_changes else "Would replace"
                            self.stdout.write(
                                f"{action} {model._meta.label}.{field} "
                                f"id={row_id}: {stored_value!r} -> {TEXT_REPLACEMENT!r}"
                            )
                        if apply_changes and rows:
                            replacements += matches.update(**{field: TEXT_REPLACEMENT})

            if options["include_emails"]:
                email_targets = (
                    (get_user_model(), "email"),
                    (FacultyMentor, "email"),
                )
                for model, field in email_targets:
                    matches = model.objects.filter(**{f"{field}__iexact": DEMO_EMAIL})
                    rows = list(matches.values_list("pk", field))
                    for row_id, stored_value in rows:
                        action = "Replace" if apply_changes else "Would replace"
                        self.stdout.write(
                            f"{action} {model._meta.label}.{field} "
                            f"id={row_id}: {stored_value!r} -> {EMAIL_REPLACEMENT!r}"
                        )
                    if apply_changes and rows:
                        replacements += matches.update(**{field: EMAIL_REPLACEMENT})

        if apply_changes:
            self.stdout.write(self.style.SUCCESS(f"Replaced {replacements} field values."))
        else:
            self.stdout.write(self.style.WARNING("Dry run only; no data was changed."))

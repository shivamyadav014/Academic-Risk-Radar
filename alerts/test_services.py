from datetime import datetime, timedelta, timezone

from django.test import SimpleTestCase

from .services import alert_sla_due_seconds


class AlertServiceTests(SimpleTestCase):
    def test_sla_seconds_are_bounded_at_zero(self):
        created_at = datetime(2026, 1, 1, tzinfo=timezone.utc)

        self.assertEqual(alert_sla_due_seconds(created_at, None), 0.0)
        self.assertEqual(
            alert_sla_due_seconds(created_at, created_at + timedelta(seconds=90)),
            90.0,
        )
        self.assertEqual(
            alert_sla_due_seconds(created_at, created_at - timedelta(seconds=1)),
            0.0,
        )

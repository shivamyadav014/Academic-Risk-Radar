from django.test import SimpleTestCase

from .services import dashboard_overview


class DashboardServiceTests(SimpleTestCase):
    def test_dashboard_overview_preserves_zero_counts(self):
        self.assertEqual(
            dashboard_overview(total_students=0, at_risk=0),
            {'total_students': 0, 'at_risk': 0},
        )

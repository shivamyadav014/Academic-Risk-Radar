import re
import unicodedata
from pathlib import Path

from django.template import TemplateDoesNotExist, engines
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from .views import _pdf_download


class ComponentPartialTests(SimpleTestCase):
    def render_partial(self, name, **values):
        template = engines['django'].get_template(f'riskapp/partials/{name}.html')
        return template.render(values)

    def test_band_badge_has_text_and_icon(self):
        html = self.render_partial('band_badge', band_class='watch', band_label='Watch')
        self.assertIn('band-badge--watch', html)
        self.assertIn('aria-hidden="true"', html)
        self.assertIn('stroke-width="1.75"', html)
        self.assertIn('Watch', html)

    def test_icon_partial_renders_named_svg_icons(self):
        for icon_name in ('home', 'users', 'chart', 'bell', 'search', 'help', 'moon', 'close'):
            with self.subTest(icon=icon_name):
                html = self.render_partial('icon', icon_name=icon_name)
                self.assertIn('<svg', html)
                self.assertIn('stroke-width="1.75"', html)
                self.assertIn('aria-hidden="true"', html)

    def test_templates_do_not_use_character_entities_as_icons(self):
        template_root = Path(__file__).parent / 'templates' / 'riskapp'
        icon_entities = re.compile(r'&#(?:\d+|x[\da-fA-F]+);')
        icon_spans = re.compile(r'<span[^>]*class="[^"]*\bicon\b[^"]*"[^>]*>(.*?)</span>', re.DOTALL)
        for template in template_root.rglob('*.html'):
            source = template.read_text(encoding='utf-8')
            self.assertIsNone(icon_entities.search(source), f'Character icon entity in {template}')
            pictographs = {
                character for character in source
                if unicodedata.category(character) == 'So'
            }
            self.assertFalse(pictographs, f'Non-SVG pictograph in {template}: {pictographs}')
            for icon_markup in icon_spans.findall(source):
                self.assertTrue(
                    '<svg' in icon_markup or "partials/icon.html" in icon_markup,
                    f'Non-SVG icon in {template}: {icon_markup.strip()}',
                )

    def test_product_theme_uses_color_tokens(self):
        stylesheet = Path(__file__).parent / 'static' / 'riskapp' / 'css' / 'product.css'
        source = stylesheet.read_text(encoding='utf-8')
        self.assertIsNone(
            re.search(r'#[\da-fA-F]{3,8}\b|rgba?\(', source),
            'Theme colors in product.css must be defined in tokens.css.',
        )

    def test_empty_state_uses_the_shared_svg_icon(self):
        html = self.render_partial('empty_state', empty_id='empty')
        self.assertIn('<svg', html)
        self.assertIn('empty-state-card__icon', html)

    def test_data_table_has_accessible_table_structure(self):
        html = self.render_partial(
            'data_table',
            headers=['Student', 'Next step'],
            rows=[['Example', 'Offer a check-in']],
            table_label='Example students',
        )
        self.assertIn('aria-label="Example students"', html)
        self.assertIn('<th scope="col">Student</th>', html)
        self.assertIn('Offer a check-in', html)

    def test_feedback_components_have_accessible_announcements(self):
        toast = self.render_partial('toast', toast_kind='success', toast_message='Saved.')
        skeleton = self.render_partial('loading_skeleton')
        error = self.render_partial('error_state', error_id='test-error')
        self.assertIn('aria-live="polite"', toast)
        self.assertIn('role="status"', skeleton)
        self.assertIn('role="alert"', error)

    def test_notification_dropdown_partial_has_live_region_and_empty_copy(self):
        html = self.render_partial(
            'notification_dropdown',
            notifications=[],
            unread_notification_count=0,
            user_role='student',
            notification_oob=False,
        )
        self.assertIn('aria-live="polite"', html)
        self.assertIn('You’re all caught up.', html)

    def test_chart_card_exposes_json_data_and_accessible_table(self):
        html = self.render_partial(
            'chart_card',
            chart_id='weekly-chart',
            chart_title='Weekly support signals',
            chart_description='Weekly support signals over time',
            chart_data={'labels': ['Week 1'], 'datasets': []},
            chart_headers=['Week', 'Signal'],
            chart_rows=[['Week 1', 'Attendance']],
        )
        self.assertIn('aria-label="Weekly support signals over time"', html)
        self.assertIn('"labels": ["Week 1"]', html)
        self.assertIn('aria-controls="weekly-chart-table"', html)
        self.assertIn('data-show-label="View as table"', html)
        self.assertIn('data-hide-label="Hide table"', html)
        self.assertIn('<th scope="col">Week</th>', html)
        self.assertIn('Attendance', html)

    def test_pdf_report_download_returns_a_pdf(self):
        engines['django'].get_template('riskapp/pdf_report.html')
        response = _pdf_download(
            'Support summary',
            ['Support band', 'Student count'],
            [['Watch', 2]],
            'support-summary.pdf',
        )
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertEqual(
            response['Content-Disposition'],
            'attachment; filename="support-summary.pdf"',
        )
        self.assertTrue(response.content.startswith(b'%PDF'))

    def test_all_component_templates_compile(self):
        names = (
            'band_badge',
            'kpi_card',
            'factor_bar',
            'sparkline',
            'trend_chip',
            'data_table',
            'drawer',
            'toast',
            'confirm_modal',
            'empty_state',
            'loading_skeleton',
            'error_state',
            'chart_card',
            'page_header',
            'notification_dropdown',
            'icon',
        )
        for name in names:
            with self.subTest(component=name):
                try:
                    engines['django'].get_template(f'riskapp/partials/{name}.html')
                except TemplateDoesNotExist:
                    self.fail(f'The {name} component template is missing.')


class ComponentGalleryTests(TestCase):
    @override_settings(DEBUG=True)
    def test_debug_gallery_renders_all_component_groups(self):
        response = self.client.get(reverse('component_gallery'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Support bands')
        self.assertContains(response, 'Feedback and next steps')
        self.assertContains(response, 'Watch')
        self.assertContains(response, 'aria-modal="true"')

    @override_settings(DEBUG=False)
    def test_gallery_is_not_available_outside_debug(self):
        response = self.client.get(reverse('component_gallery'))
        self.assertEqual(response.status_code, 404)

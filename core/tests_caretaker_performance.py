from datetime import date

from django.contrib.auth.models import Group, User
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from core.models import (
    CaretakerPerformanceAssessment,
    HeritageSite,
    InspectionRecord,
)


PERFORMANCE_URL = '/api/v1/inspections/performance/'


@override_settings(SECURE_SSL_REDIRECT=False)
class OfflineCaretakerPerformanceApiTests(TestCase):
    def setUp(self):
        self.superuser = User.objects.create_user(
            'admin', password='x', is_superuser=True, is_staff=True
        )
        inspector_group = Group.objects.create(name='文物看护员')
        self.inspector = User.objects.create_user(
            'keeper', password='x', first_name='看护员甲'
        )
        self.inspector.groups.add(inspector_group)
        self.site = HeritageSite.objects.create(
            name='测试文物',
            sip_code='OFF-PERF-001',
            category='GJZ',
            level='XB',
            address='鄯善县',
            longitude=90,
            latitude=42,
        )
        self.month = timezone.localdate().strftime('%Y-%m')
        self.client = APIClient()
        self.client.force_authenticate(self.superuser)

    def test_records_link_without_online_assignment_models(self):
        InspectionRecord.objects.create(
            site=self.site,
            inspector=self.inspector,
            photo='inspections/test.jpg',
            latitude=42,
            longitude=90,
        )

        response = self.client.get(PERFORMANCE_URL, {'period': self.month})

        self.assertEqual(response.status_code, 200, response.content)
        row = response.json()['data']['rows'][0]
        self.assertEqual(row['statistics']['record_count'], 1)
        self.assertEqual(row['statistics']['assigned_site_count'], 0)
        self.assertIsNone(row['statistics']['suggested_scores']['patrol'])
        self.assertEqual(row['statistics']['suggested_scores']['reporting'], 20)

    def test_event_and_final_assessment_are_persisted_offline(self):
        event_response = self.client.post(PERFORMANCE_URL, {
            'action': 'add_event',
            'period': self.month,
            'inspector_id': self.inspector.id,
            'event_type': 'reward',
            'title': '及时报告隐患',
            'rule_reference': '第9条',
            'score_delta': 3,
            'reward_amount': 300,
            'occurred_at': date.today().isoformat(),
        }, format='json')
        self.assertEqual(event_response.status_code, 200, event_response.content)

        response = self.client.post(PERFORMANCE_URL, {
            'action': 'save_assessment',
            'period': self.month,
            'inspector_id': self.inspector.id,
            'scores': {
                'patrol': 26, 'reporting': 20, 'emergency': 15,
                'training': 10, 'equipment': 10, 'discipline': 5,
            },
            'review_note': '离线复核',
            'finalize': True,
        }, format='json')

        self.assertEqual(response.status_code, 200, response.content)
        assessment = CaretakerPerformanceAssessment.objects.get()
        self.assertTrue(assessment.is_final)
        self.assertEqual(assessment.review_note, '离线复核')

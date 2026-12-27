"""
Regression tests for section-scoped PlatformConfig API permissions and caching.
"""

from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from apps.accounts.constants import UserRole
from apps.accounts.models import PlatformConfigSection, User


class PlatformConfigApiTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.admin = User.objects.create_user(
            phone_number="+250780999001",
            password="test-password-123",
            first_name="Admin",
            last_name="Tester",
            role=UserRole.SYSTEM_ADMIN,
        )
        self.student = User.objects.create_user(
            phone_number="+250780999002",
            password="test-password-123",
            first_name="Student",
            last_name="Tester",
            role=UserRole.STUDENT,
        )
        PlatformConfigSection.objects.create(
            section_key="publicStats",
            data={"students": 500},
        )
        PlatformConfigSection.objects.create(
            section_key="smsApiKeys",
            data={"secret": "should-not-leak"},
        )

    def test_public_endpoint_filters_sections_and_hides_private_keys(self):
        res = self.client.get("/api/v1/auth/config/public/?sections=publicStats,smsApiKeys")
        self.assertEqual(res.status_code, 200)
        data = res.data["data"]
        self.assertIn("publicStats", data)
        self.assertNotIn("smsApiKeys", data)

    def test_student_cannot_edit_config_section(self):
        self.client.force_authenticate(self.student)
        res = self.client.patch(
            "/api/v1/auth/config/admin/publicStats/",
            {"data": {"students": 999999}},
            format="json",
        )
        self.assertEqual(res.status_code, 403)

    def test_admin_can_update_section_and_cache_invalidates(self):
        # Prime cache
        self.client.get("/api/v1/auth/config/public/")

        self.client.force_authenticate(self.admin)
        res = self.client.patch(
            "/api/v1/auth/config/admin/publicStats/",
            {"data": {"students": 750}},
            format="json",
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["data"]["version"], 2)

        # Public GET immediately reflects updated value
        pub = self.client.get("/api/v1/auth/config/public/?sections=publicStats")
        self.assertEqual(pub.data["data"]["publicStats"]["students"], 750)

"""
Management command: seed_platform_config
========================================
Seeds PostgreSQL `PlatformConfigSection` rows from `SifoDrive_frontend/public/platform-config.json`
without deleting the JSON file (kept as offline fallback seed).
"""

import json
import os

from django.conf import settings
from django.core.management.base import BaseCommand

from apps.accounts.models.platform_config import (
    PlatformConfigSection,
    invalidate_platform_config_cache,
)


class Command(BaseCommand):
    help = "Seed PlatformConfigSection rows from frontend public/platform-config.json."

    def add_arguments(self, parser):
        parser.add_argument("--overwrite", action="store_true", help="Overwrite existing DB sections.")
        parser.add_argument(
            "--path",
            default="",
            help="Optional path to platform-config.json.",
        )

    def handle(self, *args, **options):
        path = options["path"] or os.path.join(
            os.path.dirname(settings.BASE_DIR),
            "SifoDrive_frontend",
            "public",
            "platform-config.json",
        )
        if not os.path.exists(path):
            self.stderr.write(self.style.ERROR(f"Seed file not found: {path}"))
            return

        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)

        if not isinstance(raw, dict):
            self.stderr.write(self.style.ERROR("platform-config.json must be a top-level JSON object."))
            return

        created_count = 0
        updated_count = 0
        for key, value in raw.items():
            if options["overwrite"]:
                _, created = PlatformConfigSection.objects.update_or_create(
                    section_key=key,
                    defaults={"data": value},
                )
                if created:
                    created_count += 1
                else:
                    updated_count += 1
            else:
                _, created = PlatformConfigSection.objects.get_or_create(
                    section_key=key,
                    defaults={"data": value},
                )
                if created:
                    created_count += 1

        invalidate_platform_config_cache()
        self.stdout.write(
            self.style.SUCCESS(
                f"Platform config seeded from {os.path.basename(path)}: {created_count} created, {updated_count} updated."
            )
        )

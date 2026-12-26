from django.core.management.base import BaseCommand

from apps.notifications.services import TemplateService


class Command(BaseCommand):
    help = "Idempotently seed default bilingual (RW/EN) SMS templates including automated confirmation triggers."

    def handle(self, *args, **options):
        stats = TemplateService.seed_default_templates()
        self.stdout.write(
            self.style.SUCCESS(
                f"SMS templates synced: {stats['created']} created, {stats['existing']} already present ({stats['total']} total)."
            )
        )

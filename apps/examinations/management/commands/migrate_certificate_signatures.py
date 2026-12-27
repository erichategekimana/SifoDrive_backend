"""
Management command: migrate_certificate_signatures
==================================================
Converts any Base64 `data:image/...` signatures in `CertificateTemplate` and
`Certificate.template_snapshot` to compressed WebP files stored in `default_storage`.
"""

from django.core.management.base import BaseCommand

from apps.examinations.models import Certificate, CertificateTemplate


class Command(BaseCommand):
    help = "Convert Base64 certificate signatures to stored WebP URLs."

    def handle(self, *args, **options):
        tpl_updated = 0
        for tpl in CertificateTemplate.objects.all():
            changed = False
            if tpl.training_admin_signature and tpl.training_admin_signature.startswith("data:image/"):
                tpl.training_admin_signature = CertificateTemplate._offload_signature_to_storage(
                    tpl.training_admin_signature, f"{tpl.template_type.lower()}_admin"
                )
                changed = True
            if tpl.director_signature and tpl.director_signature.startswith("data:image/"):
                tpl.director_signature = CertificateTemplate._offload_signature_to_storage(
                    tpl.director_signature, f"{tpl.template_type.lower()}_director"
                )
                changed = True
            if changed:
                tpl.save(update_fields=["training_admin_signature", "director_signature", "updated_at"])
                tpl_updated += 1

        cert_updated = 0
        for cert in Certificate.objects.all().iterator(chunk_size=100):
            snap = cert.template_snapshot
            if not isinstance(snap, dict):
                continue
            changed = False
            for field in ("training_admin_signature", "director_signature"):
                val = snap.get(field)
                if isinstance(val, str) and val.startswith("data:image/"):
                    snap[field] = CertificateTemplate._offload_signature_to_storage(
                        val, f"cert_{cert.certificate_number}_{field}"
                    )
                    changed = True
            if changed:
                cert.template_snapshot = snap
                cert.save(update_fields=["template_snapshot", "updated_at"])
                cert_updated += 1

        self.stdout.write(
            self.style.SUCCESS(
                f"Converted Base64 signatures: {tpl_updated} templates, {cert_updated} certificates."
            )
        )

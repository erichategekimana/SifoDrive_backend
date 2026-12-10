from django.db import migrations
from django.utils.dateparse import parse_datetime

from apps.examinations.standard_exams import STANDARD_EXAMS


def seed_standard_exams(apps, schema_editor):
    """Creates the two permanent exam windows (Student official + Public) with their fixed IDs."""
    Exam = apps.get_model("examinations", "Exam")
    for std in STANDARD_EXAMS:
        Exam.objects.update_or_create(
            id=std["id"],
            defaults={
                "title": std["title"],
                "title_kinyarwanda": std["title_kinyarwanda"],
                "title_french": std["title_french"],
                "exam_type": std["exam_type"],
                "status": std["status"],
                "open_date": parse_datetime(std["open_date"]) if std.get("open_date") else None,
                "due_date": parse_datetime(std["due_date"]) if std.get("due_date") else None,
                "closing_date": parse_datetime(std["closing_date"]) if std.get("closing_date") else None,
                "instructions": std["instructions"],
                "instructions_kinyarwanda": std["instructions_kinyarwanda"],
                "instructions_french": std["instructions_french"],
                "rubric": std["rubric"],
                "rubric_kinyarwanda": std["rubric_kinyarwanda"],
                "rubric_french": std["rubric_french"],
                "is_published": std["is_published"],
            },
        )


class Migration(migrations.Migration):

    dependencies = [
        ("examinations", "0004_exam_sessions_database_first"),
    ]

    operations = [
        migrations.RunPython(seed_standard_exams, migrations.RunPython.noop),
    ]

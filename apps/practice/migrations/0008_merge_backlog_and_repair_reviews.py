from django.db import migrations
from django.db.models import Count
from django.utils import timezone


ACTIVE_STATUSES = ("open", "in_review")


def merge_backlog_and_repair_reviews(apps, schema_editor):
    MistakeBacklogItem = apps.get_model("practice", "MistakeBacklogItem")
    ReviewSchedule = apps.get_model("practice", "ReviewSchedule")
    AssignmentSkillTag = apps.get_model("content", "AssignmentSkillTag")

    duplicate_groups = (
        MistakeBacklogItem.objects.filter(status__in=ACTIVE_STATUSES)
        .values("student_id", "assignment_id")
        .annotate(total=Count("id"))
        .filter(total__gt=1)
    )
    for group in duplicate_groups.iterator():
        cards = list(
            MistakeBacklogItem.objects.filter(
                student_id=group["student_id"],
                assignment_id=group["assignment_id"],
                status__in=ACTIVE_STATUSES,
            ).order_by("created_at", "pk")
        )
        survivor, duplicates = cards[0], cards[1:]
        survivor.error_count = max(card.error_count for card in cards)
        survivor.error_type = next(
            (card.error_type for card in cards if card.error_type != "unknown"),
            "unknown",
        )
        primary_tag = (
            AssignmentSkillTag.objects.filter(assignment_id=survivor.assignment_id)
            .order_by("-weight", "node__order", "node_id")
            .first()
        )
        update_fields = ["error_count", "error_type"]
        if primary_tag is not None and survivor.node_id != primary_tag.node_id:
            survivor.node_id = primary_tag.node_id
            update_fields.append("node")
        survivor.save(update_fields=update_fields)

        duplicate_ids = [card.pk for card in duplicates]
        MistakeBacklogItem.objects.filter(pk__in=duplicate_ids).update(status="merged")
        ReviewSchedule.objects.filter(
            backlog_item_id__in=duplicate_ids,
            status="pending",
        ).update(status="cancelled")

    today = timezone.localdate()
    stuck_cards = MistakeBacklogItem.objects.filter(status="in_review").exclude(
        reviews__status="pending"
    )
    for card in stuck_cards.iterator():
        last_review = card.reviews.order_by("-due_date", "-pk").first()
        ReviewSchedule.objects.get_or_create(
            backlog_item_id=card.pk,
            status="pending",
            defaults={
                "interval_days": last_review.interval_days if last_review else 1,
                "due_date": today,
                "assignment_id": last_review.assignment_id if last_review else None,
            },
        )


class Migration(migrations.Migration):
    dependencies = [
        ("practice", "0007_backlog_v2_schema"),
    ]

    operations = [
        migrations.RunPython(
            merge_backlog_and_repair_reviews,
            reverse_code=migrations.RunPython.noop,
        ),
    ]

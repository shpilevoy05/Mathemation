from celery import shared_task


@shared_task
def mark_missed_reviews():
    """Compatibility no-op: overdue pending reviews deliberately remain due."""
    return 0

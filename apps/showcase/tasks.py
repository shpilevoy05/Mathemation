from celery import shared_task
from django.core.management import call_command


@shared_task
def refresh_showcase_daily():
    """Rebuild the disposable public showcase from current reference data."""
    call_command("refresh_showcase", verbosity=0)

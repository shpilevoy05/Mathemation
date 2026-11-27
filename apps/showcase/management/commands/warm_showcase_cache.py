from django.core.management.base import BaseCommand

from apps.showcase.services import rebuild_showcase_cache


class Command(BaseCommand):
    help = "Сбрасывает версию и прогревает кеш публичной витрины."

    def handle(self, *args, **options):
        _version, page_count, elapsed = rebuild_showcase_cache()
        self.stdout.write(
            self.style.SUCCESS(
                f"Showcase cache warmed: {page_count} pages in {elapsed:.3f}s"
            )
        )

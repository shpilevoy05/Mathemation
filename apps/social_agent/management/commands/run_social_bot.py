import time

from django.conf import settings
from django.core.management.base import BaseCommand

from ...bot import process_updates

# Пока агент выключен, процесс не завершается: контейнер с restart: unless-stopped
# иначе перезапускал бы его по кругу. Раз в час он просто просыпается и снова спит.
IDLE_SLEEP_SECONDS = 3600


class Command(BaseCommand):
    help = "Запустить long-polling бота согласования публикаций"

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="Обработать один запрос getUpdates и выйти")

    def handle(self, *args, **options):
        if not settings.SOCIAL_AGENT_ENABLED or not settings.SOCIAL_AGENT_TELEGRAM_BOT_TOKEN:
            self.stdout.write(
                "Соцагент выключен или не задан токен бота: Telegram не опрашивается."
            )
            if options["once"]:
                return
            try:
                while True:
                    time.sleep(IDLE_SLEEP_SECONDS)
            except KeyboardInterrupt:
                return
        try:
            while True:
                process_updates()
                if options["once"]:
                    return
                time.sleep(1)
        except KeyboardInterrupt:
            self.stdout.write("Бот остановлен")

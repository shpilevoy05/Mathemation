import secrets
import string

from django.core.management.base import BaseCommand, CommandError

from apps.accounts.models import User
from apps.accounts.qa import unlock_everything
from apps.accounts.services import create_account


class Command(BaseCommand):
    help = (
        "Создать (или освежить) тестового ученика, у которого открыто всё: "
        "навыки и уроки пройдены, вся косметика в инвентаре, высшая лига. "
        "Только для проверки экранов командой, не для настоящих учеников."
    )

    def add_arguments(self, parser):
        parser.add_argument("--username", default="tester")
        parser.add_argument("--email", default="info+tester@mathemation.ru")
        parser.add_argument("--first-name", default="Тестовый ученик")

    def handle(self, *args, **options):
        username = options["username"]
        user = User.objects.filter(username=username).first()
        password = None
        if user is None:
            alphabet = string.ascii_letters + string.digits
            password = "-".join(
                "".join(secrets.choice(alphabet) for _ in range(5)) for _ in range(4)
            )
            user = create_account(
                role=User.Role.STUDENT,
                username=username,
                email=options["email"],
                password=password,
                first_name=options["first_name"],
            )
        if user.role != User.Role.STUDENT or not hasattr(user, "student_profile"):
            raise CommandError(f"{username} — не ученик, открывать нечего.")

        summary = unlock_everything(user.student_profile)
        self.stdout.write(
            "Открыто: навыков {skills}, уроков {lessons}, косметики {cosmetics}; "
            "сигм {sigmas}; лига {league}.".format(**summary)
        )
        if password:
            self.stdout.write(f"Создан {username}, пароль: {password}")
        else:
            self.stdout.write(f"{username} уже был — пароль не менялся.")

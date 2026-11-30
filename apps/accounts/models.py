from django.contrib.auth.models import AbstractUser
from django.db import models


class User(AbstractUser):
    class Role(models.TextChoices):
        STUDENT = "student"
        PARENT = "parent"
        EXPERT = "expert"
        METHODIST = "methodist"
        SMM = "smm", "SMM"

    role = models.CharField(max_length=16, choices=Role.choices, default=Role.STUDENT)
    must_change_password = models.BooleanField(default=False)


class TwoFactorDevice(models.Model):
    """Второй фактор сотрудника: секрет TOTP и резервные коды.

    Секрет лежит в базе в открытом виде — иначе его нечем проверять; защита
    здесь не в хешировании, а в том, что доступ к базе уже означает компромисс.
    Резервные коды, наоборот, хранятся хешами: они заменяют телефон целиком.
    """

    user = models.OneToOneField(
        "accounts.User", on_delete=models.CASCADE, related_name="two_factor"
    )
    secret = models.CharField(max_length=64)
    # Пока фактор не подтверждён кодом, он не считается настроенным: иначе
    # человек запишет секрет с ошибкой и потеряет доступ к своему аккаунту.
    confirmed_at = models.DateTimeField(null=True, blank=True)
    # Последний принятый шаг времени: подсмотренный код нельзя ввести дважды.
    last_step = models.BigIntegerField(default=0)
    recovery_hashes = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        state = "подтверждён" if self.is_confirmed else "не подтверждён"
        return f"2FA {self.user.username} ({state})"

    @property
    def is_confirmed(self) -> bool:
        return self.confirmed_at is not None

    @property
    def recovery_left(self) -> int:
        return len(self.recovery_hashes or [])


class StudentProfile(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="student_profile")
    is_showcase = models.BooleanField(default=False, db_index=True)
    target_score = models.PositiveSmallIntegerField(default=80)
    exam_date = models.DateField(null=True, blank=True)
    # Filled from the entry diagnostic; None until diagnostics are completed.
    start_score = models.PositiveSmallIntegerField(null=True, blank=True)
    weekly_hours = models.PositiveSmallIntegerField(default=6)
    # Поправка прогноза в ПЕРВИЧНЫХ баллах: таблица перевода нелинейна, поэтому
    # сдвиг в тестовых означал разную ошибку на разных участках шкалы.
    primary_calibration = models.FloatField(default=0)
    # Дисперсия ошибки прогноза (первичные баллы²) — из неё считается интервал.
    primary_error_variance = models.FloatField(default=0)
    # Сколько пробников уже сверено с прогнозом.
    calibration_samples = models.PositiveSmallIntegerField(default=0)
    # Публичное имя в лигах и на арене — из словаря apps/accounts/nicknames.py.
    # Имя, фамилия и логин другим ученикам не показываются.
    nickname = models.CharField("ник", max_length=40, unique=True, null=True, blank=True)
    # Код, по которому зовут в друзья: логин — половина данных для входа, его
    # другим ученикам знать незачем.
    friend_code = models.CharField("код дружбы", max_length=8, unique=True, null=True, blank=True)

    def __str__(self):
        return f"Student {self.user.username}"

    @property
    def public_name(self) -> str:
        """Как ученика видят другие ученики."""
        return self.nickname or "Ученик"

    def save(self, *args, **kwargs):
        from .nicknames import unique_friend_code, unique_nickname

        fields = kwargs.get("update_fields")
        if not self.nickname and (fields is None or "nickname" in fields):
            self.nickname = unique_nickname()
        if not self.friend_code and (fields is None or "friend_code" in fields):
            self.friend_code = unique_friend_code()
        super().save(*args, **kwargs)


class ParentProfile(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="parent_profile")
    is_showcase = models.BooleanField(default=False, db_index=True)
    children = models.ManyToManyField(StudentProfile, related_name="parents", blank=True)

    def __str__(self):
        return f"Parent {self.user.username}"


class StudentGroup(models.Model):
    """Поток или класс: методист выдаёт домашку и следит за группой целиком."""

    title = models.CharField(max_length=200)
    curator = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="curated_groups"
    )
    students = models.ManyToManyField(StudentProfile, related_name="groups", blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["title"]

    def __str__(self):
        return self.title


class Invite(models.Model):
    """Одноразовый код приглашения.

    Учеников не заводят вручную с паролем: методист выдаёт код, человек
    регистрируется сам. Код одноразовый и со сроком — иначе он утекает и по
    нему в группу попадают посторонние.
    """

    code = models.CharField(max_length=32, unique=True)
    role = models.CharField(
        max_length=16, choices=User.Role.choices, default=User.Role.STUDENT
    )
    group = models.ForeignKey(
        StudentGroup, on_delete=models.SET_NULL, null=True, blank=True, related_name="invites"
    )
    for_student = models.ForeignKey(
        StudentProfile,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="parent_invites",
    )
    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="created_invites"
    )
    expires_at = models.DateTimeField()
    used_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="used_invites"
    )
    used_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.code} ({self.get_role_display()})"

    @property
    def is_used(self) -> bool:
        return self.used_by_id is not None

"""Формы регистрации и настроек аккаунта."""

from django import forms
from django.contrib.auth import authenticate
from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError

from .models import User
from .validators import canonical_login_username, validate_available_username


class CanonicalAuthenticationForm(AuthenticationForm):
    """Authenticate legacy exact-case names, then canonical new usernames."""

    def clean(self):
        username = self.cleaned_data.get("username")
        password = self.cleaned_data.get("password")

        if username is not None and password:
            candidates = (username, canonical_login_username(username))
            for candidate in dict.fromkeys(candidates):
                self.user_cache = authenticate(
                    self.request, username=candidate, password=password
                )
                if self.user_cache is not None:
                    break
            if self.user_cache is None:
                raise self.get_invalid_login_error()
            self.confirm_login_allowed(self.user_cache)

        return self.cleaned_data


class TwoFactorCodeForm(forms.Form):
    """Код из приложения или резервный код.

    Одно поле на оба случая: человек, потерявший телефон, не должен искать,
    куда именно вводить запасной код.
    """

    code = forms.CharField(label="Код", max_length=32)

    def clean_code(self):
        return self.cleaned_data["code"].strip().replace(" ", "")


class InviteRegistrationForm(forms.Form):
    """Регистрация ученика или родителя по одноразовому коду.

    Форма проверяет только то, что можно проверить без записи: занятость
    логина и стойкость пароля. Валидность самого кода остаётся за
    `accept_invite`, чтобы гонка двух регистраций по одному коду решалась в
    одной транзакции с блокировкой.
    """

    code = forms.CharField(label="Код приглашения", max_length=64)
    username = forms.CharField(label="Логин", max_length=150)
    email = forms.EmailField(label="Электронная почта", max_length=254)
    password1 = forms.CharField(label="Пароль", widget=forms.PasswordInput, strip=False)
    password2 = forms.CharField(
        label="Пароль ещё раз", widget=forms.PasswordInput, strip=False
    )
    accept_terms = forms.BooleanField(label="Я принимаю пользовательское соглашение")
    accept_privacy = forms.BooleanField(
        label="Даю согласие на обработку персональных данных"
    )

    def __init__(self, *args, invite=None, **kwargs):
        super().__init__(*args, **kwargs)
        role = getattr(invite, "role", User.Role.STUDENT)
        if role == User.Role.STUDENT:
            self.fields["age_declaration"] = forms.BooleanField(
                label=(
                    "Мне есть 14 лет, а если мне меньше 18 — мой родитель (законный "
                    "представитель) согласен на регистрацию и подтвердит это по запросу"
                )
            )
        if role == User.Role.PARENT and getattr(invite, "for_student_id", None):
            self.fields["parent_child_consent"] = forms.BooleanField(
                label=(
                    "Как законный представитель даю согласие на обработку "
                    "персональных данных ребёнка"
                )
            )

    def clean_code(self):
        return self.cleaned_data["code"].strip()

    def clean_username(self):
        return validate_available_username(self.cleaned_data["username"])

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        if User.objects.filter(email__iexact=email, is_active=True).exists():
            raise ValidationError(
                "Этот адрес электронной почты уже используется другим активным пользователем."
            )
        return email

    def clean(self):
        cleaned = super().clean()
        password1, password2 = cleaned.get("password1"), cleaned.get("password2")
        if password1 and password2 and password1 != password2:
            self.add_error("password2", "Пароли не совпадают.")
        elif password1:
            try:
                validate_password(password1)
            except ValidationError as error:
                self.add_error("password1", error)
        return cleaned


class OpenSignupForm(forms.Form):
    role = forms.ChoiceField(
        label="Кто будет пользоваться аккаунтом",
        choices=((User.Role.STUDENT, "Я ученик"), (User.Role.PARENT, "Я родитель")),
        widget=forms.RadioSelect,
    )
    first_name = forms.CharField(label="Имя", max_length=150)
    username = forms.CharField(label="Логин", min_length=3, max_length=32)
    email = forms.EmailField(label="Электронная почта", max_length=254)
    password1 = forms.CharField(label="Пароль", widget=forms.PasswordInput, strip=False)
    password2 = forms.CharField(
        label="Пароль ещё раз", widget=forms.PasswordInput, strip=False
    )
    accept_terms = forms.BooleanField(label="Я принимаю пользовательское соглашение")
    accept_privacy = forms.BooleanField(
        label="Даю согласие на обработку персональных данных"
    )
    age_declaration = forms.BooleanField(
        required=False,
        label=(
            "Мне есть 14 лет, а если мне меньше 18 — мой родитель (законный "
            "представитель) согласен на регистрацию и подтвердит это по запросу"
        ),
    )
    website = forms.CharField(required=False, widget=forms.HiddenInput)

    def clean_first_name(self):
        return self.cleaned_data["first_name"].strip()

    def clean_username(self):
        return validate_available_username(self.cleaned_data["username"])

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        if User.objects.filter(email__iexact=email, is_active=True).exists():
            raise ValidationError(
                "Этот адрес электронной почты уже используется другим активным пользователем."
            )
        return email

    def clean(self):
        cleaned = super().clean()
        if (
            cleaned.get("role") == User.Role.STUDENT
            and not cleaned.get("age_declaration")
        ):
            self.add_error("age_declaration", "Подтвердите возраст и осведомлённость родителя.")
        password1, password2 = cleaned.get("password1"), cleaned.get("password2")
        if password1 and password2 and password1 != password2:
            self.add_error("password2", "Пароли не совпадают.")
        elif password1:
            try:
                validate_password(password1)
            except ValidationError as error:
                self.add_error("password1", error)
        return cleaned


class ParentInviteAcceptanceForm(forms.Form):
    code = forms.CharField(label="Код приглашения", max_length=64)
    parent_child_consent = forms.BooleanField(
        label=(
            "Как законный представитель даю согласие на обработку "
            "персональных данных ребёнка"
        )
    )

    def __init__(self, *args, code: str | None = None, **kwargs):
        super().__init__(*args, **kwargs)
        if code is not None:
            self.fields["code"].initial = code
            self.fields["code"].disabled = True

    def clean_code(self):
        return self.cleaned_data["code"].strip()


class AccountSettingsForm(forms.Form):
    first_name = forms.CharField(label="Имя", max_length=150, required=False)
    last_name = forms.CharField(label="Фамилия", max_length=150, required=False)
    email = forms.EmailField(label="Электронная почта", max_length=254)

    def __init__(self, *args, user: User, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        if User.objects.filter(email__iexact=email, is_active=True).exclude(pk=self.user.pk).exists():
            raise ValidationError(
                "Этот адрес электронной почты уже используется другим активным пользователем."
            )
        return email

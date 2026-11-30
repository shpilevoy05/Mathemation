"""Вход и саморегистрация по коду приглашения."""

import logging

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login, update_session_auth_hash
from django.contrib.auth.forms import PasswordChangeForm
from django.contrib.auth.views import LoginView, PasswordResetConfirmView, PasswordResetView
from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import redirect, render
from django.urls import reverse, reverse_lazy
from django.utils.http import url_has_allowed_host_and_scheme

from django.contrib.auth.decorators import login_required

from .forms import (
    AccountSettingsForm, CanonicalAuthenticationForm, InviteRegistrationForm,
    OpenSignupForm, ParentInviteAcceptanceForm, TwoFactorCodeForm,
)
from apps.marketing.services import record_signup

from .nicknames import change_nickname, nickname_candidates

from .models import Invite, User
from .services import (
    accept_invite,
    accept_parent_invite,
    active_parent_invites,
    clear_password_change_requirement,
    create_parent_invite,
    create_account,
    revoke_parent_invite,
    update_account,
)
from .throttling import (
    client_ip,
    invite_guard,
    login_guard,
    password_reset_guard,
    signup_guard,
    two_factor_guard,
)
from .two_factor import is_required_for, provisioning_uri
from .two_factor_services import (
    check_code,
    confirm_enrollment,
    get_device,
    mark_session_passed,
    session_passed,
    start_enrollment,
)

logger = logging.getLogger("matemacia.security")

BLOCKED_MESSAGE = (
    "Слишком много неудачных попыток. Подождите 15 минут или напишите куратору."
)
INVITE_BLOCKED_MESSAGE = (
    "Слишком много попыток ввести код. Попробуйте через час или попросите "
    "куратора выдать новый код."
)
TWO_FACTOR_BLOCKED_MESSAGE = (
    "Слишком много неверных кодов. Подождите 15 минут — за это время код в "
    "приложении сменится несколько раз."
)
from .validators import canonical_login_username
SIGNUP_BLOCKED_MESSAGE = (
    "С этого адреса было слишком много регистраций или попыток. "
    "Попробуйте снова через час."
)


class ThrottledLoginView(LoginView):
    """Вход с ограничением перебора.

    Считаем и по адресу, и по логину: за одним адресом может сидеть весь класс,
    а один логин подбирают с разных адресов.
    """

    template_name = "registration/login.html"
    authentication_form = CanonicalAuthenticationForm

    def _senders(self, request) -> list[str]:
        username = canonical_login_username(request.POST.get("username") or "")
        senders = [f"ip:{client_ip(request)}"]
        if username:
            senders.append(f"user:{username}")
        return senders

    def post(self, request, *args, **kwargs):
        senders = self._senders(request)
        if login_guard.is_blocked(senders):
            logger.warning("login blocked: senders=%s", senders)
            form = self.get_form()
            form.add_error(None, BLOCKED_MESSAGE)
            return self.render_to_response(self.get_context_data(form=form))
        self._current_senders = senders
        return super().post(request, *args, **kwargs)

    def form_valid(self, form):
        login_guard.reset(getattr(self, "_current_senders", []))
        return super().form_valid(form)

    def form_invalid(self, form):
        login_guard.register_failure(getattr(self, "_current_senders", []))
        return super().form_invalid(form)


class ThrottledPasswordResetView(PasswordResetView):
    template_name = "registration/password_reset_form.html"
    email_template_name = "registration/password_reset_email.txt"
    subject_template_name = "registration/password_reset_subject.txt"
    success_url = reverse_lazy("password_reset_done")

    def post(self, request, *args, **kwargs):
        email = (request.POST.get("email") or "").strip().lower()
        senders = [f"ip:{client_ip(request)}"]
        if email:
            senders.append(f"email:{email}")
        if password_reset_guard.is_blocked(senders):
            logger.warning("password reset blocked: ip=%s", client_ip(request))
            return redirect(self.success_url)
        password_reset_guard.register_failure(senders)
        return super().post(request, *args, **kwargs)


class ClearingPasswordResetConfirmView(PasswordResetConfirmView):
    """Сброс по почте тоже завершает режим временного пароля."""

    def form_valid(self, form):
        response = super().form_valid(form)
        clear_password_change_requirement(form.user)
        return response


@login_required
def two_factor_setup(request):
    """Настройка второго фактора: секрет, подтверждение и резервные коды."""
    if not is_required_for(request.user):
        return redirect("dashboard")
    device = get_device(request.user)
    if device is not None and device.is_confirmed:
        return redirect("two_factor_verify" if not session_passed(request) else "dashboard")

    form = TwoFactorCodeForm(request.POST or None)
    recovery_codes = None
    if request.method == "POST" and form.is_valid():
        recovery_codes = confirm_enrollment(request.user, form.cleaned_data["code"])
        if recovery_codes is None:
            form.add_error("code", "Код не подошёл. Проверьте время на телефоне.")
        else:
            # Фактор настроен — эта же сессия считается пройденной, второй раз
            # вводить код сразу после настройки бессмысленно.
            mark_session_passed(request)
            device = get_device(request.user)
    if recovery_codes is None:
        device = device or start_enrollment(request.user)

    return render(request, "registration/two_factor_setup.html", {
        "hide_nav": True,
        "form": form,
        "secret": device.secret if device else "",
        "otpauth_url": provisioning_uri(request.user, device.secret) if device else "",
        "recovery_codes": recovery_codes,
    })


@login_required
def two_factor_verify(request):
    """Ввод кода при входе сотрудника."""
    if not is_required_for(request.user) or session_passed(request):
        return redirect("dashboard")
    device = get_device(request.user)
    if device is None or not device.is_confirmed:
        return redirect("two_factor_setup")

    senders = [f"ip:{client_ip(request)}", f"user:{request.user.pk}"]
    form = TwoFactorCodeForm(request.POST or None)
    if request.method == "POST":
        if two_factor_guard.is_blocked(senders):
            # Код всего шесть цифр: без лимита он подбирается за вечер.
            logger.warning("two factor blocked: user=%s", request.user.pk)
            form.add_error(None, TWO_FACTOR_BLOCKED_MESSAGE)
        elif form.is_valid():
            if check_code(request.user, form.cleaned_data["code"]):
                two_factor_guard.reset(senders)
                mark_session_passed(request)
                return redirect(request.GET.get("next") or "dashboard")
            two_factor_guard.register_failure(senders)
            logger.warning("two factor failed: user=%s", request.user.pk)
            form.add_error("code", "Код не подошёл.")

    return render(request, "registration/two_factor_verify.html", {
        "hide_nav": True, "form": form, "recovery_left": device.recovery_left,
    })


def register_by_invite(request, code: str = ""):
    """Завести аккаунт по коду и сразу пустить человека в кабинет.

    Код приходит либо из ссылки методиста, либо руками в поле формы, поэтому
    вид один на оба входа.
    """
    if request.user.is_authenticated:
        if code and hasattr(request.user, "parent_profile"):
            parent_form, invite, accepted = _parent_invite_attempt(request, code=code)
            if accepted:
                messages.success(request, "Ребёнок добавлен в ваш аккаунт.")
                return redirect("parent_dashboard")
            return render(request, "registration/register.html", {
                "parent_invite": invite,
                "parent_form": parent_form,
                "hide_nav": True,
            })
        return redirect("dashboard")

    if request.method == "POST":
        senders = [f"ip:{client_ip(request)}"]
        invite = Invite.objects.filter(code=(request.POST.get("code") or "").strip()).first()
        form = InviteRegistrationForm(request.POST, invite=invite)
        if invite_guard.is_blocked(senders):
            # Код одноразовый и достаточно длинный, но перебирать его всё равно
            # не должно быть дёшево.
            logger.warning("invite blocked: senders=%s", senders)
            form.add_error(None, INVITE_BLOCKED_MESSAGE)
        elif form.is_valid():
            try:
                user = accept_invite(
                    form.cleaned_data["code"],
                    username=form.cleaned_data["username"],
                    email=form.cleaned_data["email"],
                    password=form.cleaned_data["password1"],
                    consent_ip=client_ip(request),
                    consent_user_agent=request.META.get("HTTP_USER_AGENT", ""),
                    parent_child_consent=form.cleaned_data.get("parent_child_consent", False),
                )
            except ValidationError as error:
                invite_guard.register_failure(senders)
                form.add_error("code", error)
            else:
                invite_guard.reset(senders)
                login(request, user)
                return redirect("parent_dashboard" if hasattr(user, "parent_profile") else "dashboard")
    else:
        invite = Invite.objects.filter(code=code).first() if code else None
        form = InviteRegistrationForm(initial={"code": code}, invite=invite)

    return render(
        request,
        "registration/register.html",
        {"form": form, "login_url": reverse("login")},
    )


def _parent_invite_attempt(request, *, code: str | None = None):
    """Validate and accept a parent invite through either parent entry point."""
    form = ParentInviteAcceptanceForm(request.POST or None, code=code)
    invite = None
    accepted = False

    if request.method == "GET":
        if code:
            invite = Invite.objects.select_related("for_student__user").filter(code=code).first()
            if invite is None:
                form.add_error(None, "Код приглашения не найден.")
        return form, invite, accepted

    senders = [f"ip:{client_ip(request)}", f"user:{request.user.pk}"]
    if invite_guard.is_blocked(senders):
        logger.warning("invite blocked: senders=%s", senders)
        form.add_error(None, INVITE_BLOCKED_MESSAGE)
        return form, invite, accepted

    if not form.is_valid():
        return form, invite, accepted

    invite = (
        Invite.objects.select_related("for_student__user")
        .filter(code=form.cleaned_data["code"])
        .first()
    )
    if invite is None:
        invite_guard.register_failure(senders)
        form.add_error(None, "Код приглашения не найден.")
        return form, invite, accepted

    try:
        accept_parent_invite(
            invite,
            request.user.parent_profile,
            parent_child_consent=form.cleaned_data["parent_child_consent"],
            consent_ip=client_ip(request),
            consent_user_agent=request.META.get("HTTP_USER_AGENT", ""),
        )
    except ValidationError as exc:
        invite_guard.register_failure(senders)
        form.add_error(None, " ".join(exc.messages))
    else:
        invite_guard.reset(senders)
        accepted = True
    return form, invite, accepted


@login_required
def parent_link(request):
    if (
        request.user.role != User.Role.PARENT
        or not hasattr(request.user, "parent_profile")
    ):
        raise PermissionDenied

    form, invite, accepted = _parent_invite_attempt(request)
    if accepted:
        messages.success(request, "Ребёнок добавлен в ваш аккаунт.")
        return redirect("parent_dashboard")
    return render(request, "registration/parent_link.html", {
        "form": form,
        "parent_invite": invite,
    })


def signup(request):
    if request.user.is_authenticated:
        return redirect("/")

    next_url = request.POST.get("next") or request.GET.get("next") or ""
    if not settings.OPEN_SIGNUP_ENABLED:
        return render(request, "registration/signup.html", {
            "open_signup_enabled": False,
            "invite_url": reverse("register"),
            "login_url": reverse("login"),
        })

    if request.method == "POST" and (request.POST.get("website") or "").strip():
        logger.warning("signup honeypot triggered: ip=%s", client_ip(request))
        messages.success(request, "Регистрация завершена. Теперь можно войти.")
        return redirect("login")

    form = OpenSignupForm(request.POST or None)
    ip = client_ip(request)
    if request.method == "POST":
        if signup_guard.is_blocked(ip):
            logger.warning("signup blocked: ip=%s", ip)
            form.add_error(None, SIGNUP_BLOCKED_MESSAGE)
        elif form.is_valid():
            try:
                user = create_account(
                    role=form.cleaned_data["role"],
                    first_name=form.cleaned_data["first_name"],
                    username=form.cleaned_data["username"],
                    email=form.cleaned_data["email"],
                    password=form.cleaned_data["password1"],
                    consent_ip=ip,
                    consent_user_agent=request.META.get("HTTP_USER_AGENT", ""),
                )
            except ValidationError as error:
                signup_guard.register_failure(ip)
                form.add_error(None, error)
            else:
                signup_guard.register_success(ip)
                login(request, user)
                # После login: он меняет сессию, а цель Метрики живёт в ней.
                record_signup(user, request)
                if next_url and url_has_allowed_host_and_scheme(
                    next_url,
                    allowed_hosts={request.get_host()},
                    require_https=request.is_secure(),
                ):
                    return redirect(next_url)
                return redirect(
                    "parent_dashboard"
                    if user.role == user.Role.PARENT
                    else "diagnostics"
                )
        else:
            signup_guard.register_failure(ip)

    return render(request, "registration/signup.html", {
        "form": form,
        "next": next_url,
        "open_signup_enabled": True,
        "invite_url": reverse("register"),
        "login_url": reverse("login"),
    })


@login_required
def account_settings(request):
    from apps.legal.views import latest_deletion_request
    initial = {
        "first_name": request.user.first_name,
        "last_name": request.user.last_name,
        "email": request.user.email,
    }
    form = AccountSettingsForm(request.POST or None, user=request.user, initial=initial)
    if request.method == "POST" and form.is_valid():
        update_account(request.user, **form.cleaned_data)
        messages.success(request, "Настройки сохранены.")
        return redirect("account_settings")
    return render(request, "registration/account_settings.html", {
        "form": form,
        "parent_invites": (
            active_parent_invites(request.user.student_profile)
            if hasattr(request.user, "student_profile") else []
        ),
        "nickname_options": _nickname_options(request),
        "deletion_request": latest_deletion_request(request.user),
    })


NICKNAME_OPTIONS_SESSION_KEY = "nickname_options"


def _nickname_options(request) -> list[str]:
    """Варианты ника для ученика. Запоминаются в сессии: принимается только предложенное."""
    if not hasattr(request.user, "student_profile"):
        return []
    options = request.session.get(NICKNAME_OPTIONS_SESSION_KEY)
    if not options or request.GET.get("nicknames") == "more":
        options = nickname_candidates(6)
        request.session[NICKNAME_OPTIONS_SESSION_KEY] = options
    return options


@login_required
def account_nickname(request):
    """Сменить ник на один из предложенных платформой."""
    profile = getattr(request.user, "student_profile", None)
    if profile is None or request.method != "POST":
        return redirect("account_settings")
    offered = request.session.get(NICKNAME_OPTIONS_SESSION_KEY) or []
    if change_nickname(profile, request.POST.get("nickname", ""), offered):
        request.session.pop(NICKNAME_OPTIONS_SESSION_KEY, None)
        messages.success(request, f"Теперь в лигах и на арене вы — «{profile.nickname}».")
    else:
        messages.error(request, "Этот ник уже заняли — выберите другой.")
    return redirect(f"{reverse('account_settings')}#nickname")


@login_required
def account_password(request):
    form = PasswordChangeForm(request.user, request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        clear_password_change_requirement(user)
        update_session_auth_hash(request, user)
        messages.success(request, "Пароль изменён.")
        return redirect("account_settings")
    return render(request, "registration/account_password.html", {
        "form": form,
        "hide_nav": request.user.must_change_password,
    })


@login_required
def parent_invite_create(request):
    if request.method != "POST" or not hasattr(request.user, "student_profile"):
        return redirect("account_settings")
    invite = create_parent_invite(request.user.student_profile)
    messages.success(
        request, f"Ссылка для родителя: {request.build_absolute_uri(reverse('register_by_invite', args=[invite.code]))}"
    )
    return redirect("account_settings")


@login_required
def parent_invite_revoke(request, invite_id: int):
    if request.method != "POST" or not hasattr(request.user, "student_profile"):
        return redirect("account_settings")
    try:
        revoke_parent_invite(request.user.student_profile, invite_id)
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    else:
        messages.success(request, "Приглашение отозвано.")
    return redirect("account_settings")

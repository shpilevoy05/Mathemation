"""Open registration contracts and compatibility with invite registration."""

from django.conf import settings
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.economy.models import Wallet
from apps.events.models import Event
from apps.gamification.models import GamificationProfile
from apps.legal.models import ConsentRecord
from apps.showcase.services import demo_payload

from .models import Invite, StudentProfile, User
from .services import create_invite

PASSWORD = "korova-9-luna"


class SignupTests(TestCase):
    def setUp(self):
        cache.clear()

    def tearDown(self):
        cache.clear()

    def payload(self, username="newstudent", **changes):
        payload = {
            "role": User.Role.STUDENT,
            "first_name": "Иван",
            "username": username,
            "email": f"{username}@example.com",
            "password1": PASSWORD,
            "password2": PASSWORD,
            "accept_terms": True,
            "accept_privacy": True,
            "age_declaration": True,
            "website": "",
        }
        payload.update(changes)
        return payload

    def test_student_signup_creates_shared_defaults_consents_and_logs_in(self):
        response = self.client.post(
            reverse("signup"),
            self.payload(),
            REMOTE_ADDR="192.0.2.10",
            HTTP_USER_AGENT="Signup Test/1.0",
        )

        self.assertRedirects(response, reverse("diagnostics"), fetch_redirect_response=False)
        user = User.objects.get(username="newstudent")
        student = user.student_profile
        self.assertEqual(user.first_name, "Иван")
        self.assertEqual(user.role, User.Role.STUDENT)
        self.assertFalse(student.is_showcase)
        self.assertTrue(Wallet.objects.filter(student=student, balance=0).exists())
        self.assertTrue(GamificationProfile.objects.filter(student=student, xp=0).exists())
        self.assertEqual(self.client.session["_auth_user_id"], str(user.pk))
        self.assertTrue(Event.objects.filter(
            student=student, payload__action="account.create"
        ).exists())
        records = ConsentRecord.objects.filter(user=user)
        self.assertEqual(
            set(records.values_list("kind", flat=True)),
            {ConsentRecord.Kind.TERMS, ConsentRecord.Kind.PERSONAL_DATA},
        )
        self.assertTrue(all(row.document_version in settings.LEGAL_DOCUMENT_VERSIONS.values() for row in records))
        self.assertTrue(all(row.ip == "192.0.2.10" for row in records))
        self.assertTrue(all(row.user_agent == "Signup Test/1.0" for row in records))

    def test_invite_and_open_signup_use_the_same_student_defaults(self):
        invite = create_invite(None)
        invite_response = self.client.post(reverse("register"), {
            "code": invite.code,
            "username": "invited",
            "email": "invited@example.com",
            "password1": PASSWORD,
            "password2": PASSWORD,
            "accept_terms": True,
            "accept_privacy": True,
            "age_declaration": True,
        })
        self.assertEqual(invite_response.status_code, 302)
        self.client.logout()
        self.client.post(reverse("signup"), self.payload("openstudent"))

        for username in ("invited", "openstudent"):
            with self.subTest(username=username):
                student = User.objects.get(username=username).student_profile
                self.assertTrue(Wallet.objects.filter(student=student).exists())
                self.assertTrue(GamificationProfile.objects.filter(student=student).exists())
                self.assertFalse(student.is_showcase)
                self.assertTrue(Event.objects.filter(
                    student=student, payload__action="account.create"
                ).exists())

    def test_parent_signup_creates_empty_parent_and_redirects_to_dashboard(self):
        response = self.client.post(reverse("signup"), self.payload(
            "parentone",
            role=User.Role.PARENT,
            email="parent@example.com",
            age_declaration=False,
        ))

        self.assertRedirects(response, reverse("parent_dashboard"), fetch_redirect_response=False)
        parent = User.objects.get(username="parentone").parent_profile
        self.assertFalse(parent.is_showcase)
        self.assertFalse(parent.children.exists())

    def test_username_is_lowered_and_canonical_duplicates_are_rejected(self):
        User.objects.create_user("ivan")
        response = self.client.post(
            reverse("signup"), self.payload("Ivan", email="other@example.com")
        )
        self.assertIn("username", response.context["form"].errors)

    def test_cyrillic_and_full_width_usernames_are_rejected(self):
        for username in ("ivаn", "ｉｖａｎ"):
            with self.subTest(username=username):
                response = self.client.post(
                    reverse("signup"), self.payload(username, email=f"x{len(username)}@example.com")
                )
                self.assertIn("username", response.context["form"].errors)
                self.assertFalse(User.objects.filter(email=f"x{len(username)}@example.com").exists())

    def test_invite_registration_uses_the_same_username_validator(self):
        invite = create_invite(None)
        response = self.client.post(reverse("register"), {
            "code": invite.code,
            "username": "плохой",
            "email": "bad@example.com",
            "password1": PASSWORD,
            "password2": PASSWORD,
            "accept_terms": True,
            "accept_privacy": True,
            "age_declaration": True,
        })
        self.assertIn("username", response.context["form"].errors)
        self.assertIsNone(Invite.objects.get(pk=invite.pk).used_at)

    def test_honeypot_pretends_success_without_creating_account(self):
        response = self.client.post(
            reverse("signup"), self.payload(website="https://spam.example")
        )
        self.assertRedirects(response, reverse("login"), fetch_redirect_response=False)
        self.assertFalse(User.objects.filter(username="newstudent").exists())

    @override_settings(SIGNUP_MAX_SUCCESSES=2, SIGNUP_MAX_FAILURES=20)
    def test_success_limit_is_per_ip(self):
        for index in range(2):
            response = self.client.post(
                reverse("signup"),
                self.payload(f"student{index}"),
                REMOTE_ADDR="192.0.2.20",
            )
            self.assertEqual(response.status_code, 302)
            self.client.logout()

        response = self.client.post(
            reverse("signup"), self.payload("student3"), REMOTE_ADDR="192.0.2.20"
        )
        self.assertContains(response, "слишком много регистраций")
        self.assertFalse(User.objects.filter(username="student3").exists())

    @override_settings(SIGNUP_MAX_SUCCESSES=5, SIGNUP_MAX_FAILURES=2)
    def test_failure_limit_blocks_later_valid_attempt(self):
        for _ in range(2):
            self.client.post(
                reverse("signup"), self.payload(password2="different-password"),
                REMOTE_ADDR="192.0.2.30",
            )
        response = self.client.post(
            reverse("signup"), self.payload("validlater"), REMOTE_ADDR="192.0.2.30"
        )
        self.assertContains(response, "слишком много регистраций")
        self.assertFalse(User.objects.filter(username="validlater").exists())

    def test_safe_next_is_used_and_external_next_is_rejected(self):
        response = self.client.post(
            reverse("signup"), self.payload("safeuser"), QUERY_STRING="next=/demo/"
        )
        self.assertRedirects(response, "/demo/", fetch_redirect_response=False)
        self.client.logout()
        response = self.client.post(
            reverse("signup"),
            self.payload("unsafeuser", email="unsafe@example.com", next="https://evil.example/"),
        )
        self.assertRedirects(response, reverse("diagnostics"), fetch_redirect_response=False)

    @override_settings(OPEN_SIGNUP_ENABLED=False)
    def test_disabled_signup_points_to_invite_and_creates_nothing(self):
        response = self.client.post(reverse("signup"), self.payload())
        self.assertContains(response, "только по приглашению")
        self.assertContains(response, reverse("register"))
        self.assertFalse(User.objects.filter(username="newstudent").exists())

    def test_authenticated_user_is_redirected_home(self):
        self.client.force_login(User.objects.create_user("member"))
        self.assertRedirects(
            self.client.get(reverse("signup")), "/", fetch_redirect_response=False
        )

    def test_landing_and_demo_point_to_open_signup(self):
        self.assertEqual(self.client.get("/").context["signup_url"], reverse("signup"))
        self.assertEqual(demo_payload("parent")["signup_url"], reverse("signup"))

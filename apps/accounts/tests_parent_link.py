"""Linking children to an existing parent account."""

from datetime import timedelta

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import ParentProfile, StudentProfile, User
from .services import create_invite


PASSWORD = "korova-9-luna"


def make_student(username: str) -> StudentProfile:
    user = User.objects.create_user(
        username,
        email=f"{username}@example.com",
        role=User.Role.STUDENT,
    )
    return StudentProfile.objects.create(user=user)


class ParentLinkTests(TestCase):
    def setUp(self):
        cache.clear()
        self.first_child = make_student("link-child-one")
        self.second_child = make_student("link-child-two")

    def tearDown(self):
        cache.clear()

    def signup_parent(self):
        response = self.client.post(reverse("signup"), {
            "role": User.Role.PARENT,
            "first_name": "Родитель",
            "username": "open-parent",
            "email": "open-parent@example.com",
            "password1": PASSWORD,
            "password2": PASSWORD,
            "accept_terms": True,
            "accept_privacy": True,
            "website": "",
        })
        self.assertRedirects(
            response, reverse("parent_dashboard"), fetch_redirect_response=False
        )
        return User.objects.get(username="open-parent").parent_profile

    def invite_for(self, student):
        return create_invite(
            student.user,
            role=User.Role.PARENT,
            for_student=student,
        )

    def test_open_signup_parent_links_child_from_parent_page(self):
        parent = self.signup_parent()
        invite = self.invite_for(self.first_child)

        empty_dashboard = self.client.get(reverse("parent_dashboard"))
        self.assertContains(empty_dashboard, reverse("parent_link"))
        self.assertContains(empty_dashboard, "Настройки → Родители")

        response = self.client.post(reverse("parent_link"), {
            "code": invite.code,
            "parent_child_consent": True,
        })

        self.assertRedirects(
            response, reverse("parent_dashboard"), fetch_redirect_response=False
        )
        self.assertIn(self.first_child, parent.children.all())
        invite.refresh_from_db()
        self.assertEqual(invite.used_by, parent.user)

    def test_consent_is_required_and_invite_is_not_consumed(self):
        parent = self.signup_parent()
        invite = self.invite_for(self.first_child)

        response = self.client.post(reverse("parent_link"), {"code": invite.code})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Обязательное поле")
        self.assertNotIn(self.first_child, parent.children.all())
        invite.refresh_from_db()
        self.assertIsNone(invite.used_at)

    def test_unknown_used_and_expired_codes_are_reported(self):
        parent = self.signup_parent()
        cases = []

        used = self.invite_for(self.first_child)
        used.used_by = parent.user
        used.used_at = timezone.now()
        used.save(update_fields=["used_by", "used_at"])
        cases.append((used.code, "Код приглашения уже использован."))

        expired = self.invite_for(self.second_child)
        expired.expires_at = timezone.now() - timedelta(minutes=1)
        expired.save(update_fields=["expires_at"])
        cases.append((expired.code, "Срок действия кода истёк."))
        cases.append(("НЕИЗВЕСТНЫЙ-КОД", "Код приглашения не найден."))

        for code, expected in cases:
            with self.subTest(code=code):
                response = self.client.post(reverse("parent_link"), {
                    "code": code,
                    "parent_child_consent": True,
                })
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, expected)

    def test_student_and_expert_cannot_open_parent_link(self):
        legacy_student = User.objects.create_user(
            "link-legacy-student", role=User.Role.STUDENT
        )
        ParentProfile.objects.create(user=legacy_student)
        users = [
            self.first_child.user,
            User.objects.create_user("link-expert", role=User.Role.EXPERT),
            legacy_student,
        ]
        for user in users:
            with self.subTest(role=user.role):
                self.client.force_login(user)
                self.assertEqual(self.client.get(reverse("parent_link")).status_code, 403)

    def test_parent_links_second_child_and_dashboard_still_renders(self):
        parent = self.signup_parent()
        parent.children.add(self.first_child)
        invite = self.invite_for(self.second_child)

        dashboard = self.client.get(reverse("parent_dashboard"))
        self.assertContains(dashboard, "Подключить ещё ребёнка")
        response = self.client.post(reverse("parent_link"), {
            "code": invite.code,
            "parent_child_consent": True,
        })

        self.assertRedirects(response, reverse("parent_dashboard"))
        self.assertEqual(parent.children.count(), 2)

    def test_already_linked_child_is_idempotent_and_invite_is_consumed(self):
        parent = self.signup_parent()
        parent.children.add(self.first_child)
        invite = self.invite_for(self.first_child)

        response = self.client.post(reverse("parent_link"), {
            "code": invite.code,
            "parent_child_consent": True,
        })

        self.assertRedirects(
            response, reverse("parent_dashboard"), fetch_redirect_response=False
        )
        self.assertEqual(parent.children.filter(pk=self.first_child.pk).count(), 1)
        invite.refresh_from_db()
        self.assertEqual(invite.used_by, parent.user)


@override_settings(INVITE_MAX_ATTEMPTS=2, INVITE_BLOCK_SECONDS=3600)
class LoggedInParentInviteGuardTests(TestCase):
    def setUp(self):
        cache.clear()
        user = User.objects.create_user("guard-parent", role=User.Role.PARENT)
        ParentProfile.objects.create(user=user)
        self.client.force_login(user)

    def tearDown(self):
        cache.clear()

    def assert_guard_blocks(self, url, payload):
        for _ in range(2):
            response = self.client.post(url, payload, REMOTE_ADDR="192.0.2.44")
            self.assertNotContains(response, "Слишком много попыток ввести код")

        blocked = self.client.post(url, payload, REMOTE_ADDR="192.0.2.44")

        self.assertEqual(blocked.status_code, 200)
        self.assertContains(blocked, "Слишком много попыток ввести код")

    def test_guard_blocks_parent_link_after_failures(self):
        self.assert_guard_blocks(reverse("parent_link"), {
            "code": "НЕВЕРНЫЙ-КОД",
            "parent_child_consent": True,
        })

    def test_guard_blocks_logged_in_invite_link_after_failures(self):
        self.assert_guard_blocks(
            reverse("register_by_invite", args=["НЕВЕРНЫЙ-КОД"]),
            {"parent_child_consent": True},
        )

    def test_logged_in_invite_link_reports_unknown_code(self):
        response = self.client.post(
            reverse("register_by_invite", args=["НЕВЕРНЫЙ-КОД"]),
            {"parent_child_consent": True},
        )

        self.assertContains(response, "Код приглашения не найден.")

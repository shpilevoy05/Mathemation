from django.contrib.auth import get_user_model
from django.core import signing
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import Landing, SignupAttribution
from .services import COOKIE_NAME, COOKIE_SALT


def _signup_payload(username="newstudent"):
    return {
        "role": "student",
        "first_name": "Аня",
        "username": username,
        "email": f"{username}@example.com",
        "password1": "Ochen-Slozhnyi-Parol-42",
        "password2": "Ochen-Slozhnyi-Parol-42",
        "accept_terms": "on",
        "accept_privacy": "on",
        "age_declaration": "on",
        "website": "",
    }


class AttributionCookieTests(TestCase):
    def setUp(self):
        cache.clear()

    def tearDown(self):
        cache.clear()

    def _touch(self):
        raw = self.client.cookies[COOKIE_NAME].value
        return signing.loads(raw, salt=COOKIE_SALT)

    def test_variant_visit_with_utm_is_remembered(self):
        self.client.get(
            reverse("landing_variant", args=["b"]),
            {"utm_source": "yandex", "utm_medium": "cpc", "utm_campaign": "parents-nov", "yclid": "123"},
        )
        touch = self._touch()
        self.assertEqual(touch["landing"], "b")
        self.assertEqual(touch["utm_campaign"], "parents-nov")
        self.assertEqual(touch["yclid"], "123")

    def test_cookie_is_httponly(self):
        self.client.get("/", {"utm_source": "yandex"})
        self.assertTrue(self.client.cookies[COOKIE_NAME]["httponly"])

    def test_direct_return_keeps_the_campaign(self):
        self.client.get(reverse("landing_variant", args=["c"]), {"utm_campaign": "demo-lessons"})
        self.client.get("/")
        touch = self._touch()
        self.assertEqual(touch["landing"], "c")
        self.assertEqual(touch["utm_campaign"], "demo-lessons")

    def test_new_campaign_overwrites_the_previous_one(self):
        self.client.get(reverse("landing_variant", args=["a"]), {"utm_campaign": "first"})
        self.client.get(reverse("landing_variant", args=["b"]), {"utm_campaign": "second"})
        touch = self._touch()
        self.assertEqual((touch["landing"], touch["utm_campaign"]), ("b", "second"))

    def test_cached_page_still_sets_the_cookie(self):
        # Второй гость получает HTML из кеша, но метку источника — свою.
        self.client.get(reverse("landing_variant", args=["a"]))
        other = self.client_class()
        response = other.get(reverse("landing_variant", args=["a"]), {"utm_campaign": "x"})
        self.assertIn(COOKIE_NAME, response.cookies)

    def test_overlong_marks_are_truncated(self):
        self.client.get("/", {"utm_campaign": "x" * 1000})
        self.assertEqual(len(self._touch()["utm_campaign"]), 200)


class SignupAttributionTests(TestCase):
    def setUp(self):
        cache.clear()

    def tearDown(self):
        cache.clear()

    def _signup(self, username="newstudent"):
        response = self.client.post(reverse("signup"), _signup_payload(username))
        self.assertEqual(response.status_code, 302, getattr(response, "context", None) and response.context["form"].errors)
        return get_user_model().objects.get(username=username)

    def test_signup_after_variant_records_landing_and_campaign(self):
        self.client.get(
            reverse("landing_variant", args=["b"]),
            {"utm_source": "yandex", "utm_campaign": "parents-nov", "utm_content": "ad-7", "yclid": "987"},
        )
        user = self._signup()
        attribution = SignupAttribution.objects.get(user=user)
        self.assertEqual(attribution.landing, Landing.B)
        self.assertEqual(attribution.utm_source, "yandex")
        self.assertEqual(attribution.utm_campaign, "parents-nov")
        self.assertEqual(attribution.utm_content, "ad-7")
        self.assertEqual(attribution.yclid, "987")
        self.assertIsNotNone(attribution.first_seen_at)

    def test_signup_without_landing_is_recorded_as_direct(self):
        user = self._signup()
        attribution = SignupAttribution.objects.get(user=user)
        self.assertEqual(attribution.landing, "")
        self.assertEqual(attribution.utm_campaign, "")

    def test_forged_cookie_is_ignored(self):
        self.client.cookies[COOKIE_NAME] = signing.dumps({"landing": "a"}, salt="wrong")
        user = self._signup()
        self.assertEqual(SignupAttribution.objects.get(user=user).landing, "")


@override_settings(METRIKA_COUNTER_ID="12345678")
class MetrikaTests(TestCase):
    def setUp(self):
        cache.clear()

    def tearDown(self):
        cache.clear()

    def test_guest_pages_load_the_counter_with_landing_param(self):
        response = self.client.get(reverse("landing_variant", args=["c"]))
        self.assertContains(response, 'data-counter="12345678"')
        self.assertContains(response, 'data-landing="c"')
        self.assertContains(response, 'id="cookie-note"')
        response = self.client.get("/")
        self.assertContains(response, 'data-landing="main"')

    def test_cabinet_has_no_counter(self):
        user = get_user_model().objects.create_user(username="kid", password="x", role="student")
        self.client.force_login(user)
        response = self.client.get(reverse("legal_privacy"))
        self.assertNotContains(response, "data-counter")

    def test_signup_goal_fires_once_on_the_next_page(self):
        response = self.client.post(reverse("signup"), _signup_payload(), follow=True)
        self.assertContains(response, 'data-goal="signup"')
        self.assertNotContains(response, 'id="cookie-note"')
        again = self.client.get(response.redirect_chain[-1][0])
        self.assertNotContains(again, "data-counter")

    @override_settings(METRIKA_COUNTER_ID="")
    def test_no_counter_without_id(self):
        self.assertNotContains(self.client.get("/"), "data-counter")

    @override_settings(METRIKA_COUNTER_ID="12345<script>")
    def test_non_numeric_id_is_ignored(self):
        self.assertNotContains(self.client.get("/"), "data-counter")

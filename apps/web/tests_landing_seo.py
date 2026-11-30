from datetime import date
from types import SimpleNamespace
from unittest.mock import patch

from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from apps.exams.services import exam_countdown
from apps.showcase.services import showcase_page_cache_key


class ExamCountdownTests(SimpleTestCase):
    def test_russian_phrases_for_whole_months(self):
        profile = SimpleNamespace(year=2027)
        cases = (
            (date(2027, 5, 2), 0, "меньше месяца"),
            (date(2027, 5, 1), 1, "месяц"),
            (date(2027, 4, 1), 2, "два месяца"),
            (date(2027, 1, 1), 5, "пять месяцев"),
            (date(2026, 10, 1), 8, "восемь месяцев"),
            (date(2026, 6, 1), 12, "двенадцать месяцев"),
        )

        for today, months, phrase in cases:
            with self.subTest(months=months):
                self.assertEqual(
                    exam_countdown(today, profile),
                    {"months": months, "phrase": phrase},
                )


class LandingContextTests(TestCase):
    def setUp(self):
        cache.clear()

    def tearDown(self):
        cache.clear()

    @override_settings(PUBLIC_SITE_URL="")
    def test_landing_has_public_urls_and_exam_countdown(self):
        response = self.client.get(reverse("dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["pricing_url"], "/pricing/")
        self.assertEqual(response.context["telegram_url"], "https://t.me/matemationege")
        self.assertEqual(response.context["canonical_url"], "http://testserver/")
        self.assertEqual(
            response.context["og_image_url"],
            "http://testserver/static/img/og-landing.png",
        )
        self.assertEqual(set(response.context["exam_countdown"]), {"months", "phrase"})

    @override_settings(PUBLIC_SITE_URL="https://matemacia.ru")
    def test_landing_uses_configured_public_site_url(self):
        response = self.client.get(reverse("dashboard"), HTTP_HOST="internal")

        self.assertContains(
            response, '<link rel="canonical" href="https://matemacia.ru/">'
        )
        self.assertContains(
            response,
            'property="og:image" content="https://matemacia.ru/static/img/og-landing.png"',
        )

    def test_landing_cache_key_varies_by_day(self):
        with patch("apps.showcase.services.timezone.localdate", return_value=date(2026, 10, 26)):
            first = showcase_page_cache_key("/", version="stable")
        with patch("apps.showcase.services.timezone.localdate", return_value=date(2026, 10, 27)):
            second = showcase_page_cache_key("/", version="stable")

        self.assertNotEqual(first, second)
        self.assertEqual(
            showcase_page_cache_key("/demo/", version="stable"),
            "showcase:page:stable:/demo/",
        )


class SearchDiscoveryTests(TestCase):
    def setUp(self):
        cache.clear()

    def tearDown(self):
        cache.clear()

    @override_settings(PUBLIC_SITE_URL="")
    def test_robots_disallows_private_areas_and_links_sitemap(self):
        response = self.client.get(reverse("robots"))

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response["Content-Type"].startswith("text/plain"))
        for path in ("/admin/", "/api/", "/panel/", "/studio/", "/account/", "/demo/api/"):
            with self.subTest(path=path):
                self.assertContains(response, f"Disallow: {path}")
        self.assertContains(response, "Sitemap: http://testserver/sitemap.xml")

    @override_settings(PUBLIC_SITE_URL="")
    def test_sitemap_lists_all_public_landing_pages(self):
        response = self.client.get(reverse("sitemap"))

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response["Content-Type"].startswith("application/xml"))
        for path in (
            "/",
            "/demo/",
            "/demo/parent/",
            "/pricing/",
            "/legal/privacy/",
            "/legal/terms/",
            "/signup/",
        ):
            with self.subTest(path=path):
                self.assertContains(response, f"<loc>http://testserver{path}</loc>")

    @override_settings(PUBLIC_SITE_URL="https://matemacia.ru")
    def test_search_discovery_uses_configured_public_site_url(self):
        robots = self.client.get(reverse("robots"), HTTP_HOST="internal")
        sitemap = self.client.get(reverse("sitemap"), HTTP_HOST="internal")

        self.assertContains(
            robots, "Sitemap: https://matemacia.ru/sitemap.xml"
        )
        for path in (
            "/",
            "/demo/",
            "/demo/parent/",
            "/pricing/",
            "/legal/privacy/",
            "/legal/terms/",
            "/signup/",
        ):
            with self.subTest(path=path):
                self.assertContains(
                    sitemap, f"<loc>https://matemacia.ru{path}</loc>"
                )


class LandingVariantTests(TestCase):
    """Посадочные A/B/C для рекламных кампаний: открыты всем, но не индексируются."""

    def setUp(self):
        cache.clear()

    def tearDown(self):
        cache.clear()

    @override_settings(DEBUG=False)
    def test_variants_are_public_without_indexing(self):
        for slug in ("a", "b", "c"):
            with self.subTest(slug=slug):
                response = self.client.get(reverse("landing_variant", args=[slug]))
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, 'name="robots" content="noindex, nofollow"')
                self.assertContains(response, "css/landing-av.css")
                # Переключатель — инструмент разработки, рекламный трафик его не видит.
                self.assertNotContains(response, 'class="av-switch"')
                self.assertNotContains(response, "Вариант A")

    @override_settings(DEBUG=True)
    def test_variant_switch_is_shown_in_development(self):
        response = self.client.get(reverse("landing_variant", args=["b"]))
        self.assertContains(response, 'class="av-switch"')

    def test_unknown_variant_is_not_found(self):
        response = self.client.get(reverse("landing_variant", args=["z"]))
        self.assertEqual(response.status_code, 404)

    def test_public_copy_names_a_teacher_not_a_methodist(self):
        pages = ["/", *(reverse("landing_variant", args=[s]) for s in "abc")]
        for path in pages:
            with self.subTest(path=path):
                self.assertNotContains(self.client.get(path), "етодист")
        # A показывает только артефакты продукта, разбор задания есть на остальных.
        for path in ("/", *(reverse("landing_variant", args=[s]) for s in "bc")):
            with self.subTest(path=path):
                self.assertContains(self.client.get(path), "преподавател")
        for name in ("demo_lessons",):
            self.assertNotContains(self.client.get(reverse(name)), "етодист")

    def test_variant_c_promises_the_tricks_of_the_demo(self):
        response = self.client.get(reverse("landing_variant", args=["c"]))
        self.assertContains(response, "Преподаватель разобрал все фишки заданий")
        self.assertContains(response, "img/landing/teacher-task12.webp")

    def test_main_actions_carry_metrika_goals(self):
        for path in ("/", reverse("landing_variant", args=["a"])):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertContains(response, 'data-goal="cta_demo"')
                self.assertContains(response, 'data-goal="cta_signup"')

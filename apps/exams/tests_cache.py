"""Request-local active exam profile caching and invalidation."""
from django.db import connection
from django.http import HttpResponse
from django.test import RequestFactory, TestCase
from django.test.utils import CaptureQueriesContext

from .models import ExamProfile, ExamTask
from .request_cache import ActiveExamProfileCacheMiddleware


class ActiveExamProfileCacheTests(TestCase):
    def setUp(self):
        self.profile = ExamProfile.objects.get(is_active=True)
        self.profile.title = "ЕГЭ"
        self.profile.max_primary_score = 1
        self.profile.primary_to_scaled = [0, 100]
        self.profile.save(
            update_fields=["title", "max_primary_score", "primary_to_scaled"]
        )
        self.profile.tasks.all().delete()
        ExamTask.objects.create(profile=self.profile, number=1)
        self.request = RequestFactory().get("/")

    def test_profile_and_prefetch_are_loaded_once_per_request(self):
        seen = []

        def view(_request):
            seen.extend((ExamProfile.active(), ExamProfile.active()))
            return HttpResponse()

        with CaptureQueriesContext(connection) as queries:
            ActiveExamProfileCacheMiddleware(view)(self.request)

        self.assertEqual(len(queries), 3)
        self.assertIs(seen[0], seen[1])

    def test_related_change_invalidates_cached_profile(self):
        task_counts = []

        def view(_request):
            task_counts.append(len(ExamProfile.active().tasks.all()))
            ExamTask.objects.create(profile=self.profile, number=2)
            task_counts.append(len(ExamProfile.active().tasks.all()))
            return HttpResponse()

        ActiveExamProfileCacheMiddleware(view)(self.request)

        self.assertEqual(task_counts, [1, 2])

    def test_cache_does_not_leak_between_requests(self):
        titles = []

        def view(_request):
            titles.append(ExamProfile.active().title)
            return HttpResponse()

        middleware = ActiveExamProfileCacheMiddleware(view)
        middleware(self.request)
        ExamProfile.objects.filter(pk=self.profile.pk).update(title="Новый ЕГЭ")
        middleware(self.request)

        self.assertEqual(titles, ["ЕГЭ", "Новый ЕГЭ"])

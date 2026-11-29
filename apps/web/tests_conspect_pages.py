from tempfile import TemporaryDirectory

from django.core.files.base import ContentFile
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.content.models import ConspectPage, Lesson, TheoryBlock
from apps.knowledge.tests import make_node, make_student

from .services import knowledge_node_context, lesson_context


class ConspectContextTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls._media = TemporaryDirectory()
        cls._settings = override_settings(MEDIA_ROOT=cls._media.name)
        cls._settings.enable()
        super().setUpClass()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        cls._settings.disable()
        cls._media.cleanup()

    def setUp(self):
        self.student = make_student("conspect-context-student")
        self.node = make_node("conspect-context-node")
        self.later = Lesson.objects.create(
            node=self.node,
            title="Второй урок",
            order=2,
            status=Lesson.Status.PUBLISHED,
            published_at=timezone.now(),
        )
        self.earlier = Lesson.objects.create(
            node=self.node,
            title="Первый урок",
            order=1,
            status=Lesson.Status.PUBLISHED,
            published_at=timezone.now(),
        )
        TheoryBlock.objects.create(
            lesson=self.earlier, title="Старая теория", body="Текст", order=1
        )

    def _page(self, lesson, key, page, order):
        item = ConspectPage(
            lesson=lesson,
            source_key=key,
            source_page=page,
            order=order,
        )
        item.image.save(
            f"{key}-{page}.webp",
            ContentFile(b"RIFF\x04\x00\x00\x00WEBP"),
            save=True,
        )
        return item

    def test_lesson_context_shows_theory_and_orders_pages_by_lesson_then_order(self):
        later = self._page(self.later, "01", 4, 0)
        earlier_second = self._page(self.earlier, "02", 7, 2)
        earlier_first = self._page(self.earlier, "02", 6, 1)

        context = lesson_context(self.student, self.node.id)

        self.assertEqual([block.title for block in context["theory_blocks"]], ["Старая теория"])
        self.assertEqual(
            [page.id for page in context["conspect_pages"]],
            [earlier_first.id, earlier_second.id, later.id],
        )

    def test_knowledge_node_context_keeps_theory_next_to_pages(self):
        context = knowledge_node_context(self.student, self.node.id)
        self.assertEqual([block.title for block in context["theory_blocks"]], ["Старая теория"])
        self.assertEqual(context["conspect_pages"], [])

        page = self._page(self.earlier, "01", 1, 0)
        context = knowledge_node_context(self.student, self.node.id)

        self.assertEqual([block.title for block in context["theory_blocks"]], ["Старая теория"])
        self.assertEqual([item.id for item in context["conspect_pages"]], [page.id])

    def test_draft_pages_do_not_hide_published_theory(self):
        draft = Lesson.objects.create(node=self.node, title="Черновик")
        self._page(draft, "03", 2, 0)

        context = lesson_context(self.student, self.node.id)

        self.assertEqual([block.title for block in context["theory_blocks"]], ["Старая теория"])
        self.assertEqual(context["conspect_pages"], [])

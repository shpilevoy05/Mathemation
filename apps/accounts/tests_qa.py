from io import StringIO

from django.core.management import call_command
from django.test import TestCase

from apps.accounts.models import User
from apps.economy.models import InventoryItem, ShopItem
from apps.economy.services import get_wallet
from apps.gamification.leagues import membership_for
from apps.gamification.models import LEAGUE_ORDER
from apps.knowledge.models import KnowledgeDependency, KnowledgeNode, SkillMastery, TopicCluster
from apps.knowledge.services import node_states


class CreateTestStudentTests(TestCase):
    """Тестовый ученик для команды: всё открыто, повторный запуск ничего не дублирует."""

    def setUp(self):
        cluster = TopicCluster.objects.create(title="Проверочный кластер")
        self.base = KnowledgeNode.objects.create(code="qa-base", title="База", cluster=cluster)
        self.top = KnowledgeNode.objects.create(code="qa-top", title="Верх", cluster=cluster)
        KnowledgeDependency.objects.create(node=self.top, prerequisite=self.base)
        self.avatar = ShopItem.objects.create(title="Аватар", slot=ShopItem.Slot.AVATAR, price_coins=40)
        self.theme = ShopItem.objects.create(title="Тема", slot=ShopItem.Slot.THEME, price_coins=90)
        self.boost = ShopItem.objects.create(title="Ускоритель", slot=ShopItem.Slot.BOOST, price_coins=30)

    def _run(self):
        out = StringIO()
        call_command("create_test_student", "--username", "qa-tester", "--email", "qa@example.com", stdout=out)
        return out.getvalue()

    def test_everything_is_open(self):
        output = self._run()
        user = User.objects.get(username="qa-tester")
        student = user.student_profile
        self.assertIn("пароль:", output)

        states = node_states(student)
        self.assertEqual(states[self.base.id]["state"], "mastered")
        self.assertEqual(states[self.top.id]["state"], "mastered")

        owned = set(InventoryItem.objects.filter(student=student).values_list("item_id", flat=True))
        self.assertTrue({self.avatar.id, self.theme.id} <= owned)
        self.assertNotIn(self.boost.id, owned)  # расходник покупают, а не держат в инвентаре

        self.assertGreaterEqual(get_wallet(student).balance, 100_000)
        member = membership_for(student)
        self.assertIsNotNone(member)
        self.assertEqual(member.cohort.league, LEAGUE_ORDER[-1])
        self.assertTrue(student.gamification_profile.leagues_enabled)

    def test_rerun_is_idempotent_and_keeps_password(self):
        from apps.gamification.models import LeagueMember

        self._run()
        user = User.objects.get(username="qa-tester")
        student = user.student_profile
        password_hash = user.password

        def counts():
            return (
                SkillMastery.objects.filter(student=student).count(),
                InventoryItem.objects.filter(student=student).count(),
                LeagueMember.objects.filter(student=student).count(),
            )

        before = counts()
        output = self._run()
        user.refresh_from_db()
        self.assertEqual(user.password, password_hash)
        self.assertIn("пароль не менялся", output)
        self.assertEqual(counts(), before)
        self.assertEqual(before[2], 1)

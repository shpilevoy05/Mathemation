from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import StudentProfile
from apps.accounts.nicknames import (
    ADJECTIVES,
    FRIEND_CODE_ALPHABET,
    FRIEND_CODE_LENGTH,
    NICKNAME_MAX_LENGTH,
    NOUNS,
    compose,
    nickname_candidates,
    normalize_friend_code,
)

User = get_user_model()


def make_student(username):
    user = User.objects.create_user(username=username, password="x", role=User.Role.STUDENT)
    return StudentProfile.objects.create(user=user)


class NicknameDictionaryTests(TestCase):
    def test_every_combination_fits_and_agrees_in_gender(self):
        for adjective in ADJECTIVES:
            self.assertEqual(len(adjective), 3, adjective)
            for noun in NOUNS:
                name = compose(adjective, noun)
                # С номером при совпадении («… 99») ник всё равно помещается в поле.
                self.assertLessEqual(len(name) + 3, NICKNAME_MAX_LENGTH, name)
        self.assertEqual(compose(ADJECTIVES[0], ("Медиана", 1)), "Упорная Медиана")
        self.assertEqual(compose(ADJECTIVES[0], ("Уравнение", 2)), "Упорное Уравнение")

    def test_dictionary_has_no_duplicates(self):
        self.assertEqual(len({a[0] for a in ADJECTIVES}), len(ADJECTIVES))
        self.assertEqual(len({n[0] for n in NOUNS}), len(NOUNS))

    def test_candidates_are_unique_and_free(self):
        taken = make_student("taken").nickname
        options = nickname_candidates(12)
        self.assertEqual(len(options), len(set(options)))
        self.assertNotIn(taken, options)


class StudentIdentityTests(TestCase):
    def test_new_student_gets_nickname_and_friend_code(self):
        student = make_student("fresh")
        self.assertTrue(student.nickname)
        self.assertEqual(student.public_name, student.nickname)
        self.assertEqual(len(student.friend_code), FRIEND_CODE_LENGTH)
        self.assertTrue(set(student.friend_code) <= set(FRIEND_CODE_ALPHABET))

    def test_friend_code_normalization(self):
        self.assertEqual(normalize_friend_code(" k7m-4pq "), "K7M4PQ")


class NicknameChangeTests(TestCase):
    def setUp(self):
        self.student = make_student("chooser")
        self.client.force_login(self.student.user)

    def test_settings_offer_options_and_accept_one_of_them(self):
        page = self.client.get(reverse("account_settings"))
        options = page.context["nickname_options"]
        self.assertEqual(len(options), 6)
        self.client.post(reverse("account_nickname"), {"nickname": options[2]})
        self.student.refresh_from_db()
        self.assertEqual(self.student.nickname, options[2])

    def test_free_text_is_rejected(self):
        self.client.get(reverse("account_settings"))
        before = self.student.nickname
        self.client.post(reverse("account_nickname"), {"nickname": "Любой текст"})
        self.student.refresh_from_db()
        self.assertEqual(self.student.nickname, before)

    def test_more_options_replaces_the_offer(self):
        first = self.client.get(reverse("account_settings")).context["nickname_options"]
        second = self.client.get(reverse("account_settings") + "?nicknames=more").context["nickname_options"]
        self.assertNotEqual(first, second)
        # Старое предложение больше не принимается.
        stale = next(name for name in first if name not in second)
        self.client.post(reverse("account_nickname"), {"nickname": stale})
        self.student.refresh_from_db()
        self.assertNotEqual(self.student.nickname, stale)


class LeagueShowsNicknameTests(TestCase):
    def test_league_member_title_is_the_nickname(self):
        from apps.gamification.leagues import enable_leagues

        student = make_student("leaguer")
        student.user.first_name, student.user.last_name = "Настоящее", "Имя"
        student.user.save()
        member = enable_leagues(student)
        self.assertEqual(member.title, student.nickname)
        self.assertNotIn("Настоящее", member.title)

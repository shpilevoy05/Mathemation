from html.parser import HTMLParser

from django.test import SimpleTestCase

from apps.social_agent.formatting import to_telegram_html


class _TagBalanceParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.stack = []
        self.valid = True

    def handle_starttag(self, tag, attrs):
        if tag in {"b", "i"}:
            self.stack.append(tag)

    def handle_endtag(self, tag):
        if not self.stack or self.stack.pop() != tag:
            self.valid = False


class TelegramFormattingTests(SimpleTestCase):
    def test_escapes_html_and_renders_supported_markup(self):
        self.assertEqual(
            to_telegram_html("2 < 3 & **важно** и _мягко_"),
            "2 &lt; 3 &amp; <b>важно</b> и <i>мягко</i>",
        )

    def test_underscores_inside_words_and_unpaired_markers_stay_literal(self):
        text = "a_n snake_case **без пары и _тоже"
        self.assertEqual(to_telegram_html(text), text)

    def test_markers_do_not_pair_across_lines(self):
        self.assertEqual(to_telegram_html("**первая\nвторая**"), "**первая\nвторая**")

    def test_overlapping_markup_always_produces_balanced_html(self):
        cases = (
            "**жирный _внутри_**",
            "_курсив **внутри**_",
            "**жирный _пересекается** снаружи_",
            "<tag> & _обычный_",
        )
        for text in cases:
            with self.subTest(text=text):
                parser = _TagBalanceParser()
                parser.feed(to_telegram_html(text))
                parser.close()
                self.assertTrue(parser.valid)
                self.assertEqual(parser.stack, [])

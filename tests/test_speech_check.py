"""聞く確認：版の文字起こしを脚本のセリフと比べ、違う・繰り返し・抜け・話さないはずが話している版を作り直しにする"""
import unittest
from unittest import mock

from motto_studio import measure as ME


def _ver(text):
    return {"measure": {"speech": {"text": text}}} if text is not None else {}


class SpeechCheck(unittest.TestCase):
    def check(self, script, heard):
        lines = [{"text": script}] if script else []
        with mock.patch.object(ME, "_lines_of", return_value=lines):
            return ME.speech_check({}, {}, _ver(heard))

    def test_same_words_pass(self):
        self.assertTrue(self.check("どんなこと、いいわよ、お婆さんの言うことなら。", "どんなこと?いいわよ、おばあさんの言うことなら。")["ok"])
        self.assertTrue(self.check("見ないわ。", "見ないわ")["ok"])

    def test_repeat_is_caught(self):
        r = self.check("うるさい、黙れ、うるさい", "うるさい黙れうるさい黙れうるさい黙れ")
        self.assertFalse(r["ok"])
        self.assertIn("繰り返し", r["reason"])

    def test_missing_and_wrong(self):
        self.assertIn("抜け", self.check("お嬢さん、ちょっとお耳に入れたいことがございます", "お嬢さん")["reason"])
        self.assertIn("違う", self.check("では申しますがね、お嬢さん", "明日の天気は晴れでしょう")["reason"])

    def test_talking_in_silent_beat(self):
        self.assertFalse(self.check("", "こんにちは、今日はいい天気ですね")["ok"])
        self.assertTrue(self.check("", "")["ok"])

    def test_not_measured_does_not_block(self):
        self.assertTrue(self.check("見ないわ。", None)["ok"])

    def test_very_short_line_is_skipped(self):
        self.assertTrue(self.check("喝", "カッツ")["ok"])


if __name__ == "__main__":
    unittest.main()

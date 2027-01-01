"""指示ファイルの読み方、字幕、警告、カットのずれ。動画は作らないので、すぐ終わる。"""
import math
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import helpers
from helpers import compile_text, kinds, marked
from editia_lib import captions as cap
from editia_lib import fonts, instructions, render
from editia_lib.common import FPS, RULES
from editia_lib.plan import excerpt
from editia_lib.vedp import _moving


class ReadLine(unittest.TestCase):
    """条件5: 開始だけ、範囲、全角、「:」や空白を含む文章、崩れた行、空の行。"""

    def check(self, raw, start, end, text, status="ok"):
        line = instructions.read_line(1, raw)
        self.assertEqual((line.start, line.end, line.text, line.status), (start, end, text, status), raw)

    def test_clean_lines(self):
        self.check("0:18 体は青で塗ります", 18, None, "体は青で塗ります")
        self.check("0:36-0:50 最後に、背景を描いて完成です", 36, 50, "最後に、背景を描いて完成です")
        self.check("0:05 時刻: 0:30 まで 待つ", 5, None, "時刻: 0:30 まで 待つ")
        self.check("0:05  A B  C", 5, None, "A B  C")
        self.check("1:02:03 長い動画", 3723, None, "長い動画")
        self.check("0:05.5 途中", 5.5, None, "途中")
        self.check("0:18", 18, None, "")
        self.check("0:18 ", 18, None, "")

    def test_wide_characters(self):
        self.check("０：１８　体は青で塗ります", 18, None, "体は青で塗ります")
        self.check("０：３６〜０：５０　最後です", 36, 50, "最後です")
        self.check("0:36～0:50 最後です", 36, 50, "最後です")
        self.check("0:36ー0:50 最後です", 36, 50, "最後です")

    def test_text_is_never_changed(self):
        self.check("0:05 ＡＢＣ１２３!?〜♪", 5, None, "ＡＢＣ１２３!?〜♪")

    def test_loose_lines_keep_text(self):
        self.check("0:18体は青で塗ります", 18, None, "体は青で塗ります", "loose")
        self.check("0;18 体は青で塗ります", 18, None, "体は青で塗ります", "loose")
        self.check("0.18 体は青で塗ります", 18, None, "体は青で塗ります", "loose")
        self.check("1分5秒 塗ります", 65, None, "塗ります", "loose")
        self.check("0:36 - 0:50 塗ります", 36, 50, "塗ります", "loose")
        self.check("0:18から0:20 塗ります", 18, 20, "塗ります", "loose")

    def test_no_time(self):
        self.check("体は青で塗ります", None, None, "体は青で塗ります", "untimed")
        self.check("0.5倍で見せます", None, None, "0.5倍で見せます", "untimed")
        self.check("3番目の色です", None, None, "3番目の色です", "untimed")


class ReadFile(unittest.TestCase):
    def test_template_reads_back_clean(self):
        text = helpers.drafted("0:00 頭に寄る", "0:18 体に寄る", "0:36 全体", sound=["消す"])
        parsed = instructions.parse(text)
        self.assertEqual(parsed.strays, [])
        self.assertEqual([(c.start, c.text) for c in parsed.captions], [(0, ""), (18, ""), (36, "")])
        self.assertEqual([v.text for v in parsed.views], ["頭に寄る", "体に寄る", "全体"])
        self.assertEqual([s.text for s in parsed.sound], ["消す"])
        self.assertEqual([b.text for b in parsed.bgm], ["なし"])
        self.assertNotIn("#", text)

    def test_headings_keep_their_order(self):
        """見出しを後から足しても、順番は決まったとおり。ほかの行は1文字も変わらない。"""
        whole = helpers.drafted("0:00 全体", sound=["残す"], voice=["0:01-0:03 声です"])
        for name, heading in instructions.NAMES.items():
            lines = whole.split("\n\n")
            without = "\n\n".join(part for part in lines if not part.startswith(f"【{heading}】"))
            self.assertNotEqual(without, whole, heading)
            body = [l.raw for l in getattr(instructions.parse(whole), name)]
            self.assertEqual(instructions.replace_section(without, name, body).rstrip(), whole.rstrip(), heading)

    def test_times_follow_a_new_length(self):
        """長さや、最初にカットする所を変えたら、書いてある時刻が全部、新しい時刻になる。"""
        text = helpers.drafted("0:00 全体", "0:18 体に寄る").replace("0:18 \n", "0:18 体は青\n").replace("0:36 \n", "0:36-0:40 背景\n")
        text = instructions.replace_section(text, "cuts", ["0:02-0:08", "0:30-0:33 ここ"])
        text = instructions.replace_section(text, "voice", ["0:01-0:03 はじめ", "0:09-0:12 まんなか", "0:14-0:16 あと", "0:57-0:58 おわり"])
        # 最初の10秒をカットして、最後も5秒カットする
        made, report = instructions.move_times(text, lambda t: t - 10, 43.5)
        parsed = instructions.parse(made)
        self.assertEqual([(c.start, c.end, c.text) for c in parsed.captions], [(0, None, ""), (8, None, "体は青"), (26, 30, "背景")])
        self.assertEqual([(v.start, v.end, v.text) for v in parsed.voice], [(0, 2, "まんなか"), (4, 6, "あと")])
        self.assertEqual([(v.start, v.text) for v in parsed.views], [(0, "全体"), (8, "体に寄る")])
        self.assertEqual([(c.start, c.end, c.text) for c in parsed.cuts], [(20, 23, "ここ")])
        self.assertEqual([(m.start, m.end) for m in parsed.memo], [(0, 8), (8, 26), (26, 43.5)])
        self.assertEqual(len(report), 2, report)
        self.assertTrue(any("はじめ" in r and "おわり" in r for r in report) and any("0:02-0:08" in r for r in report), report)
        # カットした所にあった、使う人の字幕は消さない
        made, report = instructions.move_times(text, lambda t: t - 30, 28.5)
        self.assertIn("0:00 体は青", made)
        self.assertTrue(any("0:00 に寄せた字幕: 「0:18 体は青」" in r for r in report), report)

    def test_no_sound_heading_without_audio(self):
        self.assertNotIn("元の音", helpers.drafted("0:00 全体"))

    def test_other_line_endings_and_headings(self):
        text = "［字幕］\r\n0:05 あ\r\n\r\n【 見せ方 】\r\n0:00 全体\r\n【ＢＧＭ】\r\nsong.mp3\r\n"
        parsed = instructions.parse(text)
        self.assertEqual([c.text for c in parsed.captions], ["あ"])
        self.assertEqual([b.text for b in parsed.bgm], ["song.mp3"])

    def test_replace_views_keeps_everything_else(self):
        text = helpers.drafted("0:00 頭に寄る").replace("0:18 \n", "0:18 体は青で塗ります\n")
        changed = instructions.replace_section(text, "views", ["0:00 全体", "0:18 並べる"])
        self.assertIn("0:18 体は青で塗ります", changed)
        self.assertIn("0:18 並べる", changed)
        self.assertNotIn("頭に寄る\n", changed.split("【見せ方】")[1])
        before = text.split("【見せ方】")[0], text.split("【カット】")[1]
        self.assertEqual((changed.split("【見せ方】")[0], changed.split("【カット】")[1]), before)

    def test_every_written_line_is_used_or_reported(self):
        """どんな行を書いても、字幕になるか、問題として伝わる。黙って消えない。"""
        lines = ["0:01 ふつう", "0;07 くずれた", "0:14あきなし", "じこくなし", "9:99 おかしなじこく", "0:20〜0:25 はんい",
                 "２：００　ながさをこえる", "0:30-0:28 ぎゃく", "# きごう", "・ 0:40 てんつき"]
        for line in lines:
            with self.subTest(line):
                result = compile_text(line)
                words = line.split()[-1]
                shown = result.plan and any(words in c["text"] for c in result.plan["captions"])
                told = any(words in i.message or any(words in o.text for o in i.options) for i in result.issues)
                self.assertTrue(shown or told, f"{line}: {[i.message for i in result.issues]}")

    def test_lines_outside_headings_are_reported(self):
        for head, extra in (("0:05 まえにかいた\n", ""), ("", "\n【メモ】\n0:05 しらないみだし\n")):
            result = compile_text("", head=head, extra=extra)
            self.assertIn("stray", kinds(result))

    def test_text_in_memo_is_reported(self):
        self.assertIn("memo", kinds(compile_text("", head="【場面メモ】\n0:00-0:18 からだはあおでぬります\n")))
        self.assertEqual([], kinds(compile_text("", head="【場面メモ】\n0:00-0:18 頭を描いている\n")))


class ReadingTime(unittest.TestCase):
    def test_example_in_the_rules(self):
        self.assertEqual(cap.count_mora("まずはあたまからかきます"), 12)
        self.assertEqual(cap.seconds_to_read(12), 2.5)
        self.assertEqual(cap.seconds_to_read(3), 2)

    def test_small_letters_and_marks(self):
        self.assertEqual(cap.count_mora("きゃっと、しゅーる!"), 6)
        self.assertIsNone(cap.count_mora("漢字"))

    def test_words_must_match_the_text(self):
        good = {"体は青です": {"reading": "からだはあおです", "phrases": ["体は", "青です"]}}
        self.assertEqual(cap.words_for("体は青です", good)["problem"], "")
        for bad in ({"reading": "からだはあおです", "phrases": ["体は", "赤です"]},
                    {"reading": "体はあおです", "phrases": ["体は", "青です"]},
                    {"reading": "あ", "phrases": ["体は", "青です"]},
                    {"reading": "からだはあおです", "phrases": []}, {}):
            self.assertTrue(cap.words_for("体は青です", {"体は青です": bad})["problem"], bad)


class Lines(unittest.TestCase):
    """条件9: 2行まで、フレーズの途中で改行しない、はみ出さない、文字を小さくしない。"""

    def layout(self, text, orientation="portrait", side=False):
        plain, entry = marked(text)
        area = cap.caption_area(orientation, "bottom", cap.side_layout(orientation, 1080, 1440) if side else None)
        return plain, entry["phrases"], area, cap.break_lines(entry["phrases"], helpers.font(), area)

    def test_breaks_only_between_phrases(self):
        plain, phrases, area, lines = self.layout("体は|青で|塗って、|形を|はっきり|させます")
        self.assertEqual("".join(lines), plain)
        self.assertEqual(lines, ["体は青で塗って、", "形をはっきりさせます"])
        for line in lines:
            self.assertLessEqual(helpers.font().width(line, area["size"]) + area["outline"] * 2, area["max_width"])

    def test_too_long_is_not_squeezed(self):
        text = "ここからは|背景の|空と|草原を|時間を|かけて|少しずつ|丁寧に|塗り|重ねて|いきます"
        self.assertIsNone(self.layout(text)[3])
        plain, phrases, area, _ = self.layout(text)
        groups = cap.split_phrases(phrases, helpers.font(), area)
        self.assertEqual("".join("".join(g) for g in groups), plain)

    def test_captions_stay_inside_and_off_the_overview(self):
        for orientation, size in (("portrait", (1080, 1440)), ("portrait", (1920, 1080)), ("landscape", (1080, 1440)), ("landscape", (1920, 1080))):
            canvas = RULES["canvas"][orientation]
            for position in ("bottom", "top"):
                side = cap.side_layout(orientation, *size)
                area = cap.caption_area(orientation, position, side)
                half = area["size"] * RULES["caption"]["line_height"]
                middle = cap.block_middle(area, 2)
                box = [area["center"] - area["max_width"] / 2, middle - half, area["center"] + area["max_width"] / 2, middle + half]
                self.assertTrue(0 < box[0] and box[2] < canvas[0] and 0 < box[1] and box[3] < canvas[1])
                panel = side["panel"]
                apart = box[2] <= panel[0] or box[0] >= panel[2] or box[3] <= panel[1] or box[1] >= panel[3]
                self.assertTrue(apart, f"{orientation} {position}: 字幕 {box} と全体図 {panel} が重なる")


class Warnings(unittest.TestCase):
    """条件6: 警告が正しく出る。問題がなければ出ない。"""

    def test_nothing_wrong_nothing_said(self):
        result = compile_text("0:00 まずは|頭から|描きます\n0:18 体は|青で|塗ります\n0:36-0:50 最後に、|背景を|描いて|完成です\n0:40", views="0:00 頭に寄る\n0:18 体に寄る\n0:36 全体")
        self.assertEqual((kinds(result), result.notes), ([], []))
        self.assertEqual([c["text"] for c in result.plan["captions"]], ["まずは頭から描きます", "体は青で塗ります", "最後に、背景を描いて完成です"])

    def test_caption_runs_into_the_next(self):
        result = compile_text("0:05 ここから|ゆっくり|からだを|ぬっていきます\n0:06 つぎは|あしです")
        self.assertEqual(kinds(result), ["crowded"])
        self.assertIn("おすすめ", result.issues[0].options[0].text)
        self.assertGreaterEqual(len(result.issues[0].options), 2)

    def test_small_overlap_is_delayed_and_told(self):
        result = compile_text("0:05 まずは|頭から|描きます\n0:07 つぎは|あしです")
        self.assertEqual(kinds(result), [])
        self.assertEqual(len(result.notes), 1)
        self.assertIn("遅らせました", result.notes[0])
        first, second = result.plan["captions"]
        self.assertLessEqual(first["to"], second["from"])
        self.assertLessEqual(second["from"] - 7 * FPS, FPS)

    def test_range_is_never_moved(self):
        result = compile_text("0:05 まずは|頭から|描きます\n0:07-0:10 つぎは|あしです")
        self.assertEqual(kinds(result), ["crowded"])
        captions = result.plan["captions"]
        self.assertEqual((captions[1]["from"], captions[1]["to"]), (7 * FPS, 10 * FPS))

    def test_range_too_short(self):
        result = compile_text("0:05-0:06 ここから|ゆっくり|からだを|ぬっていきます")
        self.assertEqual(kinds(result), ["range"])
        self.assertIn("1秒", result.issues[0].message)

    def test_too_long_for_two_lines(self):
        result = compile_text("0:05 ここからは|背景の|空と|草原を|時間を|かけて|少しずつ|丁寧に|塗り|重ねて|いきます")
        self.assertEqual(kinds(result), ["long"])
        self.assertFalse(any(o.accept for o in result.issues[0].options), "はみ出しは「このまま」を選べない")
        self.assertIsNotNone(result.issues[0].options[0].edit)

    def test_time_problems(self):
        self.assertEqual(kinds(compile_text("2:30 おわりのあと")), ["clock"])
        self.assertEqual(kinds(compile_text("0:30-0:20 ぎゃくです")), ["clock"])
        self.assertEqual(kinds(compile_text("0:30 あとです\n0:10 さきです")), ["order"])
        self.assertEqual(kinds(compile_text("0:57.5 おわりに|とても|ちかい|じまくです")), ["ending"])
        self.assertEqual(kinds(compile_text("ここに|時刻が|ない")), ["untimed"])
        self.assertEqual(kinds(compile_text("0;18 くずれた|ぎょうです")), ["read"])

    def test_untimed_caption_is_offered_the_scene_start(self):
        issue = compile_text("0:00 頭を|描きます\n体は|青で|塗ります").issues[0]
        self.assertIn("0:18", issue.options[0].text)
        self.assertIn("体を塗っている", issue.options[0].text)

    def test_keep_as_is_is_remembered(self):
        captions = "0:05-0:06 ここから|ゆっくり|からだを|ぬっていきます"
        issue = compile_text(captions).issues[0]
        result = compile_text(captions, accepted=[issue.id])
        self.assertEqual(kinds(result), [])
        self.assertEqual((result.plan["captions"][0]["from"], result.plan["captions"][0]["to"]), (150, 180))

    def test_suggested_fixes_solve_the_problem(self):
        """おすすめの直し方を選んだら、その問題がなくなる。"""
        cases = ["0:05-0:06 ここから|ゆっくり|からだを|ぬっていきます", "2:30 おわりのあと", "0:30-0:20 ぎゃくです",
                 "0:57.5 おわりに|とても|ちかい|じまくです", "0;18 くずれた|ぎょうです",
                 "0:05 ここからは|背景の|空と|草原を|時間を|かけて|少しずつ|丁寧に|塗り|重ねて|いきます"]
        for captions in cases:
            with self.subTest(captions):
                issue = compile_text(captions).issues[0]
                text = "【字幕】\n" + captions
                fixed = instructions.replace_lines(text, issue.options[0].edit).split("\n", 1)[1]
                # 直した行にも、元と同じ言葉の切れ目を付ける
                for phrase in captions.split(" ", 1)[1].split("|"):
                    fixed = fixed.replace(phrase, phrase + "|", 1)
                fixed = "\n".join(line.rstrip("|") for line in fixed.splitlines())
                self.assertEqual(kinds(compile_text(fixed)), [])

    def test_views(self):
        self.assertEqual(kinds(compile_text(views="0:00 しっぽに寄る")), ["place"])
        self.assertEqual(kinds(compile_text(views="0:00 ぐるぐるまわす")), ["view"])
        self.assertEqual(kinds(compile_text(views="5:00 全体")), ["view"])
        for word, mode in (("全体", "A"), ("A", "A"), ("頭に寄る", "B"), ("頭を大きく", "B"), ("頭と全体を並べる", "C"), ("並べる", "C"), ("拡大と全体を並べる", "C"), ("C", "C")):
            result = compile_text(views=f"0:00 {word}")
            self.assertEqual((kinds(result), result.plan["shots"][0]["mode"]), ([], mode), word)

    def test_sound(self):
        self.assertEqual(kinds(compile_text(sound="残す", audio=True)), [])
        self.assertEqual(kinds(compile_text(sound="残す", audio=True, fast=True)), ["sound"])
        self.assertEqual(kinds(compile_text(sound="残す")), ["sound"])
        self.assertTrue(compile_text(sound="残す", audio=True).plan["sound"]["original"])
        self.assertFalse(compile_text(sound="消す", audio=True).plan["sound"]["original"])
        self.assertFalse(compile_text(sound="残さない", audio=True).plan["sound"]["original"])
        self.assertEqual(kinds(compile_text(bgm="ない曲.mp3")), ["bgm"])


class Cuts(unittest.TestCase):
    """条件7: 途中をカットしたとき、字幕と見せ方が正しくずれる。"""

    def test_captions_and_views_move(self):
        result = compile_text("0:05 まえです\n0:36 あとです\n0:45-0:50 はんいです", views="0:00 全体\n0:36 頭に寄る", cuts="0:25-0:30")
        self.assertEqual(kinds(result), [])
        plan = result.plan
        self.assertEqual([c["from"] / FPS for c in plan["captions"]], [5, 31, 40])
        self.assertEqual(plan["captions"][2]["to"] / FPS, 45)
        self.assertEqual(plan["moves"][0]["from"] / FPS, 31)
        self.assertEqual(plan["total"] / FPS, 53.5)
        self.assertEqual([(s["src"], s["frames"]) for s in plan["segments"]], [(0, 750), (30, 855)])

    def test_two_cuts_and_overlap(self):
        result = compile_text("0:40 あとです", cuts="0:10-0:15\n0:14-0:20\n0:30-0:35")
        self.assertEqual(result.plan["captions"][0]["from"] / FPS, 25)
        self.assertEqual(result.plan["total"] / FPS, 43.5)

    def test_caption_in_a_cut_is_reported(self):
        result = compile_text("0:26 きられるばしょ|です", cuts="0:25-0:30")
        self.assertEqual(kinds(result), ["cutcap"])
        self.assertIn("0:30", result.issues[0].options[0].text)

    def test_cut_that_makes_captions_collide(self):
        captions = "0:24 ここから|ゆっくり|からだを|ぬっていきます\n0:30 つぎは|あしです"
        self.assertEqual(kinds(compile_text(captions)), [])
        self.assertEqual(kinds(compile_text(captions, cuts="0:25-0:30")), ["crowded"])

    def test_broken_cuts(self):
        self.assertEqual(kinds(compile_text(cuts="0:25")), ["cut"])
        self.assertEqual(kinds(compile_text(cuts="0:30-0:25")), ["cut"])
        self.assertEqual(kinds(compile_text(cuts="0:50-1:30")), ["cut"])
        self.assertEqual(kinds(compile_text(cuts="なし")), [])


class Views(unittest.TestCase):
    """見せ方の決まり: ゆっくり動く、ぼやけるほど拡大しない、最後は全体。"""

    def test_ending_shows_the_whole_picture(self):
        for views in ("0:00 頭に寄る", "0:00 頭と全体を並べる", "0:00 全体\n0:57 頭に寄る"):
            for orientation in ("portrait", "landscape"):
                plan = compile_text(views=views, orientation=orientation).plan
                last = plan["moves"][-1] if plan["moves"] else {"to": 0, "view": plan["first_view"]}
                fit = min(plan["canvas"][0] / 1080, plan["canvas"][1] / 1440)
                self.assertAlmostEqual(last["view"]["scale"], fit)
                self.assertGreaterEqual(plan["total"] - last["to"], 2 * FPS)
                self.assertTrue(all(p["to"] <= plan["total"] - 2 * FPS for p in plan["panels"]))

    def test_never_enlarged_until_blurry(self):
        for size in ((640, 480), (1080, 1440), (3840, 2160)):
            state = helpers.make_state()
            state["recording"].update(width=size[0], height=size[1])
            for mode in "BC":
                for orientation in ("portrait", "landscape"):
                    from editia_lib import view
                    made = view.compute(mode, [45, 45, 50, 50], orientation, *size, "bottom")
                    fit = view.fit_scale(orientation, *size)
                    self.assertLessEqual(made["scale"], max(fit, RULES["view"]["max_enlarge"], 0) + 1e-6 if mode == "B" else 99)

    def test_zoom_really_enlarges(self):
        plan = compile_text(views="0:00 全体\n0:10 頭に寄る\n0:20 体に寄る").plan
        fit = plan["first_view"]["scale"]
        self.assertTrue(all(m["view"]["scale"] / fit > 1.25 for m in plan["moves"][:2]), plan["moves"])
        self.assertTrue(all(m["to"] - m["from"] >= FPS for m in plan["moves"]))

    def test_same_motion_in_vedp(self):
        """.vedp のキーフレームと、書き出しの動きの式が、同じ位置になる。"""
        plan = compile_text(views="0:00 頭に寄る\n0:18 体に寄る\n0:36 全体", cuts="0:18.5-0:20").plan

        def direct(axis, frame):
            value = plan["first_view"][axis]
            for move in plan["moves"]:
                step = min(1, max(0, (frame - move["from"]) / (move["to"] - move["from"])))
                value += (move["view"][axis] - value) * (1 - math.cos(math.pi * step)) / 2
            return value

        for part in plan["segments"]:
            for axis in ("x", "y", "scale"):
                made = _moving(plan, axis, part["at"], part["frames"])
                for frame in range(part["at"], part["at"] + part["frames"], 7):
                    t = frame - part["at"]
                    if isinstance(made, dict):
                        keys = made["keys"]
                        after = next((i for i, k in enumerate(keys) if k["t"] > t), len(keys))
                        if after == 0:
                            value = keys[0]["v"]
                        elif after == len(keys):
                            value = keys[-1]["v"]
                        else:
                            a, b = keys[after - 1], keys[after]
                            step = (t - a["t"]) / (b["t"] - a["t"])
                            if a.get("ease"):
                                step = (1 - math.cos(math.pi * step)) / 2
                            value = a["v"] + (b["v"] - a["v"]) * step
                    else:
                        value = made
                    wanted = direct(axis, frame) * (100 if axis == "scale" else 1)
                    self.assertAlmostEqual(value, wanted, delta=0.3, msg=f"{axis} {frame}")


class Samples(unittest.TestCase):
    """完成動画の途中だけを作る短い見本が、同じ所の完成動画と、どのコマも同じになる。"""

    def frames(self, plan: dict) -> list:
        """コマごとの、録画の時刻、映す場所と大きさ、並べる全体図、字幕。"""
        clock = {"clip": lambda value, low, high: max(low, min(high, value)), "cos": math.cos, "PI": math.pi}
        tracks = [compile(render._track(plan["first_view"][axis], [(m["from"], m["to"], m["view"][axis]) for m in plan["moves"]], "(n)"), axis, "eval")
                  for axis in ("x", "y", "scale")]
        out = []
        for part in plan["segments"]:
            self.assertEqual(part["at"], len(out), "すき間も重なりもない")
            self.assertGreaterEqual(part["frames"], 1)
            for step in range(part["frames"] + part["hold"]):
                number = len(out)
                out.append(([part["src"] + min(step, part["frames"] - 1) / plan["fps"], *(eval(t, {**clock, "n": number}) for t in tracks)],
                            any(p["from"] <= number < p["to"] for p in plan["panels"]),
                            [c["lines"] for c in plan["captions"] if c["from"] <= number < c["to"]]))
        self.assertEqual(len(out), plan["total"])
        return out

    def test_same_as_the_final_video(self):
        plan = compile_text("0:02 まえです\n0:16 なかです\n0:31 あとです", cuts="0:05-0:08\n0:22-0:24", hold=1.5,
                            views="0:00 頭に寄る\n0:10 体と全体を並べる\n0:20 全体\n0:30 体に寄る").plan
        whole = self.frames(plan)
        self.assertTrue(len(plan["moves"]) >= 4 and plan["panels"] and plan["segments"][-1]["hold"])
        for start in list(range(0, plan["total"] - 30, 83)) + [plan["total"] - 31]:
            for length in (30, 200, plan["total"]):
                end = min(plan["total"], start + length)
                part = excerpt(plan, start, end)
                for number, (made, wanted) in enumerate(zip(self.frames(part), whole[start:end])):
                    self.assertEqual(made[1:], wanted[1:], (start, end, number))
                    for a, b in zip(made[0], wanted[0]):
                        self.assertAlmostEqual(a, b, delta=0.001, msg=f"{start}-{end} の {number}")
                # ffmpeg に渡せない、0より小さいコマ番号を作らない
                self.assertTrue(all(p["from"] >= 0 and p["to"] >= p["fade_out"] >= 0 for p in part["panels"]))
                self.assertTrue(all(0 <= c["from"] < c["to"] <= part["total"] for c in part["captions"]))


class CaptionFont(unittest.TestCase):
    """字幕の文字を、3つの書体か、フォントの名前で選べる。"""

    def pick(self, body, **changes):
        return compile_text("0:01 頭を|描きます", extra=body, **changes)

    def test_ways_to_say_a_style(self):
        for text, style in {"ゴシック体": fonts.GOTHIC, "ゴシック": fonts.GOTHIC, "明朝体": fonts.MINCHO, "明朝体にして": fonts.MINCHO,
                            "丸ゴシック体": fonts.ROUND, "「丸ゴシック」": fonts.ROUND, "まるもじ": fonts.ROUND,
                            "BIZ UDゴシック": None, "ヒラギノ明朝 ProN": None}.items():
            self.assertEqual(fonts.style_of(text), style, text)

    def test_default_is_gothic(self):
        # 見出しがなくても、何も書いていなくても、ゴシック体になる
        for body in ("", "\n【字幕のフォント】\n", "\n【字幕のフォント】\nゴシック体\n"):
            result = self.pick(body)
            self.assertEqual((kinds(result), result.font.path), ([], helpers.font().path))
        made = instructions.parse(helpers.drafted("0:00 全体"))
        self.assertEqual(([l.text for l in made.font], made.strays), (["ゴシック体"], []))

    @unittest.skipUnless(fonts.find_style(fonts.MINCHO), "明朝体がない")
    def test_mincho_by_style_and_by_name(self):
        wanted = fonts.find_style(fonts.MINCHO)
        for body in ("\n【字幕のフォント】\n明朝体\n", "\n【フォント】明朝\n", f"\n【字幕のフォント】\n{wanted.family}\n"):
            result = self.pick(body)
            self.assertEqual((kinds(result), result.font.family), ([], wanted.family), body)
        self.assertIn("serif", fonts.browser_font_list(wanted).split(", "))

    def test_unknown_font_is_asked_not_ignored(self):
        for body in ("\n【字幕のフォント】\nどこにもないフォント名\n", "\n【字幕のフォント】どこにもないフォント名\n"):
            result = self.pick(body)
            self.assertEqual(kinds(result), ["font"])
            issue = result.issues[0]
            self.assertIn("どこにもないフォント名", issue.message)
            text = "【字幕】" + body
            fixed = instructions.parse(instructions.replace_lines(text, {text.count("\n", 0, text.index("どこ")) + 1: issue.options[0].edit[issue.no]}))
            self.assertEqual(([l.text for l in fixed.font], fixed.strays), (["ゴシック体"], []))

    def test_missing_style_is_asked(self):
        with mock.patch.object(fonts, "find_style", lambda style: helpers.font() if style == fonts.GOTHIC else None):
            result = self.pick("\n【字幕のフォント】\n丸ゴシック体\n")
        self.assertEqual(kinds(result), ["font"])
        self.assertIn("ゴシック体にする(おすすめ)", result.issues[0].options[0].text)

    def test_one_face_of_a_collection(self):
        faces = next(((p, f) for _, p in fonts._font_files() for f in fonts._faces(p) if f[0] > 0 and fonts._open(p, f[0])), None)
        if not faces:
            self.skipTest("何書体か入ったフォントがない")
        font = fonts._open(faces[0], faces[1][0])
        with tempfile.TemporaryDirectory() as folder:
            alone = fonts.Font(Path(folder) / font.copy_to(Path(folder), "one"), None)
            self.assertEqual((alone.family, alone.width("描きます", 60)), (font.family, font.width("描きます", 60)))


if __name__ == "__main__":
    unittest.main()

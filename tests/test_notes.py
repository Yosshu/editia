"""2つの木(動画の種類、編集の技術)のメモと、それを読むプログラムを調べる。"""
import re
import shutil
import sys
import unittest
from pathlib import Path

import helpers
from helpers import REPO, SKILL, Sandbox, ffmpeg, run
from editia_lib import notes
from editia_lib.common import EditiaError, read_json

sys.path.insert(0, str(REPO / "tools"))
import check_notes  # noqa: E402

KINDS, CARDS = notes.load()
# 足し方の文書に載せた見本。そのまま足せることも確かめる
SAMPLES = re.findall(r"```markdown\n(.*?)```", (REPO / "docs" / "notes.md").read_text(encoding="utf-8"), re.S)


def copy_skill(folder: Path) -> Path:
    """skill のフォルダだけを、別の場所に写す。"""
    return Path(shutil.copytree(SKILL, folder / "editia", ignore=shutil.ignore_patterns("__pycache__")))


def everything(folder: Path) -> dict:
    """その木から、AIが受け取る文章の全部。種類のメモは、下の種類の一覧を除く(足せば、そこにだけ1行増える)。"""
    kinds, cards = notes.load(folder)
    out = {f"kinds {n.id}": "\n".join(notes.kind_sheet(kinds, cards, n)).split("\n\nもっと細かい種類")[0] for n in kinds.notes.values()}
    out.update({f"order {n.id}": notes.fill(kinds, cards, n) for n in kinds.notes.values()})
    out.update({f"techniques {n.id}": notes.card_sheet(cards, n, folder) for n in cards.notes.values() if "できるか" in n.head})
    return out


class TreeCase(unittest.TestCase):
    """メモを足したり壊したりするので、写しの中で調べる。"""

    def setUp(self):
        self.box = Sandbox()
        self.addCleanup(self.box.close)
        self.skill = copy_skill(self.box.path)

    def write(self, path: str, text: str) -> Path:
        target = self.skill / path
        target.write_text(text, encoding="utf-8")
        return target

    def change(self, path: str, old: str, new: str) -> None:
        text = (self.skill / path).read_text(encoding="utf-8")
        self.assertEqual(text.count(old), 1, f"{path} に「{old}」が1つだけあるはず")
        self.write(path, text.replace(old, new))

    def check(self) -> list:
        return check_notes.Checker(self.skill).run()


class Notes(TreeCase):
    def test_current_notes_follow_the_rules(self):
        self.assertEqual(check_notes.Checker(SKILL).run(), [])

    def test_adding_or_removing_a_note_changes_nothing_else(self):
        before = everything(self.skill)
        kind, card = SAMPLES
        self.write("kinds/tree-house.md", kind)
        # 見本のカードは、今あるものの写しなので、別の名前で足す
        self.write("techniques/picture-in-picture.md", card.replace("場面ごとの速さ", "別の映像を重ねる").replace("親: speed", "親: frame"))
        self.assertEqual(self.check(), [], "足し方の文書の見本が、決まりに合っていない")
        after = everything(self.skill)
        self.assertEqual({k: after[k] for k in before}, before)
        self.assertEqual(set(after) - set(before), {"kinds tree-house", "order tree-house", "techniques picture-in-picture"})
        # 足した種類は、上の種類から受け継ぎ、違う所だけが変わる
        rows, above = after["order tree-house"]["rows"], after["order making"]["rows"]
        self.assertEqual([k for k in above if rows[k]["value"] != above[k]["value"]], ["長さ"])
        script = self.skill / "scripts" / "editia.py"
        self.assertIn("tree-house  ツリーハウス作り: ", run("kinds", script=script))
        self.assertIn("tree-house  ツリーハウス作り: ", run("kinds", "making", script=script))
        self.assertIn("picture-in-picture  別の映像を重ねる: 場面ごとに、速さを変える[まだできない]", run("techniques", script=script))
        for path in ("kinds/tree-house.md", "techniques/picture-in-picture.md"):
            (self.skill / path).unlink()
        self.assertEqual(everything(self.skill), before)

    def test_removing_a_middle_note_joins_the_rest_to_the_top(self):
        self.write("kinds/tree-house.md", SAMPLES[0])
        (self.skill / "kinds" / "making.md").unlink()
        kinds, _ = notes.load(self.skill)
        self.assertEqual([n.id for n in kinds.line(kinds.find("tree-house"))], ["any", "tree-house"])
        self.assertTrue(any("親「making」のメモがない" in line for line in self.check()))

    def test_unknown_kind(self):
        with self.assertRaises(EditiaError) as said:
            notes.need_kind(KINDS, "旅行")
        self.assertIn("まだ調べていません", str(said.exception))
        self.assertIn("まだ調べていない", "\n".join(notes.kind_sheet(KINDS, CARDS, KINDS.top())))
        rows = notes.fill(KINDS, CARDS, KINDS.top())["rows"]
        # 知らない種類では、頼まれた所だけを変える。聞くのは、何を見せたいかだけ
        self.assertEqual([k for k, r in rows.items() if r["ask"] != notes.NEVER], ["見せたいもの"])
        self.assertEqual((rows["長さ"]["value"], rows["形"]["value"], rows["元の音"]["value"], rows["終わり方"]["value"]),
                         ("そのまま", "元のまま", "残す", "そのまま終わる"))
        # ファイルの名前でも、日本語の名前でも選べる
        self.assertIs(notes.need_kind(KINDS, "メイキング"), notes.need_kind(KINDS, "making"))

    def test_many_kinds_stay_short(self):
        before = everything(self.skill)
        for a in "abcdefgh":
            self.write(f"kinds/group-{a}.md", f"---\n名前: 仲間{a}\n親: any\nこんな動画: 仲間{a}の動画\n調べ具合: まだ\n---\n")
            for b in "abcdefghijkl":
                self.write(f"kinds/group-{a}-{b}.md", f"---\n名前: 仲間{a}の{b}\n親: group-{a}\nこんな動画: 仲間{a}の中の{b}\n調べ具合: まだ\n---\n")
        self.assertEqual(self.check(), [])
        kinds, cards = notes.load(self.skill)
        self.assertEqual(len(kinds.notes), len(KINDS.notes) + 8 * 13)
        listed = kinds.listing(notes.NONE, notes.describe_kind)
        self.assertEqual(len(listed), 1 + len(KINDS.children("any")) + 8)
        self.assertIn("  group-a  仲間a: 仲間aの動画(この下に12枚)", listed)
        # 出さなかった分は、上の種類を選んだときに出る
        self.assertEqual("\n".join(notes.kind_sheet(kinds, cards, kinds.find("group-a"))).count("仲間aの中の"), 12)
        self.assertEqual({k: v for k, v in everything(self.skill).items() if k in before}, before)

    def test_bad_notes_are_found(self):
        source = "\n## 出典\n1. [だれかの答え](https://{}/q/1): 速いほうがよいと言っている\n"
        wrong = [
            ("kinds/making.md", "〔editia〕 |\n| 形", "|\n| 形", "出どころの印"),
            ("kinds/making.md", "親: any", "親: nothing", "親「nothing」のメモがない"),
            ("kinds/making.md", "親: any", "親: making", "いちばん上までたどれない"),
            ("kinds/making.md", "親: any", "親: なし", "1枚だけにする"),
            ("kinds/making.md", "調べ具合: まだ", "調べ具合: 調べた", "資料を引いていない"),
            ("kinds/making.md", "調べ具合: まだ", "調べ具合: たぶん", "のどれかにする"),
            ("kinds/making.md", "| 見本を見せて聞く | 場所", "| 最初に聞く | 場所", "最初に聞くことが4個"),
            ("kinds/making.md", "| 見本を見せて聞く | 場所", "| 何度も聞く | 場所", "聞くかの言葉が違う"),
            ("kinds/making.md", "| 元の音 | 消す |", "| 元の音 | 小さくする |", "プログラムが読む行"),
            ("kinds/making.md", "- `music`", "- `magic`", "カードにない技術"),
            ("kinds/making.md", "- `music`", "- `sound`", "カードにない技術"),
            ("kinds/making.md", "## 見直す所", "## 豆知識", "知らない見出し"),
            ("kinds/making.md", "こんな動画: ", "どんな動画: ", "頭の欄「こんな動画」がない"),
            ("kinds/making.md", "名前: メイキング", "名前: 一人で話す", "と同じ名前"),
            ("kinds/any.md", "| 終わり方 | そのまま終わる | 聞かない | 頼まれた所だけを変える 〔考え〕 |\n", "", "いちばん上の種類に要る"),
            ("techniques/zoom.md", "大きく映す\n", "大きく映す\n値段: なし\n", "知らない頭の欄「値段」"),
            ("techniques/zoom.md", "できるか: できる", "できるか: たぶん", "できるかは"),
            ("techniques/zoom.md", "できるか: できる", "できるか: まだ", "「かわり」だけ"),
            ("techniques/zoom.md", "親: frame", "親: reframe", "枝ではなくカード"),
            ("techniques/zoom.md", "寄らない。〔editia〕", "寄らない。", "出どころの印"),
            ("techniques/original-sound.md", "一緒に使えないもの: fast-motion", "一緒に使えないもの: なし", "のほうには書かれていない"),
            ("techniques/join.md", "- 先に", "- `finished-first` か、先に", "まだできない技術"),
            ("techniques/zoom.md", "references/views.md)。〔editia〕", "references/scenes.md)。〔editia〕", "リンクの先がない"),
        ]
        for path, old, new, expected in wrong:
            with self.subTest(path=path, new=new):
                original = (self.skill / path).read_text(encoding="utf-8")
                self.change(path, old, new)
                try:
                    self.assertIn(expected, "\n".join(self.check()))
                    # 決まりに合わないメモがあっても、読む側は止まらない
                    run("kinds", "talking", script=self.skill / "scripts" / "editia.py")
                finally:
                    self.write(path, original)
        self.assertEqual(self.check(), [])
        talking = (self.skill / "kinds" / "talking.md").read_text(encoding="utf-8")
        for host, refused in (("detail.chiebukuro.yahoo.co.jp", True), ("note.com", True), ("help.example.com", False)):
            text = talking.replace("調べ具合: まだ", "調べ具合: 一部だけ").replace("声が主役 〔考え〕", "声が主役 [1]")
            self.write("kinds/talking.md", text + source.format(host))
            self.assertEqual(any("使わない資料" in line for line in self.check()), refused, host)
        self.write("kinds/talking.md", talking.replace("声が主役 〔考え〕", "声が主役 [2]") + source.format("help.example.com"))
        said = "\n".join(self.check())
        self.assertIn("[2] の出典がない", said)
        self.assertIn("出典の 1 を、どこでも使っていない", said)

    def test_broken_files_do_not_stop_the_rest(self):
        before = everything(self.skill)
        self.write("kinds/broken.md", "頭の欄のない、書きかけのメモ")
        self.write("kinds/half.md", "---\n名前: 半分\n---\n")
        (self.skill / "techniques" / "bytes.md").write_bytes(b"---\n\xff\xfe\n---\n")
        # 互いを「かわり」に挙げている2枚があっても、止まらない
        for name, other in (("first", "second"), ("second", "first")):
            self.write(f"techniques/{name}.md", f"---\n名前: {name}\n親: frame\nすること: 試す\n要るもの: なし\n一緒に使えないもの: なし\nできるか: まだ\n---\n\n## かわり\n- `{other}`\n")
        self.assertEqual({k: v for k, v in everything(self.skill).items() if k in before}, before)
        self.assertIn("まだできない", "\n".join(notes.card_sheet(notes.load(self.skill)[1], notes.load(self.skill)[1].find("first"))))
        said = run("kinds", script=self.skill / "scripts" / "editia.py")
        self.assertIn("broken.md、half.md", said)
        self.assertIn("making  メイキング", said)
        self.assertEqual(sum("読めない" in line for line in self.check()), 3)

    def test_names_of_kinds_are_only_in_the_notes(self):
        """種類の名前が手順書やプログラムにあると、種類を足すたびに、そちらも直すことになる。"""
        names = {n.id for n in KINDS.notes.values()} | {n.name for n in KINDS.notes.values() if len(n.name) >= 3}
        body = (SKILL / "SKILL.md").read_text(encoding="utf-8").split("\n---\n", 1)[1]
        places = {"SKILL.md": body, **{p.name: p.read_text(encoding="utf-8") for p in (SKILL / "scripts").rglob("*.py")},
                  **{p.name: p.read_text(encoding="utf-8") for p in (SKILL / "references").glob("*.md")}}
        for place, text in places.items():
            for name in names:
                self.assertNotRegex(text, rf"(?<![A-Za-z_]){re.escape(name)}(?![A-Za-z_(])", f"{place} に「{name}」")


class Order(unittest.TestCase):
    """注文票。作品を作る途中で、決めたことが残り、そのとおりに動くか。"""

    def setUp(self):
        self.box = Sandbox()
        self.addCleanup(self.box.close)
        self.skill = copy_skill(self.box.path)
        self.script = self.skill / "scripts" / "editia.py"
        # 終わりまで動き続ける、音のある録画
        ffmpeg("-f", "lavfi", "-i", "testsrc2=s=320x240:r=24:d=6", "-f", "lavfi", "-i", "sine=d=6", "-shortest", "-pix_fmt", "yuv420p", self.box.path / "clip.mp4")
        self.say("start", self.box.path / "clip.mp4")
        self.work = self.box.path / "clip-editia"

    def say(self, *args, code: int = 0) -> str:
        return run(*args, code=code, script=self.script)

    def state(self) -> dict:
        return read_json(self.work / "project.json", "作品")

    def test_order_is_filled_and_kept(self):
        self.assertIn("kinds の一覧", self.say("status", self.work))
        self.assertIn("まだ種類が決まっていません", self.say("order", self.work, code=1))
        self.assertIn("まだ調べていません", self.say("order", self.work, "旅行", code=1))
        said = self.say("order", self.work, "making")
        self.assertIn("最初に聞くこと: 長さ、形、最初と最後", said)
        self.assertIn("次にすること: 長さ、形、最初と最後をまとめて聞いて", self.say("status", self.work))
        said = self.say("order", self.work, "--ai", "最初と最後=カットしない", "--user", "長さ＝15秒", "--user", "合言葉=さくら")
        self.assertIn("「合言葉」は、ふつうの注文票にはない行", said)
        self.assertIn("最初に聞くこと: 形。", said)
        # 種類を変えても、決めたことは残り、決めていないことは、新しい種類の「ふつう」になる
        said = self.say("order", self.work, "talking")
        rows = self.state()["order"]["rows"]
        self.assertEqual({k: (r["value"], r["by"]) for k, r in rows.items() if r["by"] != "normal"},
                         {"最初と最後": ("カットしない", "ai"), "長さ": ("15秒", "user"), "合言葉": ("さくら", "user")})
        self.assertEqual(rows["元の音"]["value"], "残す")
        said = self.say("status", self.work)
        self.assertIn("種類: 一人で話す。", said)
        self.assertIn("長さ=15秒(使う人が決めた)", said)
        # 使っていた種類のメモが後で外されても、続きから始められる
        (self.skill / "kinds" / "talking.md").unlink()
        self.assertIn("種類: 一人で話す。", self.say("status", self.work))
        self.assertIn("注文票(種類: 一人で話す)", self.say("order", self.work))
        for bad in ("長さ", "長さ=", "=1分", "終わり方=暗くして終わる"):
            self.say("order", self.work, "--user", bad, code=1)

    def test_ending_and_sound_follow_the_order(self):
        scenes = self.box.path / "scenes.json"
        scenes.write_text('{"scenes": [{"start": "0:00", "memo": "動いている"}]}', encoding="utf-8")
        results = {}
        for kind in ("making", "talking"):
            self.say("order", self.work, kind)
            said = self.say("shape", self.work, "--orientation", "same")
            self.say("draft", self.work, "--scenes", scenes)
            text = (self.work / "instructions.txt").read_text(encoding="utf-8-sig")
            (self.work / "instructions.txt").unlink()
            shape = self.state()["shape"]
            results[kind] = (shape["ending"], shape["hold"], shape.get("fps"), "最後のコマを約2.5秒止めて" in said,
                             "最後は自動で" in text, re.search(r"【元の音】.*\n(.+)", text).group(1))
        self.assertEqual(results["making"], (True, 2.5, None, True, True, "消す"))
        # 終わり方も速さも変えないなら、コマ数も元のまま
        self.assertEqual(results["talking"], (False, 0.0, 24, False, False, "残す"))
        # 同じ種類でも、使う人が決めたことが先
        said = self.say("order", self.work, "making", "--user", "元の音=残す", "--user", "終わり方=そのまま終わる")
        self.assertNotIn("shape をもう一度", said)
        self.say("draft", self.work, "--scenes", scenes)
        self.assertRegex((self.work / "instructions.txt").read_text(encoding="utf-8-sig"), r"【元の音】.*\n残す")
        said = self.say("order", self.work, "--user", "終わり方=全体を見せて終わる", "--ai", "元の音=消す")
        self.assertIn("終わり方が変わるので、shape をもう一度動かす。", said)
        self.assertIn("そちらの【元の音】も直す", said)


if __name__ == "__main__":
    unittest.main()

"""手順書と資料が、スクリプトの動きと合っているかを調べる。"""
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import helpers
from helpers import REPO, SKILL
from editia_lib import captions as cap
from editia_lib import fonts, vedp
from editia_lib.common import RULES

import editia  # noqa: E402  (helpers が場所を教えている)

PLACES = {p.name: p for p in [SKILL / "SKILL.md", *sorted((SKILL / "references").glob("*.md"))]}
NOTES = {f"{p.parent.name}/{p.name}": p for folder in ("kinds", "techniques") for p in sorted((SKILL / folder).glob("*.md"))}
DOCS = {name: p.read_text(encoding="utf-8") for name, p in {**PLACES, **NOTES}.items()}


class Docs(unittest.TestCase):
    def test_skill_header(self):
        head = re.match(r"---\n(.*?)\n---\n", DOCS["SKILL.md"], re.S).group(1)
        fields = dict(line.split(": ", 1) for line in head.splitlines())
        self.assertEqual(fields["name"], SKILL.name)
        self.assertLessEqual(len(fields["description"]), 1024)
        self.assertLessEqual(len(DOCS["SKILL.md"].splitlines()), 200, "最初に読む手順書は短くする")

    def test_links_exist_and_every_reference_is_reachable(self):
        found = {}
        for name, text in DOCS.items():
            base = {**PLACES, **NOTES}[name].parent
            links = [l for l in re.findall(r"\]\(([^)#]+)\)", text) if not l.startswith("http")]
            for link in links:
                self.assertTrue((base / link).exists(), f"{name}: {link}")
            found[name] = {Path(link).name for link in links}
        # 資料は、手順書か、技術のカードを読めばたどり着ける
        first = found["SKILL.md"].union(*(links for name, links in found.items() if name.startswith("techniques/")))
        for path in (SKILL / "references").glob("*.md"):
            self.assertIn(path.name, first)
        readme = (REPO / "README.md").read_text(encoding="utf-8")
        for link in re.findall(r"\]\(([^)#]+)\)|src=\"([^\"]+)\"", readme):
            link = link[0] or link[1]
            if not link.startswith("http"):
                self.assertTrue((REPO / link).exists(), f"README.md: {link}")

    def test_commands_exist(self):
        parser = editia.build_parser()
        commands = next(a for a in parser._actions if a.dest == "command").choices
        used = set()
        for name, text in DOCS.items():
            for command, rest in re.findall(r"\beditia(?:\.py)? ([a-z][a-z-]+)([^`\n]*)", text):
                self.assertIn(command, commands, name)
                used.add(command)
                for option in re.findall(r"(--[a-z]+)", rest.split("#")[0]):
                    self.assertIn(option, commands[command].format_help(), f"{name}: editia {command} {option}")
        # どのコマンドも、手順書、資料、カードのどこかに、使う所が書いてある(relink は、録画が見つからないときに案内が出る)
        self.assertEqual(set(commands) - used - {"relink"}, set())

    def test_built_files_are_current(self):
        done = subprocess.run([sys.executable, "-B", str(REPO / "tools" / "build_docs.py"), "--check"], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_chat_file_has_all_notes(self):
        """1枚にまとめたものに、全部の種類と技術があり、使えないコマンドの話や、切れたリンクがない。"""
        chat = (REPO / "editia-chat.md").read_text(encoding="utf-8")
        for name in NOTES:
            head = dict(line.split(": ", 1) for line in DOCS[name].split("---")[1].strip().splitlines())
            if "選び方" not in head:
                self.assertIn(head["名前"], chat, name)
        body = chat.split("\n---\n", 1)[1]
        self.assertNotRegex(body, r"\beditia [a-z]|references/|\]\(\.\.|scenes\.json|captions\.json")
        self.assertEqual(re.findall(r"`([a-z]+-[a-z-]+)`", body), [], "技術の名前が、英語のまま残っている")

    def test_file_names_are_english(self):
        listed = subprocess.run(["git", "-c", "core.quotepath=off", "ls-files", "-co", "--exclude-standard"], cwd=REPO, capture_output=True, text=True, encoding="utf-8").stdout
        for name in listed.splitlines():
            self.assertRegex(name, r"^[A-Za-z0-9._/-]+$")
            self.assertNotRegex(name, r"\.(mp4|mov|webm|mp3|wav|vedp|vedz)$", "動画や作品は入れない")


class Numbers(unittest.TestCase):
    """資料に書いた数値が、rules.json と同じか。"""

    def has(self, name: str, text: str):
        self.assertIn(text, DOCS[name], f"{name} の数値が rules.json と違う")

    def test_captions(self):
        rule = RULES["caption"]
        self.has("captions.md", f"1秒に{rule['mora_per_second']}音 + {rule['extra_seconds']}秒。最短{rule['min_seconds']}秒")
        self.has("captions.md", f"最大{rule['max_lines']}行")
        self.has("captions.md", f"{rule['max_delay_seconds']}秒以内なら")
        for orientation, name in (("portrait", "縦型 1080×1920"), ("landscape", "横型 1920×1080")):
            half = RULES["canvas"][orientation][1] / 2
            for position, label in (("bottom", "下"), ("top", "上")):
                area = cap.caption_area(orientation, position, None)
                one, two = (round(cap.block_middle(area, n) - half) for n in (1, 2))
                letters = int((area["max_width"] - area["outline"] * 2) // area["size"])
                self.has("vedp.md", f"| {name} | {label} | {one} | {two} | {letters} |")

    def test_views(self):
        self.has("vedp.md", f"最後の{RULES['view']['ending_seconds']}秒は")
        self.has("vedp.md", f"{RULES['view']['move_seconds']}秒かけて動かす")
        self.has("vedp.md", f"A の{RULES['view']['max_zoom']}倍と `{RULES['view']['max_enlarge'] * 100:.0f}` を超えない")
        side = RULES["side_by_side"]
        self.has("vedp.md", f"\"fadeOut\": {side['fade_seconds']}`)。途中で")
        (lw, lh), (pw, ph) = side["landscape"]["overview_max"], side["portrait"]["overview_max"]
        self.has("vedp.md", f"| {lw}÷w と {lh}÷h の小さいほう | {pw}÷w と {ph}÷h の小さいほう |")
        self.has("vedp.md", f"w×k + {side['margin'] * 2}、高さ 1080")
        self.has("vedp.md", f"`P` = h×k + {side['portrait']['overview_top'] + side['margin']}")
        self.has("vedp.md", f"`y` = {side['portrait']['overview_top']} + h×k÷2 − 960")

    def test_sound(self):
        sound = RULES["sound"]
        self.has("vedp.md", f"\"loop\": true, \"volume\": {sound['bgm_volume']}, \"fadeOut\": {sound['fade_out_seconds']}")
        self.has("vedp.md", f"`volume` を `{sound['bgm_volume_with_original']}` にする")


class Examples(unittest.TestCase):
    """資料の例が、そのまま使えるか。"""

    def blocks(self, name: str) -> list:
        return [json.loads(b) for b in re.findall(r"```json\n(.*?)```", DOCS[name], re.S)]

    def test_vedp_examples(self):
        still, caption, objects = self.blocks("vedp.md")
        rows = dict(re.findall(r"^\| (明朝体|丸ゴシック体) \| `(.+)` \|$", DOCS["vedp.md"], re.M))
        self.assertEqual(set(rows), {fonts.MINCHO, fonts.ROUND})
        for style, row in rows.items():
            names = [n.strip(' "') for n in json.loads(row).split(",")]
            self.assertLessEqual(set(names), set(fonts.BROWSER_FONTS[style]), style)
        self.assertEqual({k: caption["params"][k] for k in ("size", "outlineWidth", "color", "outlineColor", "lineHeight")},
                         {k: vedp.caption_params("", 60, 6, 0, 0)[k] for k in ("size", "outlineWidth", "color", "outlineColor", "lineHeight")})
        project = {"format": "vedproj", "formatVersion": 1, "generator": {}, "createdAt": "", "updatedAt": "",
                   "settings": {"width": 1920, "height": 1080, "fps": {"num": 30, "den": 1}, "backgroundColor": "#000000"},
                   "assets": [{"id": "as_1", "kind": "video", "name": "a.mp4", "mimeType": "video/mp4", "size": 1, "lastModified": 1, "fingerprint": "x"}],
                   "rootSceneId": "s", "scenes": [{"id": "s", "layers": [], "objects": objects}]}
        self.assertEqual(vedp.check(project), [])
        # 止まった絵は、例の録画のすぐ後ろに、重ならずに置ける
        self.assertEqual(still["start"], objects[0]["start"] + objects[0]["length"])
        self.assertEqual(still["params"]["scale"], objects[0]["params"]["scale"]["keys"][-1]["v"])
        project["scenes"][0]["objects"] = [*objects, still]
        self.assertEqual(vedp.check(project), [])
        # 例の数字が、スクリプトの計算と同じ
        side = cap.side_layout("landscape", 1080, 1440)
        width = side["panel"][2] - side["panel"][0]
        self.assertEqual(objects[1]["params"]["width"], width)
        self.assertEqual(objects[1]["params"]["x"], 960 - width / 2)
        self.assertEqual(objects[2]["params"]["scale"], round(side["overview_scale"] * 100, 2))
        self.assertEqual(objects[0]["params"]["x"]["keys"][0]["v"], -width / 2)
        self.assertAlmostEqual(objects[0]["params"]["scale"]["keys"][0]["v"], (1920 - width) / 1080 * 100, places=1)

    def test_zoom_example(self):
        # 1080×1440 を 1080×1920 に置き、1.6倍に寄る例
        self.assertIn("`x` が ±324、`y` が ±192 まで", DOCS["vedp.md"])
        self.assertEqual(((1080 * 1.6 - 1080) / 2, (1440 * 1.6 - 1920) / 2), (324, 192))
        rule = RULES["caption"]
        frames = 30 / rule["mora_per_second"], 30 * rule["extra_seconds"], 30 * rule["min_seconds"]
        self.assertIn(f"音数 × {frames[0]:g} + {frames[1]:g}(最短{frames[2]:g})", DOCS["vedp.md"])

    def test_scenes_and_words_examples(self):
        scenes = self.blocks("views.md")[0]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "s.json"
            path.write_text(json.dumps(scenes, ensure_ascii=False), encoding="utf-8")
            self.assertEqual(len(editia._read_scenes(str(path), 57)["scenes"]), 3)
        words = self.blocks("captions.md")[0]
        for text in words:
            self.assertEqual(cap.words_for(text, words)["problem"], "")

    def test_instruction_file_example(self):
        from editia_lib import instructions
        text = re.search(r"```text\n(.*?)```", DOCS["instruction-file.md"], re.S).group(1)
        parsed = instructions.parse(text)
        self.assertEqual((len(parsed.captions), len(parsed.views), parsed.strays), (3, 3, []))
        self.assertTrue(all(l.status == "ok" for l in parsed.captions + parsed.views + parsed.memo))


class Safety(unittest.TestCase):
    """守ること: 通信しない、勝手に入れない。"""

    def test_scripts_do_not_connect_or_install(self):
        for path in (SKILL / "scripts").rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            self.assertNotRegex(text, r"(?m)^\s*(import|from) (socket|urllib|http|ftplib|smtplib|ssl|requests|asyncio)\b", path.name)
            self.assertNotRegex(text, r"shell=True|os\.system|eval\(|exec\(", path.name)
            for call in re.findall(r"subprocess\.\w+\(([^)]*)", text):
                self.assertNotRegex(call, r"\b(brew|apt|apt-get|winget|pip)\b", path.name)

    def test_only_standard_library(self):
        if not hasattr(sys, "stdlib_module_names"):
            self.skipTest("Python 3.10 以上で調べる")
        known = set(sys.stdlib_module_names) | {"editia_lib", "__future__"}
        for path in (SKILL / "scripts").rglob("*.py"):
            for name in re.findall(r"(?m)^(?:import|from) ([a-z_]+)", path.read_text(encoding="utf-8")):
                self.assertIn(name, known, path.name)


if __name__ == "__main__":
    unittest.main()

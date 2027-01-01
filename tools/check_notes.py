#!/usr/bin/env python3
"""2つの木のメモ(skills/editia/kinds/ と techniques/)が、決まりどおりかを調べる。

  python3 tools/check_notes.py            今のメモを調べる
  python3 tools/check_notes.py <フォルダ>  別の場所にある、kinds/ と techniques/ の入ったフォルダを調べる

決まりは docs/notes.md に書いてある。資料の中身が正しいかは、ここでは分からない。
"""
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SKILL = REPO / "skills" / "editia"
sys.dont_write_bytecode = True
sys.path.insert(0, str(SKILL / "scripts"))

from editia_lib import notes  # noqa: E402
from editia_lib.common import nfkc  # noqa: E402

import editia  # noqa: E402

SOURCES = "出典"
KIND_HEAD = ("名前", "親", "こんな動画", "調べ具合")
KIND_BODY = ("素材", notes.TABLE, "流れ", notes.CARDS, "見直す所", SOURCES)
BRANCH_HEAD = ("名前", "親", "選び方")
CARD_HEAD = ("名前", "親", "すること", "要るもの", "一緒に使えないもの", "できるか")
CARD_BODY = ("使い方", "伝えること", "コマンド", "かわり", SOURCES)
ROW_TOP = ["| 決めること | ふつう | 聞くか | わけ |", "|---|---|---|---|"]
MARKS = ("〔考え〕", "〔editia〕")
# 最初に聞くことは、いちばん上の種類から数えて、ここまで
MOST_ASKED = 3
# AIは道すじのメモを全部読むので、1枚は短くする
MOST_LINES = 60
# だれでも書けて、だれも確かめていない所。ここにないものでも、docs/notes.md の決まりに合わなければ使わない
REFUSED = ("chiebukuro.yahoo.co.jp", "okwave.jp", "oshiete.goo.ne.jp", "oshiete.goo.co.jp", "quora.com", "reddit.com", "stackexchange.com",
           "stackoverflow.com", "note.com", "ameblo.jp", "hatenablog.com", "hatenablog.jp", "hateblo.jp", "livedoor.jp", "fc2.com",
           "qiita.com", "zenn.dev", "medium.com", "blogspot.com", "wordpress.com", "5ch.net")


class Checker:
    def __init__(self, folder: Path):
        self.folder, self.bad = folder, []
        self.kinds, self.cards = notes.load(folder)
        parser = editia.build_parser()
        self.commands = set(next(a for a in parser._actions if a.dest == "command").choices)

    def say(self, note, text: str) -> None:
        self.bad.append(f"{getattr(note, 'id', note)}: {text}")

    def run(self) -> list:
        for tree, name in ((self.kinds, "kinds"), (self.cards, "techniques")):
            self.tree(tree, name)
        for note in self.kinds.notes.values():
            self.kind(note)
        for note in self.cards.notes.values():
            self.card(note)
        return self.bad

    # ------------------------------------------------------------ どちらの木にも言えること

    def tree(self, tree, folder: str) -> None:
        for name in tree.broken:
            self.say(f"{folder}/{name}", "読めない。頭の欄(---)と、名前、親があるかを確かめる")
        for path in (self.folder / folder).iterdir():
            if path.suffix != ".md" or not path.is_file():
                self.say(f"{folder}/{path.name}", "メモ(.md)ではないものがある")
        names = {}
        for note in tree.notes.values():
            if not re.fullmatch(r"[a-z]+(-[a-z]+)*", note.id):
                self.say(note, "ファイルの名前は、英語の小文字と「-」だけにする")
            if note.id in self.commands:
                self.say(note, "コマンドと同じ名前なので、まぎらわしい。別の名前にする")
            for name in {note.id, nfkc(note.name).lower()}:
                if names.setdefault(name, note) is not note:
                    self.say(note, f"「{name}」が {names[name].id} と同じ名前")
            if note.parent != notes.NONE and note.parent not in tree.notes:
                self.say(note, f"親「{note.parent}」のメモがない")
            above, seen = note, []
            while above and above not in seen:
                seen.append(above)
                above = tree.notes.get(above.parent)
            if above:
                self.say(note, "親をたどると元に戻り、いちばん上までたどれない")
            lines = (self.folder / folder / f"{note.id}.md").read_text(encoding="utf-8").splitlines()
            if len(lines) > MOST_LINES:
                self.say(note, f"{len(lines)}行ある。{MOST_LINES}行までにするか、下の{'種類' if tree is self.kinds else '技術'}に分ける")

    def fields(self, note, wanted: tuple, headings: tuple) -> None:
        for key in wanted:
            if not note.head.get(key):
                self.say(note, f"頭の欄「{key}」がない")
        for key in set(note.head) - set(wanted):
            self.say(note, f"知らない頭の欄「{key}」")
        for heading, lines in note.body.items():
            if heading not in headings:
                self.say(note, f"知らない見出し「{heading}」。使えるのは {'、'.join(headings) or 'なし'}")
            elif not lines:
                self.say(note, f"「{heading}」に何も書かれていない")

    def sources(self, note, headings: tuple) -> set:
        """資料の番号が、出典と合っているか。引いている番号を返す。"""
        found, cited = {}, set()
        for line in note.body.get(SOURCES, []):
            entry = re.fullmatch(r"(\d+)\. \[.+\]\((https?://([^/)\s]+)[^)\s]*)\): .+", line)
            if not entry:
                self.say(note, f"出典の書き方が違う(「1. [名前](URL): 何が書いてあるか」): {line[:40]}")
                continue
            found[entry.group(1)] = entry.group(2)
            host = entry.group(3).lower()
            if any(host == name or host.endswith("." + name) for name in REFUSED):
                self.say(note, f"使わない資料: {entry.group(2)}")
        for heading in headings:
            for line in note.body.get(heading, []):
                cited |= set(re.findall(r"\[(\d+)\]", line))
        for number in sorted(cited - set(found)):
            self.say(note, f"[{number}] の出典がない")
        for number in sorted(set(found) - cited):
            self.say(note, f"出典の {number} を、どこでも使っていない")
        return cited

    def marked(self, note, line: str) -> None:
        if not re.search(r"\[\d+\]", line) and not any(mark in line for mark in MARKS):
            self.say(note, f"出どころの印([番号]、〔考え〕、〔editia〕)がない: {line[:40]}")

    # ------------------------------------------------------------ 種類のメモ

    def kind(self, note) -> None:
        self.fields(note, KIND_HEAD, KIND_BODY)
        above = self.kinds.line(note)[:-1]
        if note.parent == notes.NONE and note is not self.kinds.top():
            self.say(note, "いちばん上の種類(親: なし)は、1枚だけにする")
        cited = self.sources(note, KIND_BODY[:-1])
        level = note.head.get("調べ具合")
        if level not in notes.LEVELS:
            self.say(note, f"調べ具合は {'、'.join(notes.LEVELS)} のどれかにする")
        elif (level == "共通") != (note.parent == notes.NONE):
            self.say(note, "調べ具合の「共通」は、いちばん上の種類だけに使う")
        elif level in ("調べた", "一部だけ") and not cited or level == "まだ" and cited:
            self.say(note, f"調べ具合が「{level}」なのに、資料を引いて{'いる' if cited else 'いない'}")
        before = {line for other in above for lines in other.body.values() for line in lines}
        for heading in KIND_BODY[:-1]:
            lines = note.body.get(heading, [])
            if heading == notes.TABLE and lines:
                if lines[:2] != ROW_TOP:
                    self.say(note, f"「{heading}」の表の、初めの2行が違う")
                self.rows(note, above, lines[2:])
                lines = lines[2:]
            for line in lines:
                if heading != notes.TABLE and not line.startswith("- "):
                    self.say(note, f"1行に1つ、「- 」で始める: {line[:40]}")
                self.marked(note, line)
                if line in before:
                    self.say(note, f"上の種類と同じ行は書かない: {line[:40]}")
                if heading == "流れ" and line[2:].split(":")[0] not in notes.PARTS:
                    self.say(note, f"流れは {'、'.join(p + ':' for p in notes.PARTS)} のどれかで始める: {line[:40]}")
                if heading == notes.CARDS:
                    found = re.match(r"- `([a-z-]+)` \S", line)
                    card = found and self.cards.notes.get(found.group(1))
                    if not card or "できるか" not in card.head:
                        self.say(note, f"カードにない技術(「- `名前` 何のために」と書く): {line[:40]}")

    def rows(self, note, above: list, lines: list) -> None:
        rows = note.rows()
        if len(rows) != len(lines):
            self.say(note, f"「{notes.TABLE}」に、4つの欄がそろっていない行か、同じ行がある")
        for key, (value, ask, _) in rows.items():
            if ask not in (notes.NEVER, notes.FIRST, notes.SAMPLE):
                self.say(note, f"「{key}」の、聞くかの言葉が違う: {ask}")
            if value not in notes.FIXED.get(key, (value,)):
                self.say(note, f"「{key}」は、プログラムが読む行。{'か'.join(f'「{v}」' for v in notes.FIXED[key])}のどちらかにする")
        asked = [key for key, row in notes.rows_of(self.kinds, note).items() if row[1] == notes.FIRST]
        if len(asked) > MOST_ASKED:
            self.say(note, f"最初に聞くことが{len(asked)}個ある({'、'.join(asked)})。{MOST_ASKED}個までにする")
        if not above:
            for key in notes.FIXED:
                if key not in rows:
                    self.say(note, f"「{key}」は、プログラムが読む行なので、いちばん上の種類に要る")

    # ------------------------------------------------------------ 技術のカード

    def card(self, note) -> None:
        parent = self.cards.notes.get(note.parent)
        if "選び方" in note.head:
            self.fields(note, BRANCH_HEAD, ())
            if not self.cards.children(note.id):
                self.say(note, "下に何もない枝")
        else:
            self.fields(note, CARD_HEAD, CARD_BODY)
            if parent is None:
                self.say(note, "カードは、枝の下に置く")
        if parent and "選び方" not in parent.head:
            self.say(note, f"親「{note.parent}」は、枝ではなくカード")
        if "選び方" in note.head:
            return
        self.sources(note, CARD_BODY[:-1])
        for line in note.body.get("使い方", []):
            if line.startswith("- "):
                self.marked(note, line)
        can, body = note.head.get("できるか"), set(note.body) - {SOURCES}
        if can not in (notes.CAN, notes.BY_COMMAND, notes.NOT_YET):
            self.say(note, f"できるかは「{notes.CAN}」「{notes.BY_COMMAND}」「{notes.NOT_YET}」のどれかにする")
        elif can == notes.NOT_YET and body != {"かわり"}:
            self.say(note, "まだできない技術に書くのは「かわり」だけ")
        elif can != notes.NOT_YET and not ({"使い方", "コマンド"} <= body and "かわり" not in body):
            self.say(note, "できる技術には「使い方」と「コマンド」が要る(「かわり」は要らない)")
        for other in notes.apart(note):
            if other not in self.cards.notes:
                self.say(note, f"一緒に使えないものの「{other}」が、カードにない")
            elif note.id not in notes.apart(self.cards.notes[other]):
                self.say(note, f"一緒に使えないものが、{other} のほうには書かれていない")
        for line in note.body.get("かわり", []):
            for name in re.findall(r"`([a-z-]+)`", line):
                if name in self.cards.notes and self.cards.notes[name].head.get("できるか") == notes.NOT_YET:
                    self.say(note, f"かわりの「{name}」も、まだできない技術")
        for link in re.findall(r"\]\(\.\./([^)#]+)\)", "\n".join(l for lines in note.body.values() for l in lines)):
            if not (SKILL / link).exists():
                self.say(note, f"リンクの先がない: {link}")


def main() -> int:
    checker = Checker(Path(sys.argv[1]).resolve() if sys.argv[1:] else SKILL)
    bad = checker.run()
    print("\n".join(bad) if bad else f"問題なし(種類 {len(checker.kinds.notes)}枚、技術 {len(checker.cards.notes)}枚)。")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())

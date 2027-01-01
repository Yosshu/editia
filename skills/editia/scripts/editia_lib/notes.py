"""2つの木のメモを読む。kinds/ は動画の種類、techniques/ は編集の技術。

1枚のメモが、木の1か所になる。足すのも外すのも、ファイル1つで済む。
種類や技術の名前は、プログラムの中に書かない(書くと、足すたびにプログラムも直すことになる)。
"""
from __future__ import annotations

import re
from pathlib import Path

from .common import SKILL_DIR, EditiaError, nfkc

NONE = "なし"
TABLE, CARDS = "ふつうの決め方", "使う技術"
PARTS = ("始め", "途中", "終わり")
NEVER, FIRST, SAMPLE = "聞かない", "最初に聞く", "見本を見せて聞く"
CAN, BY_COMMAND, NOT_YET = "できる", "コマンドを動かせるときだけ", "まだ"
LEVELS = {"共通": "この種類の動画の編集は、まだ調べていない。使う人にそう伝えて、頼まれた所だけを手伝う", "調べた": "", "一部だけ": "資料で確かめたのは、一部だけ", "まだ": "資料では確かめていない。editia の決まりと、作った人の考え"}
WHO = {"ai": "AIが決めた", "user": "使う人が決めた"}
# プログラムが読んで、そのとおりに動く行。書ける言葉は、ここにあるものだけ
SOUND, END = "元の音", "終わり方"
FIXED = {SOUND: ("残す", "消す"), END: ("全体を見せて終わる", "そのまま終わる")}
# これより多くなったら、一覧には上の2段だけを出す
MANY = 40


class Note:
    """1枚のメモ。頭の欄(head)と、見出しごとの行(body)。"""

    def __init__(self, path: Path):
        text = path.read_text(encoding="utf-8-sig").replace("\r\n", "\n")
        found = re.match(r"---\n(.*?)\n---(?:\n(.*))?\Z", text, re.S)
        if not found:
            raise ValueError("頭の欄がない")
        self.id, self.body, now = path.stem, {}, None
        self.head = dict(line.split(": ", 1) for line in found.group(1).split("\n") if ": " in line)
        self.name, self.parent = self.head["名前"], self.head["親"]
        for line in (found.group(2) or "").split("\n"):
            if line.startswith("## "):
                now = self.body.setdefault(line[3:].strip(), [])
            elif now is not None and line.strip():
                now.append(line.rstrip())

    def items(self, heading: str) -> list:
        return [line[2:] for line in self.body.get(heading, []) if line.startswith("- ")]

    def rows(self) -> dict:
        """「ふつうの決め方」の表。{決めること: (ふつう, 聞くか, わけ)}"""
        cells = [[c.strip() for c in line.strip("|").split("|")] for line in self.body.get(TABLE, [])]
        return {c[0]: tuple(c[1:]) for c in cells[2:] if len(c) == 4}


class Tree:
    """1つのフォルダのメモ。読めないメモがあっても、ほかのメモは同じように使える。"""

    def __init__(self, folder: Path):
        self.notes, self.broken = {}, []
        for path in sorted(folder.glob("*.md")):
            try:
                self.notes[path.stem] = Note(path)
            except (ValueError, KeyError, OSError):
                self.broken.append(path.name)

    def find(self, name: str) -> Note | None:
        """ファイルの名前でも、日本語の名前でも探せる。"""
        wanted = nfkc(name).strip().lower()
        return self.notes.get(wanted) or next((n for n in self.notes.values() if nfkc(n.name).lower() == wanted), None)

    def top(self) -> Note | None:
        return next((n for n in self.notes.values() if n.parent == NONE), None)

    def children(self, parent: str) -> list:
        return [n for n in self.notes.values() if n.parent == parent]

    def line(self, note: Note) -> list:
        """いちばん上から、そのメモまで。途中のメモが外されていたら、いちばん上につなぐ。"""
        out = []
        while note and note not in out:
            out.append(note)
            note = self.notes.get(note.parent)
        top = self.top()
        return [*([] if top is None or top in out else [top]), *out[::-1]]

    def below(self, parent: str) -> int:
        return sum(1 + self.below(n.id) for n in self.children(parent))

    def walk(self, parent: str = NONE) -> list:
        """木の順に、下の全部のメモ。"""
        return [n for child in self.children(parent) for n in (child, *self.walk(child.id))]

    def listing(self, parent: str, describe, depth: int = 0, deepest: int = None) -> list:
        """木の形の一覧。多くなったら、上の段だけを出す。"""
        if deepest is None:
            deepest = 2 if len(self.notes) > MANY else 99
        out = []
        for note in self.children(parent):
            count = self.below(note.id)
            closed = count and depth + 1 >= deepest
            out.append("  " * depth + describe(note) + (f"(この下に{count}枚)" if closed else ""))
            out += [] if closed else self.listing(note.id, describe, depth + 1, deepest)
        return out


def load(folder: Path = SKILL_DIR) -> tuple:
    """(種類の木, 技術の木)"""
    return Tree(folder / "kinds"), Tree(folder / "techniques")


def plain(text: str, cards: Tree, instead: bool = True) -> str:
    """技術のファイルの名前を、読める名前にする。まだできない技術には、かわりも書く(instead)。資料の番号は「資料」とだけ書く。"""
    def name(found) -> str:
        card = cards.notes.get(found.group(1))
        if card is None:
            return found.group(0)
        if card.head.get("できるか") != NOT_YET:
            return f"{card.name}(`{card.id}`)"
        other = f"。かわり: {' / '.join(plain(i, cards, False) for i in card.items('かわり'))}" if instead else ""
        return f"{card.name}(`{card.id}`)【まだできない{other}】"
    return re.sub(r"`([a-z-]+)`(?: (?=[^\x00-\x7f]))?", name, re.sub(r"(\[\d+\])+", "〔資料〕", text))


# ---------------------------------------------------------------- 種類

def rows_of(kinds: Tree, kind: Note) -> dict:
    """注文票の「ふつうの値」。上から読み、下のメモに同じ行があれば、下を使う。{決めること: (ふつう, 聞くか, わけ, 決めたメモ)}"""
    return {key: (*row, note) for note in kinds.line(kind) for key, row in note.rows().items()}


def describe_kind(note: Note) -> str:
    return f"{note.id}  {note.name}: {note.head.get('こんな動画', '')}"


def need_kind(kinds: Tree, name: str) -> Note:
    note = kinds.find(name)
    if note is None:
        top = kinds.top()
        raise EditiaError(f"「{name}」という種類のメモはありません。あるのは次のもの。\n" + "\n".join(kinds.listing(NONE, describe_kind))
                          + (f"\nどれにも合わなければ {top.id} を使い、使う人に「この種類の動画の編集は、まだ調べていません」と伝えて、頼まれた所だけを手伝う。" if top else ""))
    return note


def kind_sheet(kinds: Tree, cards: Tree, kind: Note, rows: bool = True) -> list:
    """その種類について知っていることを、いちばん上の種類から1枚にまとめる。rows は、ふつうの決め方も出すか。"""
    line = kinds.line(kind)
    level = LEVELS.get(kind.head.get("調べ具合"), "")
    out = [f"{' > '.join(n.name for n in line)}{f'(調べ具合: {level})' if level else ''}"]
    if rows:
        out += ["", TABLE, *(f"  {key}: {plain(value, cards)} … {ask}。{plain(why, cards)}" for key, (value, ask, why, _) in rows_of(kinds, kind).items())]
    for heading in ("素材", "流れ"):
        found = [plain(i, cards) for n in line for i in n.items(heading)]
        if heading == "流れ":
            found.sort(key=lambda i: PARTS.index(i.split(":")[0]) if i.split(":")[0] in PARTS else len(PARTS))
        out += ["", heading, *(f"  - {i}" for i in found)] if found else []
    used = {}
    for note in line:
        for item in note.items(CARDS):
            found = re.match(r"`([a-z-]+)` ?(.*)", item)
            if found and found.group(1) in cards.notes:
                used.setdefault(found.group(1), []).append(plain(found.group(2), cards))
    if used:
        out += ["", CARDS, *(f"  - {plain(f'`{name}`', cards)}: {' / '.join(why)}" for name, why in used.items())]
        pairs = [f"{cards.notes[a].name}と{cards.notes[b].name}" for a in used for b in used if a < b and b in apart(cards.notes[a])]
        out += [f"  一緒には使えない: {'、'.join(pairs)}"] if pairs else []
    found = [plain(i, cards) for n in line for i in n.items("見直す所")]
    out += ["", "見直す所(使う人に見せる前に)", *(f"  - {i}" for i in found)] if found else []
    finer = kinds.listing(kind.id, describe_kind) if kind is not kinds.top() else []
    return out + (["", "もっと細かい種類(当てはまれば、そちらを使う)", *("  " + l for l in finer)] if finer else [])


def compare(kinds: Tree, cards: Tree, first: Note, second: Note) -> list:
    """2つの種類で、決め方が食い違う行だけを出す。いちばん上の「変えない」は、まだ分からないという意味なので、比べない。"""
    a, b = ({k: r for k, r in rows_of(kinds, n).items() if r[3] is not kinds.top()} for n in (first, second))
    return [f"  {key}: {plain(a[key][0], cards)} ⇔ {plain(b[key][0], cards)}" for key in a if key in b and a[key][0] != b[key][0]]


# ---------------------------------------------------------------- 注文票

def fill(kinds: Tree, cards: Tree, kind: Note, old: dict = None) -> dict:
    """その種類の「ふつうの値」で、注文票を埋める。もう決めてある行は残す。"""
    rows = {key: {"value": plain(value, cards), "ask": ask, "why": plain(why, cards), "by": "normal"}
            for key, (value, ask, why, _) in rows_of(kinds, kind).items()}
    for key, row in ((old or {}).get("rows") or {}).items():
        if row["by"] != "normal":
            rows[key] = {"ask": NEVER, "why": "", **rows.get(key, {}), "value": row["value"], "by": row["by"]}
    return {"kind": kind.id, "name": kind.name, "rows": rows}


def _row(state: dict, key: str) -> dict:
    return ((state.get("order") or {}).get("rows") or {}).get(key) or {}


def whole_end(state: dict, as_is: bool) -> bool:
    """最後に全体を見せて終わるか。注文票がまだなければ、見せる。"""
    return not as_is and _row(state, END).get("value", FIXED[END][0]) == FIXED[END][0]


def keeps_sound(state: dict, voice: bool = False) -> bool:
    """録画の音を残すか。何も変えない動画と、声の字幕を出す動画(voice)では、だれかが消すと決めたときだけ消す。"""
    row = _row(state, SOUND)
    as_is = bool((state.get("shape") or {}).get("as_is"))
    return row.get("value") == FIXED[SOUND][0] or (as_is or voice) and row.get("by", "normal") == "normal"


def undecided(order: dict) -> list:
    """まだだれも決めていない、最初に聞くこと。"""
    return [key for key, row in order["rows"].items() if row["ask"] == FIRST and row["by"] == "normal"]


def order_lines(order: dict) -> list:
    return [f"注文票(種類: {order['name']})", *(
        f"  {key}: {row['value']} … " + (f"{row['ask']}。{row['why']}" if row["by"] == "normal" else WHO[row["by"]])
        for key, row in order["rows"].items())]


# ---------------------------------------------------------------- 技術

def apart(card: Note) -> list:
    return [name for name in re.split(r"[、,]\s*", card.head.get("一緒に使えないもの", NONE)) if name and name != NONE]


def describe_card(note: Note) -> str:
    what = note.head.get("選び方") or note.head.get("すること", "")
    return f"{note.id}  {note.name}: {what}{'[まだできない]' if note.head.get('できるか') == NOT_YET else ''}"


def card_sheet(cards: Tree, card: Note, folder: Path = SKILL_DIR) -> list:
    """1枚のカード。枝なら、その下の一覧。"""
    out = [describe_card(card)]
    if card.head.get("できるか") is None:
        return out + ["  " + l for l in cards.listing(card.id, describe_card)]
    if card.head.get("要るもの", NONE) != NONE:
        out.append(f"  要るもの: {card.head['要るもの']}")
    if apart(card):
        out.append(f"  一緒に使えないもの: {'、'.join(plain(f'`{name}`', cards) for name in apart(card))}")
    for heading, lines in card.body.items():
        out += [f"  {heading}", *("  " + plain(line, cards).replace("](../", f"]({folder}/") for line in lines)]
    return out

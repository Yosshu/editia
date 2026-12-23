"""指示ファイル(instructions.txt)を読む、ひな形を作る、一部だけ書き換える。

読むときの約束: 意味が分からない行を、黙って捨てない。
きれいに読めた行は status が ok、推測して読んだ行は loose、時刻がない行は untimed になる。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .common import fmt_time, nfkc

SECTIONS = {
    "場面メモ": "memo",
    "字幕": "captions",
    "字幕のフォント": "font",
    "見せ方": "views",
    "カット": "cuts",
    "元の音": "sound",
    "BGM": "bgm",
}
NAMES = {value: key for key, value in SECTIONS.items()}
# 見出しを短く書き直されても読めるように
ALIASES = {"フォント": "font", "字幕の文字": "font"}

PREAMBLE = [
    "メイキング動画の指示ファイル",
    "【字幕】に、見せたい文章を書き足してください。ほかは、変えたい所だけ直せば大丈夫です。",
    "時刻は、確認用の動画(preview.mp4)に出ている時刻で書いてください。",
    "書けたら、このファイルをAIに渡してください。途中で保存して、別の日に続きを書いても大丈夫です。",
]
PLACE_LINE = "(作品の場所: "

HINTS = {
    "memo": "(AIが見た内容です。動画には出ません)",
    "captions": "(例 0:05 ここに文章を書きます)",
    "font": "(「ゴシック体」「明朝体」「丸ゴシック体」、または好きなフォントの名前)",
    "views": "(例 0:18 全体。最後は自動で、完成した絵の全体を見せて終わります)",
    "cuts": "(途中にいらない場面があるときだけ。例 0:25-0:30)",
    "sound": "(「消す」か「残す」)",
    "sound_fast": "(録画を速くしたので、「残す」は選べません)",
    "bgm": "(曲のファイル名か「なし」)",
}


@dataclass
class Line:
    """指示ファイルの1行。"""
    no: int
    raw: str
    text: str = ""
    start: float = None
    end: float = None
    status: str = "ok"
    # 推測して読んだときに、どう読んだかを書き直した行
    reading: str = ""


@dataclass
class Parsed:
    captions: list = field(default_factory=list)
    views: list = field(default_factory=list)
    cuts: list = field(default_factory=list)
    memo: list = field(default_factory=list)
    sound: list = field(default_factory=list)
    bgm: list = field(default_factory=list)
    font: list = field(default_factory=list)
    # 見出しの外などにあって、どこにも入らない行 [(Line, 理由)]
    strays: list = field(default_factory=list)
    sections: set = field(default_factory=set)


# ---------------------------------------------------------------- 時刻を読む

_DASH = r"[-‐‑‒–—―−ー〜~→]"
_ONE = r"(?:\d{1,2}:)?\d{1,3}:\d{2}(?:\.\d+)?"
_EXACT = re.compile(rf"^({_ONE})(?:-({_ONE}))?$")
# 崩れた書き方: 0;18、0.18、0:5、1分5秒、18秒
_LOOSE_ONE = r"(?:\d{1,2}[:;.,]\d{1,2}[:;]\d{1,2}|\d{1,3}\s?分\s?\d{1,2}\s?秒|\d{1,4}\s?秒|\d{1,3}\s?分|\d{1,3}[:;.,'´`]{1,2}\d{1,2}(?:\.\d+)?)"
_LOOSE = re.compile(
    rf"^(?:[・•●○■◆*+>-]\s*)?[(\[「<]?\s*({_LOOSE_ONE})(?:\s*(?:{_DASH}|から)+\s*({_LOOSE_ONE})?)?(?:まで)?\s*[)\]」>]?"
)


def _seconds(text: str) -> float | None:
    """1つの時刻を秒にする。秒の部分が60以上なら None。"""
    parts = text.split(":")
    values = [float(p) for p in parts]
    if values[-1] >= 60 or (len(values) == 3 and values[1] >= 60):
        return None
    total = 0.0
    for value in values:
        total = total * 60 + value
    return total


def _loose_seconds(text: str) -> float:
    text = text.replace(" ", "")
    match = re.match(r"^(?:(\d+)分)?(?:(\d+)秒)?$", text)
    if match and (match.group(1) or match.group(2)):
        return int(match.group(1) or 0) * 60 + int(match.group(2) or 0)
    if re.match(r"^\d+\.\d$", text):
        return float(text)
    fraction = 0.0
    if ":" in text and re.search(r"\.\d+$", text):
        text, _, tail = text.rpartition(".")
        fraction = float("0." + tail)
    total = 0.0
    for value in re.findall(r"\d+", text):
        total = total * 60 + int(value)
    return total + fraction


def read_line(no: int, raw: str) -> Line:
    """1行を「時刻、空白、内容」に分ける。内容の文字は、使う人が書いたまま変えない。"""
    body = raw.strip().lstrip("\u3000\ufeff").strip()
    line = Line(no=no, raw=raw.rstrip("\r\n"))
    if not body:
        return line
    pieces = re.split(r"\s+", body, maxsplit=1)
    token = re.sub(_DASH, "-", nfkc(pieces[0]))
    rest = pieces[1] if len(pieces) > 1 else ""
    exact = _EXACT.match(token)
    if exact:
        start = _seconds(exact.group(1))
        end = _seconds(exact.group(2)) if exact.group(2) else None
        broken = start is None or (exact.group(2) and end is None)
        # 「0:36 - 0:50 文章」のように、範囲の間に空白がある行
        spaced = re.match(rf"^{_DASH}+\s*[\d０-９]", rest) if not exact.group(2) else None
        if not broken and not spaced:
            line.start, line.end, line.text = start, end, rest
            return line
    return _read_loosely(line, body)


def _read_loosely(line: Line, body: str) -> Line:
    # 1文字ずつ半角にして、元の文章のどこまでが時刻だったかを数えられるようにする
    narrow, origin = "", []
    for index, char in enumerate(body):
        for piece in nfkc(char):
            narrow += piece
            origin.append(index)
    match = _LOOSE.match(narrow)
    # 「0.5倍で見せる」のような文章を時刻と取り違えないよう、点で区切る書き方は後ろに空白があるときだけ
    if match and re.match(r"^\d+[.,]\d+$", match.group(1)) and narrow[match.end(1):match.end(1) + 1].strip():
        match = None
    if not match:
        line.status, line.text = "untimed", body
        return line
    stop = origin[match.end()] if match.end() < len(origin) else len(body)
    line.start = _loose_seconds(match.group(1))
    if match.group(2):
        line.end = _loose_seconds(match.group(2))
    rest = body[stop:]
    line.text = re.sub(r"^[\s:;.,、。：；]+", "", rest).strip()
    line.status = "loose"
    line.reading = write_line(line.start, line.end, line.text)
    return line


def write_line(start: float, end: float | None, text: str) -> str:
    when = fmt_time(start, tenths=True)
    if end is not None:
        when += "-" + fmt_time(end, tenths=True)
    return f"{when} {text}".rstrip()


# ---------------------------------------------------------------- 見出しを読む

_HEADING = re.compile(r"^\s*[【\[［〔]\s*([^】\]］〕]*?)\s*[】\]］〕](.*)$")


def read_heading(raw: str) -> tuple | None:
    """見出しの行なら (種類, 見出しの後ろの文章) を返す。知らない見出しの種類は None。"""
    match = _HEADING.match(raw.strip())
    if not match:
        # 閉じる括弧を消してしまった見出し
        match = re.match(r"^\s*【\s*(場面メモ|字幕のフォント|字幕|見せ方|カット|元の音|BGM|ＢＧＭ)(.*)$", raw.strip())
        if not match:
            return None
    name = re.sub(r"\s", "", nfkc(match.group(1)))
    kind = {k.upper(): v for k, v in {**SECTIONS, **ALIASES}.items()}.get(name.upper())
    if kind is None and not raw.strip().startswith(("【", "［", "[")):
        return None
    return kind, match.group(2).strip()


def _after_hint(tail: str) -> tuple:
    """見出しの横の (説明) と、その後ろに書かれた内容を分ける。"""
    if not tail.startswith(("(", "（")):
        return "", tail
    depth = 0
    for index, char in enumerate(tail):
        if char in "(（":
            depth += 1
        elif char in ")）":
            depth -= 1
            if depth == 0:
                return tail[:index + 1], tail[index + 1:].strip()
    return tail, ""


def parse(text: str) -> Parsed:
    result = Parsed()
    current, inside = None, False
    known_hints = {nfkc(h).replace(" ", "") for h in HINTS.values()}
    known_preamble = {nfkc(p).strip() for p in PREAMBLE}
    for no, raw in enumerate(text.splitlines(), 1):
        if not raw.strip().strip("\u3000\ufeff"):
            continue
        # 前書きの2行目は【字幕】で始まるので、見出しと取り違えないように先に見る
        if not inside and nfkc(raw).strip().lstrip("\ufeff") in known_preamble:
            continue
        heading = read_heading(raw)
        if heading:
            current, tail = heading
            inside = True
            if current is None:
                result.strays.append((Line(no, raw, raw.strip(), status="untimed"), "知らない見出し"))
                continue
            result.sections.add(current)
            hint, content = _after_hint(tail)
            if hint and nfkc(hint).replace(" ", "") not in known_hints and not content:
                if re.search(r"\.(mp3|wav|m4a|aac|flac|ogg|opus)\b", hint, re.I) or (
                        current == "captions" and re.search(r"\d[:：]\d\d", hint)):
                    content = hint[1:-1].strip()
            if content:
                _put(result, current, no, content)
            continue
        if not inside:
            if raw.strip().startswith(PLACE_LINE.strip()):
                continue
            result.strays.append((read_line(no, raw), "見出しより前"))
            continue
        if current is None:
            result.strays.append((read_line(no, raw), "知らない見出しの中"))
            continue
        _put(result, current, no, raw)
    return result


def _put(result: Parsed, section: str, no: int, raw: str) -> None:
    if section in ("sound", "bgm", "font"):
        getattr(result, section).append(Line(no, raw, raw.strip()))
    else:
        getattr(result, section).append(read_line(no, raw))


# ---------------------------------------------------------------- 書く

def template(folder: str, scenes: list, views: list, sound: str | None) -> str:
    """ひな形を作る。sound は None(音なし)、mute、fast(速くしたので残せない)。"""
    out = PREAMBLE + [f"{PLACE_LINE}{folder})", ""]
    out.append(f"【{NAMES['memo']}】{HINTS['memo']}")
    out += [write_line(s["start"], s["end"], s["memo"]) for s in scenes]
    out += ["", f"【{NAMES['captions']}】{HINTS['captions']}"]
    out += [f"{fmt_time(s['start'], tenths=True)} " for s in scenes]
    out += ["", f"【{NAMES['font']}】{HINTS['font']}", "ゴシック体"]
    out += ["", f"【{NAMES['views']}】{HINTS['views']}"]
    out += views
    out += ["", f"【{NAMES['cuts']}】{HINTS['cuts']}", ""]
    if sound:
        out.append(f"【{NAMES['sound']}】{HINTS['sound_fast' if sound == 'fast' else 'sound']}")
        out += ["消す", ""]
    out += [f"【{NAMES['bgm']}】{HINTS['bgm']}", "なし", ""]
    return "\n".join(out)


def _heading_kind(raw: str) -> str | None:
    if nfkc(raw).strip().lstrip("\ufeff") in {nfkc(p).strip() for p in PREAMBLE}:
        return None
    heading = read_heading(raw)
    if heading is None:
        return None
    return heading[0] or "unknown"


def replace_section(text: str, section: str, body: list) -> str:
    """1つの見出しの中身だけを入れ替える。ほかの行は1文字も変えない。"""
    lines = text.splitlines(keepends=True)
    newline = "\r\n" if "\r\n" in text else "\n"
    first = next((i for i, raw in enumerate(lines) if _heading_kind(raw) == section), None)
    block = [entry + newline for entry in body]
    if first is None:
        if lines and not lines[-1].endswith(("\n", "\r")):
            lines[-1] += newline
        return "".join(lines) + newline + f"【{NAMES[section]}】{HINTS[section]}{newline}" + "".join(block)
    if not lines[first].endswith(("\n", "\r")):
        lines[first] += newline
    last = next((i for i in range(first + 1, len(lines)) if _heading_kind(lines[i])), len(lines))
    if last < len(lines):
        block.append(newline)
    return "".join(lines[:first + 1] + block + lines[last:])


def replace_lines(text: str, edits: dict) -> str:
    """行番号を指定して入れ替える。edits は {行番号: [新しい行, ...]}。"""
    lines = text.splitlines(keepends=True)
    newline = "\r\n" if "\r\n" in text else "\n"
    out = []
    for no, raw in enumerate(lines, 1):
        if no in edits:
            heading = read_heading(raw) if _heading_kind(raw) else None
            if heading:
                # 見出しと同じ行に内容が書いてあるときは、見出しを残して内容だけを入れ替える
                hint, content = _after_hint(heading[1])
                kept = raw.rstrip()
                kept = kept[:len(kept) - len(content)].rstrip() if content else kept
                out.append(kept + newline)
            out += [entry + newline for entry in edits[no]]
        else:
            out.append(raw)
    return "".join(out)

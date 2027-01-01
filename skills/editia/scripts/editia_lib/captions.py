"""字幕の、読む時間、改行、置く場所を決める。

言葉の切れ目と漢字の読みは、スクリプトには分からない。AIが captions.json に書き、
スクリプトは「元の文章と1文字も違わないか」を確かめてから使う。
"""
from __future__ import annotations

import re

from .common import RULES, canvas_of, nfkc, scale_of, scaled
from .fonts import Font

CAP = RULES["caption"]
SIDE = RULES["side_by_side"]

_SMALL = set("ゃゅょぁぃぅぇぉゎャュョァィゥェォヮ")
_KANA = re.compile(r"[ぁ-ゖァ-ヺー]")
_MARKS = re.compile(r"[\s\u3000、。，．・…‥!?！？「」『』（）()【】\[\]〈〉《》〜~～\-―—:：;；,.♪♡♥★☆※'\"“”‘’/／]")


def is_kana_only(text: str) -> bool:
    return all(_KANA.match(c) or _MARKS.match(c) for c in nfkc(text))


def count_mora(reading: str) -> int | None:
    """かなの読みの音数。「きゃ」は1音、「っ」「ん」「ー」は1音ずつ。かな以外があれば None。"""
    total = 0
    for char in nfkc(reading):
        if char in _SMALL or _MARKS.match(char):
            continue
        if not _KANA.match(char):
            return None
        total += 1
    return total


def rough_mora(text: str) -> float:
    """読みが分からない文章の、音数の見当。漢字1文字を2音と数える。"""
    total = 0.0
    for char in nfkc(text):
        if _KANA.match(char):
            total += 0 if char in _SMALL else 1
        elif not _MARKS.match(char):
            total += 2
    return total


def seconds_to_read(mora: int) -> float:
    return max(CAP["min_seconds"], mora / CAP["mora_per_second"] + CAP["extra_seconds"])


def words_for(text: str, words: dict) -> dict:
    """captions.json から、この字幕の読みと区切りを取り出す。足りなければ problem に理由を入れる。"""
    entry = words.get(text) or {}
    reading = entry.get("reading") or (text if is_kana_only(text) else "")
    phrases = entry.get("phrases") or []
    found = {"reading": reading, "phrases": phrases, "mora": None, "problem": ""}
    if not reading:
        found["problem"] = "読み(reading)が空です" if phrases else "読み(reading)と区切り(phrases)が空です"
        return found
    mora = count_mora(reading)
    if mora is None:
        found["problem"] = "読み(reading)に、かな以外の文字があります"
        return found
    kana = sum(1 for c in nfkc(text) if _KANA.match(c) and c not in _SMALL)
    others = sum(1 for c in nfkc(text) if "一" <= c <= "鿿" or c.isalnum() and not _KANA.match(c))
    if mora < kana * 0.8 + others * 0.4:
        found["problem"] = "読み(reading)が、文章に比べて短すぎます"
        return found
    if not phrases:
        found["problem"] = "区切り(phrases)が空です"
        return found
    if "".join(phrases) != text:
        found["problem"] = "区切り(phrases)をつないでも、元の文章と同じになりません"
        return found
    found["mora"] = mora
    return found


# ---------------------------------------------------------------- 置く場所

def voice_remains(whole: float, left: float, cut_start: bool) -> bool:
    """カットで短くなった声の字幕(whole 秒のうち left 秒)を、まだ出すか。

    声が終わった後も少し長く出しているので、始まりをカットした残りが短ければ、声のない字幕になっている。
    """
    rule = RULES["voice"]
    return left > 0 and left + 1e-6 >= min(whole, rule["linger_seconds"] + rule["join_seconds"] if cut_start else 0.3)


def side_layout(form, width: int, height: int) -> dict:
    """並べる見せ方の、全体図の場所(overview)と、拡大した絵の場所(main)。[左, 上, 右, 下]"""
    canvas_w, canvas_h = canvas_of(form)
    tall = canvas_h > canvas_w
    name, across, down, unit = scale_of(form, "portrait" if tall else "landscape")
    rule, margin = SIDE[name], scaled(SIDE["margin"], unit)
    max_w, max_h = rule["overview_max"]
    scale = min(max_w * across / width, max_h * down / height)
    ow, oh = round(width * scale), round(height * scale)
    if tall:
        left, top = round((canvas_w - ow) / 2), round(rule["overview_top"] * down)
        edge = round(top + oh + margin)
        panel, main = [0, 0, canvas_w, edge], [0, edge, canvas_w, canvas_h]
    else:
        edge = round(canvas_w - ow - margin * 2)
        left, top = round(edge + margin), round((canvas_h - oh) / 2)
        panel, main = [edge, 0, canvas_w, canvas_h], [0, 0, edge, canvas_h]
    return {"overview": [left, top, left + ow, top + oh], "overview_scale": scale,
            "panel": panel, "main": main}


def caption_area(form, position: str, side: dict = None) -> dict:
    """字幕を置く場所。side があれば(並べる見せ方なら)、全体図に重ならない場所にする。"""
    canvas_w, _ = canvas_of(form)
    name, across, down, unit = scale_of(form)
    rule = CAP[name]
    center, max_width, top = canvas_w / 2, scaled(rule["max_width"], across), scaled(rule["top_edge"], down)
    if side:
        main = side["main"]
        center = (main[0] + main[2]) / 2
        max_width = min(max_width, main[2] - main[0] - scaled(120, unit))
        top = max(top, main[1] + scaled(40, unit))
    return {"center": center, "max_width": max_width, "size": scaled(rule["size"], unit),
            "outline": scaled(rule["outline"], unit), "position": position,
            "edge": scaled(rule["bottom_edge"], down) if position == "bottom" else top}


def block_middle(area: dict, lines: int) -> float:
    """字幕のかたまりの、真ん中の高さ。下に置くときは下の端、上に置くときは上の端をそろえる。"""
    half = area["size"] * CAP["line_height"] * lines / 2
    return area["edge"] - half if area["position"] == "bottom" else area["edge"] + half


# ---------------------------------------------------------------- 改行

def _fits(text: str, font: Font, area: dict) -> bool:
    return font.width(text, area["size"]) + area["outline"] * 2 <= area["max_width"]


def _ends_softly(text: str) -> bool:
    return text.rstrip().endswith(("、", "。", "!", "?", "！", "？", "…", ",", "."))


def break_lines(phrases: list, font: Font, area: dict) -> list | None:
    """区切りの所だけで改行する。1行か2行に入らなければ None。"""
    whole = "".join(phrases).strip()
    if _fits(whole, font, area):
        return [whole]
    best = None
    for cut in range(1, len(phrases)):
        first, second = "".join(phrases[:cut]).strip(), "".join(phrases[cut:]).strip()
        if not first or not second or not (_fits(first, font, area) and _fits(second, font, area)):
            continue
        a, b = font.width(first, area["size"]), font.width(second, area["size"])
        cost = abs(a - b) - (area["size"] * 4 if _ends_softly(first) else 0)
        if best is None or cost < best[0]:
            best = (cost, [first, second])
    return best[1] if best else None


def split_phrases(phrases: list, font: Font, area: dict) -> list | None:
    """2行に入らない文章を、続けて出す何枚かに分ける。文章は1文字も減らさない。"""
    count = len(phrases)
    best = [None] * (count + 1)
    best[count] = (0, [])
    for start in range(count - 1, -1, -1):
        for end in range(start + 1, count + 1):
            if best[end] is None or break_lines(phrases[start:end], font, area) is None:
                continue
            size = font.width("".join(phrases[start:end]), area["size"])
            soft = 0 if end == count or _ends_softly(phrases[end - 1]) else area["size"] * 6
            # 枚数が少なく、長さがそろい、句読点で分かれる分け方を選ぶ
            cost = best[end][0] + 100_000 + size * size / 2000 + soft
            if best[start] is None or cost < best[start][0]:
                best[start] = (cost, [phrases[start:end]] + best[end][1])
    return best[0][1] if best[0] else None

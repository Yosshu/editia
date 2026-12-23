"""見せ方(全体、寄る、並べる)から、絵の位置と大きさを決める。

view は {"x", "y", "scale"}。scale は「完成動画のpx ÷ 録画のpx」、x と y は画面の真ん中からの
ずれ(px)。video-editor の「X、Y、拡大率」と同じ意味なので、そのまま書き出せる。
"""
from __future__ import annotations

import re

from .captions import CAP, side_layout
from .common import RULES, nfkc

VIEW = RULES["view"]


def fit_scale(orientation: str, width: int, height: int) -> float:
    canvas_w, canvas_h = RULES["canvas"][orientation]
    return min(canvas_w / width, canvas_h / height)


def largest_scale(orientation: str, width: int, height: int) -> float:
    """これより拡大すると、ぼやけて見える大きさ。"""
    fit = fit_scale(orientation, width, height)
    return max(fit, min(fit * VIEW["max_zoom"], VIEW["max_enlarge"]))


def _focus(orientation: str, position: str, area: list, loose: int = 0) -> list:
    """描いている場所を入れたい範囲。

    loose が 0 なら、字幕やアプリのボタンと重なる所を除く。1 なら字幕と、2 ならアプリの
    説明文が出る所とも、重なってよいことにする。
    """
    rule = CAP[orientation]
    text = 0 if loose else rule["size"] * CAP["line_height"] * CAP["max_lines"] + 30
    if orientation == "portrait":
        top, bottom = VIEW["safe_top_portrait"], VIEW["safe_bottom_portrait"]
        if loose == 2:
            bottom = VIEW["loose_bottom_portrait"]
            if area[1]:
                # 上に全体図がある分だけ絵が下がり、字幕が絵の真ん中に来てしまうので、控えめにする
                bottom = (VIEW["safe_bottom_portrait"] + bottom) / 2
    else:
        edge = VIEW["safe_edge_landscape"]
        top, bottom = edge, RULES["canvas"][orientation][1] - edge
    if not loose and position == "bottom":
        bottom = min(bottom, rule["bottom_edge"] - text)
    elif not loose:
        top = max(top, max(rule["top_edge"], area[1] + 40 if area[1] else 0) + text)
    top, bottom = max(top, area[1] + 20), min(bottom, area[3] - 20)
    if bottom - top < 200:
        top, bottom = area[1], area[3]
    return [area[0], top, area[2], bottom]


def _along(size: float, box_center: float, scale: float, focus: tuple, area: tuple, middle: float) -> float:
    """1つの軸について、絵の真ん中を画面の真ん中からどれだけずらすかを決める。"""
    drawn = size * scale
    area_middle = (area[0] + area[1]) / 2
    if drawn <= area[1] - area[0] + 0.5:
        return area_middle - middle
    wanted = (focus[0] + focus[1]) / 2 - (box_center - size / 2) * scale
    # 絵の端が範囲の内側に来て、余白が見えないようにする
    low, high = area[1] - drawn / 2, area[0] + drawn / 2
    return min(max(wanted, low), high) - middle


def compute(mode: str, box: list | None, orientation: str, width: int, height: int, position: str) -> dict:
    """mode は A(全体)、B(寄る)、C(並べる)。box は録画の中の場所 [左, 上, 右, 下] を % で。"""
    canvas_w, canvas_h = RULES["canvas"][orientation]
    fit = fit_scale(orientation, width, height)
    if mode == "A" or (mode == "B" and not box):
        return {"x": 0.0, "y": 0.0, "scale": fit}
    area = [0, 0, canvas_w, canvas_h]
    lowest, highest = fit, largest_scale(orientation, width, height)
    if mode == "C":
        area = side_layout(orientation, width, height)["main"]
        cover = max((area[2] - area[0]) / width, (area[3] - area[1]) / height)
        lowest = min(cover, max(highest, fit))
        highest = max(highest, lowest)
    left, top, right, bottom = box or [0, 0, 100, 100]
    box_w = max(1.0, (right - left) / 100 * width * VIEW["box_margin"])
    box_h = max(1.0, (bottom - top) / 100 * height * VIEW["box_margin"])
    # まず、字幕と重ならないように寄る。それでほとんど大きくならないなら、少し重なってもよいことにする
    for loose in range(1 if mode == "C" and orientation == "portrait" else 0, 3):
        focus = _focus(orientation, position, area, loose)
        scale = min((focus[2] - focus[0]) / box_w, (focus[3] - focus[1]) / box_h)
        scale = min(max(scale, lowest), highest)
        if scale >= min(highest, fit * VIEW["worth_zoom"]):
            break
    # 絵の外の余白が、画面の端に細く残るくらいなら、余白がなくなるまで大きくする
    cover = max((area[2] - area[0]) / width, (area[3] - area[1]) / height)
    if fit * 1.05 < scale < cover <= highest and box_w * cover <= area[2] - area[0] and box_h * cover <= area[3] - area[1]:
        scale = cover
    return {
        "x": _along(width, (left + right) / 200 * width, scale, (focus[0], focus[2]), (area[0], area[2]), canvas_w / 2),
        "y": _along(height, (top + bottom) / 200 * height, scale, (focus[1], focus[3]), (area[1], area[3]), canvas_h / 2),
        "scale": scale,
    }


def gain(box: list, orientation: str, width: int, height: int, position: str) -> float:
    """その場所に寄ると、全体を映すときの何倍に見えるか。"""
    return compute("B", box, orientation, width, height, position)["scale"] / fit_scale(orientation, width, height)


def visible_box(mode: str, view: dict, orientation: str, width: int, height: int) -> list:
    """その見せ方で、録画のどこが画面に映るか。[左, 上, 右, 下] の %。"""
    canvas_w, canvas_h = RULES["canvas"][orientation]
    area = side_layout(orientation, width, height)["main"] if mode == "C" else [0, 0, canvas_w, canvas_h]
    left = (area[0] - canvas_w / 2 - view["x"]) / view["scale"] + width / 2
    right = (area[2] - canvas_w / 2 - view["x"]) / view["scale"] + width / 2
    top = (area[1] - canvas_h / 2 - view["y"]) / view["scale"] + height / 2
    bottom = (area[3] - canvas_h / 2 - view["y"]) / view["scale"] + height / 2
    return [
        max(0.0, left / width * 100), max(0.0, top / height * 100),
        min(100.0, right / width * 100), min(100.0, bottom / height * 100),
    ]


# ---------------------------------------------------------------- 指示ファイルの言葉

def write(mode: str, place: str | None) -> str:
    """見せ方を、指示ファイルに書く言葉にする。"""
    if mode == "B" and place:
        return f"{place}に寄る"
    if mode == "C":
        return f"{place}と全体を並べる" if place else "並べる"
    return "全体"


_WORDS = re.compile(
    r"(を|に|へ|と|の|で|だけ|する|して|した|ください|大きく|拡大|アップ|ズーム|寄る|寄って|寄せる|寄り|寄せて"
    r"|ならべる|ならべて|並べる|並べて|並べ|映す|映して|見せる|見せて|全体図|全体|全部|画面|描いている場所|場所|[\s。、])+$")


def read(text: str, places: dict) -> dict:
    """見せ方の1行を読む。{"mode", "places", "unknown"} を返す。読めなければ mode は None。"""
    plain = nfkc(text).strip()
    found = []
    # 「全体」の中の「体」を、場所の名前と取り違えない
    left = plain if any("全体" in nfkc(name) for name in places) else plain.replace("全体", "  ")
    for name in sorted(places, key=len, reverse=True):
        if nfkc(name) in left:
            found.append(name)
            left = left.replace(nfkc(name), " ")
    if plain.upper() in ("A", "B", "C"):
        return {"mode": plain.upper(), "places": [], "unknown": ""}
    if "並べ" in plain or "ならべ" in plain:
        mode = "C"
    elif re.search(r"寄|アップ|拡大|ズーム|大きく", plain):
        mode = "B"
    elif re.search(r"全体|全部|引き|引く|ぜんたい", plain):
        mode = "A"
    elif found:
        mode = "B"
    else:
        return {"mode": None, "places": [], "unknown": plain}
    unknown = ""
    if mode in "BC" and not found:
        rest = plain
        while True:
            shorter = _WORDS.sub("", rest)
            if shorter == rest:
                break
            rest = shorter
        unknown = rest.strip(" 、。・")
        if unknown in ("描いている所", "描いているところ", "今描いている所", "全体"):
            unknown = ""
    if mode == "B" and not found and unknown == "" and "全体" in plain:
        mode = "A"
    return {"mode": mode, "places": found if mode != "A" else [], "unknown": unknown}


def union(boxes: list) -> list:
    return [min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes)]

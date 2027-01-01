"""見るための画像を作る所と、どこが動いているかの見当を付ける所。"""
from __future__ import annotations

import math
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import captions as cap
from . import fonts, media, render, view
from .common import FPS, RULES, canvas_of, fmt_time, form_of, scale_of
from .fonts import Font

INK, PAPER, SOFT, ACCENT, CARD = "#222222", "#f7f5f0", "#777777", "#ff8a00", "#b9d8e8"


def _grab_many(info: dict, jobs: list, folder: Path, w: int, h: int) -> None:
    """何枚ものコマを並行して取り出す。jobs は [(時刻, ファイル名)]。"""
    chain = f"scale={w}:{h}:flags=area"
    with ThreadPoolExecutor(max_workers=4) as pool:
        for done in [pool.submit(media.grab, info, at, folder / name, chain) for at, name in jobs]:
            done.result()


def contact_sheet(info: dict, times: list, target: Path, font: Font, offset: float = 0.0,
                  boxes: list = None, notes: list = None, columns: int = 0, cell: int = 360) -> Path:
    """時刻を付けたコマを並べた1枚。offset は、画像に書く時刻の0秒に当たる、動画の中の秒。"""
    w, h = render.cell_size(info["width"], info["height"], cell, cell)
    if not columns:
        columns = min(len(times), max(2, min(8, 1800 // (w + 12))))
    label = 34
    rows = render.rows_needed(len(times), columns)
    width, height = columns * (w + 12) + 12, rows * (h + label + 12) + 12
    with media.workspace() as folder:
        pen = render.TextPen(folder, font)
        _grab_many(info, [(at, f"c{i}.png") for i, at in enumerate(times)], folder, w, h)
        pictures, filters = [], []
        for index, at in enumerate(times):
            x = 12 + index % columns * (w + 12)
            y = 12 + index // columns * (h + label + 12)
            pictures.append((f"c{index}.png", x, y + label))
            text = fmt_time(at - offset, tenths=True) + (f"  {notes[index]}" if notes else "")
            filters.append(pen.line(text, str(x), y + label / 2, 24, INK))
            if boxes and boxes[index]:
                filters.append(render.box_filter(boxes[index], x, y + label, w, h))
        return render.compose(folder, width, height, PAPER, pictures, filters, target)


def _framed(info: dict, view: dict, canvas: tuple, w: int, h: int) -> str:
    """トリミング、拡大、位置を反映して、画面(canvas)に映る所だけを w×h に描く指定。"""
    k = w / canvas[0]
    a, b, c, d = view["box"]
    sw = max(2, round(info["width"] * (c - a) / 100 * view["sx"] * view["scale"] / 100 * k))
    sh = max(2, round(info["height"] * (d - b) / 100 * view["sy"] * view["scale"] / 100 * k))
    before = f"crop=iw*{(c - a) / 100:.5f}:ih*{(d - b) / 100:.5f}:iw*{a / 100:.5f}:ih*{b / 100:.5f}," if view["box"] != [0, 0, 100, 100] else ""
    before += ("hflip," if view["flip_x"] else "") + ("vflip," if view["flip_y"] else "")
    left, top = round(w / 2 + view["x"] * k - sw / 2), round(h / 2 + view["y"] * k - sh / 2)
    # 画面の外へ出ていても、最低2画素は残して ffmpeg を止めない
    left, top = min(max(left, 2 - sw), w - 2), min(max(top, 2 - sh), h - 2)
    cw, ch = min(sw + min(left, 0), w - max(left, 0)), min(sh + min(top, 0), h - max(top, 0))
    return (f"{before}scale={sw}:{sh}:flags=area,format=rgb24,crop={cw}:{ch}:{max(0, -left)}:{max(0, -top)}:exact=1,"
            f"pad={w}:{h}:{max(0, left)}:{max(0, top)}:color=0x1e1e20")


def timeline_sheet(shots: list, canvas: tuple, target: Path, font: Font, cell: int = 360) -> Path:
    """編集画面での見え方を、時刻の順に並べた1枚。shots は [(素材, 素材の中の秒, 書く文字, 位置と拡大)]。"""
    w, h = render.cell_size(*canvas, cell, cell)
    columns = min(len(shots), max(2, min(8, 1800 // (w + 12))))
    label = 34
    width = columns * (w + 12) + 12
    height = render.rows_needed(len(shots), columns) * (h + label + 12) + 12
    with media.workspace() as folder:
        pen = render.TextPen(folder, font)
        pictures, filters = [], []
        for index, (_, _, text, _) in enumerate(shots):
            x = 12 + index % columns * (w + 12)
            y = 12 + index // columns * (h + label + 12)
            pictures.append((f"c{index}.png", x, y + label))
            filters.append(pen.line(text, str(x), y + label / 2, 24, INK))
        with ThreadPoolExecutor(max_workers=4) as pool:
            for done in [pool.submit(media.grab, info, at, folder / f"c{index}.png", _framed(info, view, canvas, w, h))
                         for index, (info, at, _, view) in enumerate(shots)]:
                done.result()
        return render.compose(folder, width, height, PAPER, pictures, filters, target)


def grid_frame(info: dict, at: float, target: Path, font: Font, box: list = None, offset: float = 0.0) -> Path:
    """場所を % で読めるように、10% ごとの線を引いた1コマ。"""
    w, h = render.cell_size(info["width"], info["height"], 1200, 1200)
    edge = 50
    with media.workspace() as folder:
        pen = render.TextPen(folder, font)
        _grab_many(info, [(at, "c.png")], folder, w, h)
        filters = [pen.line(f"{fmt_time(at - offset, True)}  左右と上下の位置(%)", str(edge), 14, 20, INK)]
        for step in range(0, 101, 10):
            x, y = edge + round(w * step / 100), edge + round(h * step / 100)
            strong = "0.85" if step % 50 == 0 else "0.45"
            filters.append(f"drawbox=x={min(x, edge + w - 2)}:y={edge}:w=2:h={h}:color=0xff2d78@{strong}:t=fill")
            filters.append(f"drawbox=x={edge}:y={min(y, edge + h - 2)}:w={w}:h=2:color=0xff2d78@{strong}:t=fill")
            filters.append(pen.line(str(step), f"{x}-text_w/2", edge - 12, 18, INK))
            filters.append(pen.line(str(step), "8", y, 18, INK))
        if box:
            filters.append(render.box_filter(box, edge, edge, w, h, "#00a2ff", 6))
        return render.compose(folder, w + edge + 12, h + edge + 12, PAPER, [("c.png", edge, edge)], filters, target)


# ---------------------------------------------------------------- 動いている場所の見当

def _changed(a: bytes, b: bytes, limit: int) -> list:
    return [i for i, (p, q) in enumerate(zip(a, b)) if p - q > limit or q - p > limit]


def _bounds(columns: list, rows: list) -> list | None:
    """変わった所の9割以上が入る四角。はしの小さな変化に引っぱられないようにする。"""
    total = sum(columns)
    if total < 3:
        return None

    def edges(line: list) -> tuple:
        spare, low, high = total * 0.03, 0, len(line) - 1
        gone = line[low]
        while gone <= spare and low < high:
            low += 1
            gone += line[low]
        gone = line[high]
        while gone <= spare and high > low:
            high -= 1
            gone += line[high]
        return low, high + 1

    x0, x1 = edges(columns)
    y0, y1 = edges(rows)
    width, height = len(columns), len(rows)
    return [x0 / width * 100, y0 / height * 100, x1 / width * 100, y1 / height * 100]


def _split_scenes(parts: list, shortest: int) -> list:
    """区切りをまとめて場面にする。「長さ × 動いた範囲の広さ」の合計が小さくなる分け方を選ぶ。

    同じ所が動いている間はまとめ、別の所に移ったら分ける。画面いっぱいが動いている間は、
    分けても範囲が狭くならないので、1つのままになる。
    """
    count = len(parts)
    best = [(0.0, 0)] + [(float("inf"), 0)] * count
    for begin in range(count):
        if best[begin][0] == float("inf"):
            continue
        columns, rows = [0] * len(parts[0]["columns"]), [0] * len(parts[0]["rows"])
        for end in range(begin + 1, count + 1):
            columns = [p + q for p, q in zip(columns, parts[end - 1]["columns"])]
            rows = [p + q for p, q in zip(rows, parts[end - 1]["rows"])]
            if end - begin < shortest and not (begin == 0 and end == count):
                continue
            box = _bounds(columns, rows)
            spread = max(box[2] - box[0], box[3] - box[1]) / 100 if box else 0.3
            cost = best[begin][0] + (end - begin) / count * spread + 0.04
            if cost < best[end][0]:
                best[end] = (cost, begin)
    out, end = [], count
    while end > 0:
        begin = best[end][1]
        out.insert(0, (begin, end))
        end = begin
    return out


def still_tail(info: dict, start: float, length: float) -> float:
    """終わりの何秒間、絵が変わっていないか(最大4秒まで調べる)。"""
    span = min(4.0, length)
    shots, width, height = media.gray_frames(info, start + length - span, span, 4, 96)
    last, count = shots[-1], 0
    for shot in reversed(shots[:-1]):
        if len(_changed(shot, last, 14)) > width * height * 0.002:
            break
        count += 1
    return min(span, count / 4)


def analyze(info: dict, start: float, length: float) -> dict:
    """前後のコマの違いから、「いつ、どこが動いていたか」の見当を付ける。"""
    count = max(24, min(300, int(length * 4)))
    rate = count / length
    shots, width, height = media.gray_frames(info, start, length, rate, 96)
    size = width * height
    steps, wide = [], []
    for before, after in zip(shots, shots[1:]):
        found = _changed(before, after, 14)
        steps.append(found)
        wide.append(len(found) > size * 0.35)
    # 短い区切りごとに変わった所を集め、似た場所が続く間は1つの場面にまとめる
    span = max(1, round(max(0.5, length / 80) * rate))
    pieces = []
    for begin in range(0, len(steps), span):
        piece = {"from": begin, "to": min(begin + span, len(steps)), "columns": [0] * width, "rows": [0] * height, "spots": set()}
        for index in range(piece["from"], piece["to"]):
            if wide[index]:
                continue
            for spot in steps[index]:
                piece["columns"][spot % width] += 1
                piece["rows"][spot // width] += 1
            piece["spots"].update(steps[index])
        pieces.append(piece)
    shortest = max(1, math.ceil(max(3.0, length * 0.08) * rate / span))
    parts = []
    for begin, end in _split_scenes(pieces, shortest):
        group = pieces[begin:end]
        parts.append({
            "from": group[0]["from"], "to": group[-1]["to"],
            "box": _bounds([sum(v) for v in zip(*(p["columns"] for p in group))], [sum(v) for v in zip(*(p["rows"] for p in group))]),
            "spots": set().union(*(p["spots"] for p in group)),
        })
    scenes = []
    for part in parts:
        first, last = shots[part["from"]], shots[min(part["to"], len(shots) - 1)]
        touched = len(part["spots"])
        stayed = len(set(_changed(first, last, 14)) & part["spots"])
        moving = sum(wide[part["from"]:part["to"]]) / max(1, part["to"] - part["from"])
        reasons = []
        if not part["box"]:
            reasons.append("ほとんど変化がない")
        if moving > 0.08:
            reasons.append("画面全体が動いている(画面の移動や拡大、手、カメラの動き)")
        if touched and stayed / touched < 0.45:
            reasons.append("変わった所が元に戻っている(手やカーソルの動きの可能性)")
        scenes.append({
            "start": round(part["from"] / rate, 1), "end": round(min(length, part["to"] / rate), 1),
            "box": [round(v) for v in part["box"]] if part["box"] else None,
            "sure": not reasons, "reasons": reasons,
        })
    scenes[-1]["end"] = round(length, 1)
    return {"scenes": scenes}


# ---------------------------------------------------------------- 見せ方の画像

NAMES = {"A": "A 全体を映す", "B": "B 見せたい所に寄る", "C": "C 拡大と全体図を並べる"}


def sample_plan(state: dict, info: dict, mode: str, box: list | None, font: Font) -> dict:
    """見本1枚分の設計図。"""
    form, position = form_of(state["shape"]), state.get("caption_position", "bottom")
    side = cap.side_layout(form, info["width"], info["height"])
    area = cap.caption_area(form, position, side if mode == "C" else None)
    return {
        "fps": FPS, "canvas": list(canvas_of(form)),
        "background": RULES["background"], "total": 1, "source": info, "side": side, "moves": [],
        "first_view": view.compute(mode, box, form, info["width"], info["height"], position),
        "panels": [{"from": 0, "to": 1, "fade_in": 0, "fade_out": 0}] if mode == "C" else [],
        "captions": [{"from": 0, "to": 1, "lines": ["字幕はここに出ます"], "center": area["center"],
                      "middle": cap.block_middle(area, 1), "size": area["size"], "outline": area["outline"]}],
    }


def layouts_image(state: dict, info: dict, target: Path, font: Font) -> Path:
    """上に見せ方A・B・Cの見本、下に「いつ、どこを映すか」を時間順に並べた1枚。"""
    scenes, shape = state["scenes"], state["shape"]
    form = form_of(shape)
    begin = shape["start"]
    width, pad = 1600, 40
    canvas_w, canvas_h = canvas_of(form)
    placed = [s for s in scenes if s.get("box") and s.get("place")] or [s for s in scenes if s.get("box")]

    def zoomed(scene: dict) -> float:
        return view.compute("B", scene["box"], form, info["width"], info["height"],
                            state.get("caption_position", "bottom"))["scale"]

    shown = max(placed, key=lambda s: (round(zoomed(s), 2), s["start"])) if placed else scenes[-1]
    at = begin + min(shape["content"] - 0.1, shown["start"] + max((shown["end"] - shown["start"]) * 0.85, shown["end"] - shown["start"] - 0.6))
    sample_w = (width - pad * 4) // 3
    sample_w, sample_h = render.cell_size(canvas_w, canvas_h, sample_w, 760)
    gap = (width - sample_w * 3) // 4
    most = 5 if info["width"] <= info["height"] else 4
    columns = render.rows_needed(len(scenes), render.rows_needed(len(scenes), most))  # 7個なら、5+2ではなく4+3に並べる
    cell_w = (width - pad * 2 - 20 * (columns - 1)) // columns
    cell_w, cell_h = render.cell_size(info["width"], info["height"], cell_w, 380)
    step = (width - pad * 2) // columns
    rows = render.rows_needed(len(scenes), columns)
    upper = 150
    # 字幕の文字の見本。選べるものが1つしかなければ出さない
    styles = fonts.available_styles()
    letters = upper + sample_h + 60
    lower = letters + (210 if len(styles) > 1 else 0)
    height = lower + 90 + rows * (cell_h + 90) + 20
    with media.workspace() as folder:
        pen = render.TextPen(folder, font)
        pictures = []
        filters = [pen.line("見せ方を選んでください", str(pad), 45, 38, INK)]
        for index, mode in enumerate("ABC"):
            plan = sample_plan(state, info, mode, shown.get("box"), font)
            name = render.render_still(plan, font, at, folder, f"big{mode}.png").name
            media.run(["-i", name, "-vf", f"scale={sample_w}:{sample_h}:flags=area", "-frames:v", "1", "-f", "image2", f"s{mode}.png"], cwd=folder)
            pen.count = max(pen.count, sum(1 for _ in folder.glob("t*.txt")))
            x = gap + index * (sample_w + gap)
            pictures.append((f"s{mode}.png", x, upper))
            best = state.get("recommend") == mode
            filters.append(pen.line(NAMES[mode], str(x), upper - 28, 28, ACCENT if best else INK))
            if best:
                filters.append(f"drawbox=x={x - 6}:y={upper - 6}:w={sample_w + 12}:h={sample_h + 12}:color={render._hex(ACCENT)}:t=6")
                filters.append(pen.line("おすすめ", f"{x + sample_w}-text_w", upper - 62, 26, ACCENT))
        if len(styles) > 1:
            filters.append(pen.line("字幕の文字も選べます", str(pad), letters + 10, 34, INK))
            card_w = (width - pad * 2 - 20 * 2) // 3
            for index, style in enumerate(styles):
                x, y = pad + index * (card_w + 20), letters + 74
                name = style + ("(おすすめ)" if style == fonts.GOTHIC else "")
                filters.append(pen.line(name, str(x), y - 20, 24, ACCENT if style == fonts.GOTHIC else INK))
                filters.append(f"drawbox=x={x}:y={y}:w={card_w}:h=84:color={render._hex(CARD)}:t=fill")
                sample = render.TextPen(folder, fonts.find_style(style), f"s{index}")
                rule = RULES["caption"][scale_of(form)[0]]
                filters.append(sample.line("こんな文字で出ます", f"{x + card_w // 2}-text_w/2", y + 42, 46,
                                           outline=rule["outline"] * 46 / rule["size"]))
        filters.append(pen.line("いつ、どこを映すか", str(pad), lower + 10, 34, INK))
        filters.append(pen.line("だいだい色の枠は、BとCで大きく映す所です。Aは、いつも全体を映します。", str(pad + 340), lower + 12, 22, SOFT))
        jobs = []
        for index, scene in enumerate(scenes):
            x = pad + index % columns * step
            y = lower + 90 + index // columns * (cell_h + 90)
            when = begin + min(shape["content"] - 0.1, scene["start"] + (scene["end"] - scene["start"]) * 0.8)
            jobs.append((when, f"n{index}.png"))
            pictures.append((f"n{index}.png", x, y))
            filters.append(pen.line(f"{index + 1}", str(x), y - 24, 32, ACCENT))
            filters.append(pen.line(f"{fmt_time(scene['start'], True)}-{fmt_time(scene['end'], True)}", str(x + 34 + 14 * (index > 8)), y - 24, 24, INK))
            place = scene.get("place") or "全体"
            filters.append(pen.line(_clip(f"{place}: {scene['memo']}" if place != "全体" else scene["memo"], font, 22, cell_w), str(x), y + cell_h + 20, 22, INK))
            if scene.get("box") and scene.get("place"):
                filters.append(render.box_filter(scene["box"], x, y, cell_w, cell_h))
        _grab_many(info, jobs, folder, cell_w, cell_h)
        return render.compose(folder, width, height, PAPER, pictures, filters, target)


def _clip(text: str, font: Font, size: float, limit: float) -> str:
    if font.width(text, size) <= limit:
        return text
    while text and font.width(text + "…", size) > limit:
        text = text[:-1]
    return text + "…"


# ---------------------------------------------------------------- 見直し用の一覧

def position_image(plans: list, target: Path, font: Font) -> Path:
    """字幕を置く場所の見本。plans は [(名前, 設計図)]。長い字幕が出る2つの時刻で比べる。"""
    fps = plans[0][1]["fps"]
    order = sorted(range(len(plans[0][1]["captions"])), key=lambda i: -max(font.width(t, 100) for t in plans[0][1]["captions"][i]["lines"]))
    first = order[0]
    # 2つ目は、1つ目からいちばん離れた時刻にする
    picks = sorted({first, max(order, key=lambda i: abs(i - first))})
    width, height = plans[0][1]["canvas"]
    w, h = render.cell_size(width, height, 560, 560)
    with media.workspace() as folder:
        pen = render.TextPen(folder, font)
        inputs, graph, names = [], [], []
        for name, plan in plans:
            for pick in picks:
                caption = plan["captions"][pick]
                middle = (caption["from"] + caption["to"]) // 2
                part = [p for p in plan["segments"] if p["at"] <= middle][-1]
                inner = folder / f"p{len(names)}"
                inner.mkdir()
                # その時刻の見せ方に、字幕を重ねる
                still = {**plan, "captions": [caption], "moves": [], "panels": [p for p in plan["panels"] if p["from"] <= middle < p["to"]],
                         "first_view": [s for s in plan["shots"] if s["frame"] <= middle][-1]["view"]}
                render.render_still(still, font, part["src"] + min(middle - part["at"], part["frames"] - 1) / fps, inner, "shot.png")
                inputs += ["-i", f"{inner.name}/shot.png"]
                graph.append(f"[{len(names)}:v]scale={w}:{h},pad={w + 12}:{h + 46}:6:40:color={PAPER},"
                             + pen.line(f"{fmt_time(middle / fps)}  {name}", "6", 20, 24, INK) + f"[s{len(names)}]")
                names.append(name)
        graph.append("".join(f"[s{i}]" for i in range(len(names))) + "xstack=inputs=%d:layout=%s[out]" % (
            len(names), "|".join(f"{(i % 2 if width >= height else i) * (w + 12)}_{(i // 2 if width >= height else 0) * (h + 46)}" for i in range(len(names)))))
        media.run(inputs + ["-filter_complex", ";".join(graph), "-map", "[out]", "-frames:v", "1", "-q:v", "3", "-f", "image2", "out.jpg"], cwd=folder)
        return media.finish(folder / "out.jpg", target, replace=True)


def review_sheets(video: Path, plan: dict, folder: Path, stem: str, font: Font, most: int = 24) -> list:
    """出来た動画から、字幕、切り替わり、最後の場面のコマを抜き出して並べる。

    使う人が書いた字幕は全部。声の字幕は most 個まで(長いものから半分、残りは全体からまんべんなく選ぶ)。
    """
    info = media.probe(video)
    marks = {}

    def mark(frame: float, note: str) -> None:
        frame = int(max(0, min(plan["total"] - 1, frame)))
        marks[frame] = f"{marks[frame]}・{note}" if frame in marks else note

    mark(0, "始まり")
    for spoken, name in ((False, "字幕"), (True, "声")):
        chosen = list(enumerate((c for c in plan["captions"] if c["voice"] == spoken), 1))
        if spoken and len(chosen) > most:
            long = sorted(chosen, key=lambda c: -max(font.width(t, 100) for t in c[1]["lines"]))[:most // 2]
            rest = [c for c in chosen if c not in long]
            chosen = long + [rest[i * len(rest) // (most - len(long))] for i in range(most - len(long))]
        for number, item in chosen:
            mark((item["from"] + item["to"]) / 2, f"{name}{number}")
    for move in plan["moves"]:
        mark((move["from"] + move["to"]) / 2, "動く途中")
        mark(move["to"] + 2, "動いた後")
    for part in plan["segments"][1:]:
        mark(part["at"] - 1, "カット前")
        mark(part["at"], "カット後")
    mark(plan["total"] - 1, "最後")
    # 何も起きない長い間も、見落とさないように抜き出す
    widest = max(5 * plan["fps"], plan["total"] / 24)
    for before, after in zip(sorted(marks), sorted(marks)[1:]):
        pieces = math.ceil((after - before) / widest)
        for step in range(1, pieces):
            mark(before + (after - before) * step / pieces, "途中")
    ordered = sorted(marks)
    out = []
    for start in range(0, len(ordered), 12):
        group = ordered[start:start + 12]
        target = folder / f"{stem}-{len(out) + 1}.jpg"
        # 指定した時刻の「次の」コマが取れるので、ほんの少し手前を指定して、ちょうどのコマにする
        contact_sheet(info, [max(0.0, (f - 0.25) / plan["fps"]) for f in group], target, font,
                      notes=[marks[f] for f in group], cell=460, columns=4 if info["width"] < info["height"] else 3)
        out.append(target)
    return out

#!/usr/bin/env python3
"""editia: メイキング動画を、ラフ案から完成まで作る道具。

使い方: python3 editia.py <コマンド> --help
通信はしない。元の録画は読むだけで、書き込むのは作品フォルダの中だけ。
"""
from __future__ import annotations

import argparse
import os
import re
import sys
import time
from pathlib import Path

if sys.version_info < (3, 9):
    sys.exit("editia には Python 3.9 以上が必要です。")
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

from editia_lib import captions as cap  # noqa: E402
from editia_lib import fonts, instructions, looks, media, render, vedp, view  # noqa: E402
from editia_lib.common import (  # noqa: E402
    FPS, INSTRUCTIONS_FILE, ORIENTATION_NAME, RULES, SKILL_DIR, STATE_FILE, EditiaError, Work, backup,
    fmt_length, fmt_speed, fmt_time, next_free, nfkc, parse_time, read_json, read_text, write_atomic, write_json,
)
from editia_lib.plan import compile_plan  # noqa: E402

PREVIEW, LAYOUTS = "preview.mp4", "layouts.png"
COMFORT = (15, 180)


# ---------------------------------------------------------------- 準備

def cmd_doctor(args) -> int:
    ok = True
    print(f"Python {sys.version.split()[0]}: 使えます")
    found = media.tools()
    if not found["ffmpeg"] or not found["ffprobe"]:
        print("ffmpeg: 見つかりません\n" + media.install_help())
        return 1
    print(f"ffmpeg: {found['ffmpeg']}")
    if found["drawtext"]:
        print("文字を描く機能: 使えます")
    else:
        ok = False
        print("文字を描く機能: 入っていません\n" + media.install_help())
    try:
        print(f"動画の書き出し: {media.video_encoder()}")
    except EditiaError as error:
        ok = False
        print(error)
    try:
        font = fonts.find_font()
        print(f"字幕のフォント: {font.family}{'' if font.bold else '(太字がないので、ふちを足して太くします)'}")
        print(f"選べる字幕の文字: {'、'.join(fonts.available_styles())}")
    except EditiaError as error:
        ok = False
        print(error)
    print("準備はできています。" if ok else "上の足りないものを入れてから始めてください。")
    return 0 if ok else 1


# ---------------------------------------------------------------- 録画を受け取る

def _safe_folder(recording: Path, folder: str | None) -> Path:
    base = Path(folder).expanduser() if folder else recording.parent / f"{recording.stem}-editia"
    base = base.resolve()
    if SKILL_DIR in base.parents or base == SKILL_DIR:
        raise EditiaError("作品は、skill のフォルダの外に作ってください。--dir で場所を指定できます。")
    parent = base.parent
    while not parent.exists():
        parent = parent.parent
    if not os.access(parent, os.W_OK):
        base = Path.home() / "editia-works" / base.name
    return base


def cmd_start(args) -> int:
    media.need_tools(drawtext=True)
    recording = Path(args.recording).expanduser().resolve()
    info = media.probe(recording)
    folder = _safe_folder(recording, args.dir)
    if folder.exists() and any(folder.iterdir()):
        if (folder / STATE_FILE).exists() and not args.new:
            print(f"この録画には、作りかけの作品があります: {folder}\n")
            return _print_status(Work.open(folder))
        number = 2
        while folder.with_name(f"{folder.name}-{number}").exists():
            number += 1
        folder = folder.with_name(f"{folder.name}-{number}")
    folder.mkdir(parents=True)
    # 作品が、うっかり GitHub に入らないようにする
    (folder / ".gitignore").write_text("*\n", encoding="utf-8")
    work = Work(folder, {"editia": 1, "name": recording.stem, "recording": info})
    work.save()
    print(f"作品フォルダ: {folder}")
    _print_recording(info)
    sheet = _overview_sheet(info, work.checks / "look-recording.jpg")
    print(f"\n全体の流れの画像(時刻は録画の時刻): {sheet}")
    print("次は、この画像を見てから、長さと、縦か横かをまとめて聞く。決まったら shape を動かす。")
    return 0


def _overview_sheet(info: dict, target: Path) -> Path:
    count = 24
    times = [info["duration"] * (i + 0.5) / count for i in range(count)]
    times[0], times[-1] = 0.0, max(0.0, info["duration"] - 0.05)
    return looks.contact_sheet(info, times, target, fonts.find_font(), columns=6 if info["width"] > info["height"] else 8)


def _print_recording(info: dict) -> None:
    form = "縦長" if info["height"] > info["width"] else "横長" if info["width"] > info["height"] else "正方形"
    duration = info["duration"]
    print(f"録画: {Path(info['path']).name}")
    print(f"  長さ {fmt_length(duration)}({fmt_time(duration, True)})、{info['width']}x{info['height']}({form})、{info['fps']:g}コマ/秒")
    print(f"  音: {'入っている' if info['audio'] else '入っていない'}")
    extra = []
    if info["rotation"]:
        extra.append("回転の情報付き(正しい向きで扱う)")
    if info["vfr"]:
        extra.append("コマの間隔が一定でない(そのまま扱える)")
    if info["hdr"]:
        extra.append("HDR(ふつうの色に直して書き出す)")
    if extra:
        print("  " + "、".join(extra))
    if min(info["width"], info["height"]) < 700:
        print("  絵が小さめなので、大きく寄ると、ぼやけやすい")
    print("長さの選択肢:")
    if duration < COMFORT[0]:
        print(f"  そのままの速さ {fmt_length(duration)}(短い録画なので、これがおすすめ。引き延ばしはしない)")
        return
    if duration <= COMFORT[1]:
        print(f"  そのままの速さ {fmt_length(duration)}(ちょうどいい長さなので、これがおすすめ)")
        for target in (30, 60):
            if duration > target * 1.4:
                print(f"  {fmt_length(target)}なら {fmt_speed(duration / target)}")
        return
    for target in (30, 60, 120, 180):
        if duration > target * 1.4:
            print(f"  {fmt_length(target)}なら {fmt_speed(duration / target)}")
    print(f"  そのままの速さ {fmt_length(duration)}(長いので、最後まで見てもらいにくい)")


def cmd_look(args) -> int:
    work = Work.open(args.work)
    font = fonts.find_font()
    shaped = work.state.get("shape")
    if args.recording or not shaped:
        info, offset, length = dict(work.recording), 0.0, work.recording["duration"]
        base = "録画"
    else:
        info, offset, length = work.material, shaped["start"], shaped["content"]
        base = "確認用の動画"
    if not Path(info["path"]).exists():
        raise EditiaError(f"動画が見つかりません: {info['path']}\n移したのなら relink で新しい場所を教えてください。")
    box = _box(args.box) if args.box else None
    if args.at is not None:
        at = parse_time(args.at)
        target = next_free(work.checks, "look", ".jpg")
        looks.grid_frame(info, offset + min(at, length), target, font, box, offset)
        print(f"{target}\n時刻は{base}の時刻。線の数字は、左端と上端からの位置(%)。")
        return 0
    begin = parse_time(args.start) if args.start else 0.0
    finish = min(length, parse_time(args.end)) if args.end else length
    if finish <= begin:
        raise EditiaError("終わりの時刻が、始まりより前です。")
    if args.ends:
        # 切ってよいかを確かめてもらうための、最初と最後の2コマ
        target = next_free(work.checks, "cut", ".jpg")
        looks.contact_sheet(info, [offset + begin, offset + finish - 0.05], target, font, offset=offset, cell=620, columns=2,
                            notes=["ここから", "ここまで"])
        print(f"{target}\n時刻は{base}の時刻。使う人に見せて、この間を切ってよいかを確かめる(時刻で頼まれたカットなら、いらない)。")
        return 0
    count = max(1, min(48, args.count))
    times = [offset + begin + (finish - begin) * (i + 0.5) / count for i in range(count)]
    target = next_free(work.checks, "look", ".jpg")
    looks.contact_sheet(info, times, target, font, offset=offset)
    print(f"{target}\n時刻は{base}の時刻。")
    return 0


def cmd_relink(args) -> int:
    work = Work.open(args.work)
    info = media.probe(Path(args.recording).expanduser())
    old = work.recording
    if abs(info["duration"] - old["duration"]) > 0.2 or (info["width"], info["height"]) != (old["width"], old["height"]):
        raise EditiaError("長さか大きさが、前の録画と違います。別の録画なら、start で新しい作品を始めてください。")
    work.state["recording"] = info
    work.save()
    print(f"録画の場所を変えました: {info['path']}")
    return 0


# ---------------------------------------------------------------- 長さと形

def cmd_shape(args) -> int:
    work = Work.open(args.work)
    recording = work.recording
    if not Path(recording["path"]).exists():
        raise EditiaError(f"録画が見つかりません: {recording['path']}\n移したのなら relink で新しい場所を教えてください。")
    before = work.state.get("shape")
    old = before or {}
    duration = recording["duration"]
    orientation = args.orientation or old.get("orientation")
    if not orientation:
        raise EditiaError("--orientation に portrait(縦型)か landscape(横型)を指定してください。")
    head = parse_time(args.head) if args.head is not None else old.get("head", 0.0)
    tail = parse_time(args.tail) if args.tail is not None else old.get("tail", 0.0)
    kept = duration - head - tail
    if kept < 1:
        raise EditiaError(f"最初と最後を切ると、{fmt_length(max(0, kept))}しか残りません。録画の長さは {fmt_length(duration)} です。")
    ending = RULES["view"]["ending_seconds"]
    if args.length:
        length = parse_time(args.length)
        if length > kept + ending + 0.5:
            raise EditiaError(
                f"{fmt_length(length)}の動画にするには、録画が足りません(使える長さは {fmt_length(kept)})。"
                f"ゆっくりにして延ばすと、動きがかくかくします。\n代わりの案: そのままの速さで {fmt_length(kept)} にする。")
        speed = kept / max(1.0, length - ending)
        if kept <= length + 1:
            speed = 1.0
    elif args.speed:
        speed = float(args.speed)
        if speed < 1:
            raise EditiaError("速さは1倍以上にしてください。録画をゆっくりにはできません。")
    else:
        speed = old.get("speed", 1.0)
    if speed < 1.05:
        speed = 1.0
    if kept / speed < 3:
        raise EditiaError(f"{fmt_speed(speed)}にすると {fmt_length(kept / speed)} しか残りません。もう少し遅くしてください。")
    shape = {"orientation": orientation, "speed": round(speed, 4), "head": head, "tail": tail}
    if speed > 1:
        path = work.folder / f"fast-{f'{speed:.2f}'.rstrip('0').rstrip('.')}x.mp4"
        if not path.exists():
            _estimate(recording, speed)
            render.render_fast(recording, speed, path)
        info = media.probe(path)
        info["path"] = path.name
        shape["material"] = info
        info = {**info, "path": str(path)}
    else:
        info = recording
    shape["start"] = round(head / speed, 3)
    shape["content"] = round(min(kept / speed, info["duration"] - shape["start"]), 3)
    still = looks.still_tail(info, shape["start"], shape["content"])
    shape["hold"] = round(max(0.0, ending - still), 1)
    if shape["hold"] < 0.4:
        shape["hold"] = 0.0
    shape["total"] = round(shape["content"] + shape["hold"], 3)
    work.state["shape"] = shape
    timing = ("speed", "head", "tail")
    moved = bool(before) and any(before.get(k) != shape[k] for k in timing)
    changed = bool(before) and any(before.get(k) != shape[k] for k in timing + ("orientation",))
    work.save()
    print(f"{ORIENTATION_NAME[orientation]}({'x'.join(map(str, RULES['canvas'][orientation]))})、"
          f"{'そのままの速さ' if speed == 1 else fmt_speed(speed)}、完成の長さ 約{fmt_length(shape['total'])}")
    if speed > 1:
        print(f"速くした動画: {work.folder / shape['material']['path']}(元の録画は変えていない)")
        if recording["audio"]:
            print("速くしたので、録画の元の音は使えない。")
    if shape["hold"]:
        print(f"描き終わってすぐ終わる録画なので、完成した絵を最後に約{shape['hold']:g}秒止めて見せる(長さに含めてある)。")
    _warn_orientation(recording, orientation)
    if changed and work.instructions.exists():
        if moved:
            print("\n長さが変わったので、指示ファイルの時刻も直す必要がある。draft をもう一度動かし、書いてある字幕の時刻を直す。")
        else:
            print("\n向きが変わったので、draft をもう一度動かして、見せ方の画像を作り直す(字幕はそのまま残る)。")
    else:
        print("\n次は、analyze を動かす。")
    return 0


def _estimate(info: dict, speed: float) -> None:
    """長い録画では、読むだけで時間がかかる。少し読んでみて、かかる時間を伝える。"""
    if info["duration"] < 300:
        return
    started = time.time()
    middle = info["duration"] / 2
    media.run(["-ss", f"{middle:.1f}", "-t", "10", "-i", info["path"], "-an", "-f", "null", "-"])
    seconds = (time.time() - started) / 10 * info["duration"] * 1.2
    print(f"{fmt_speed(speed)}の動画を作る。かかる時間の見当: 約{fmt_length(max(10, seconds))}", flush=True)


def _warn_orientation(info: dict, orientation: str) -> None:
    fit = view.fit_scale(orientation, info["width"], info["height"])
    canvas_w, canvas_h = RULES["canvas"][orientation]
    share = info["width"] * fit * info["height"] * fit / (canvas_w * canvas_h)
    if share < 0.8:
        print(f"録画と完成動画の形が違う。全体を映すと、絵は画面の約{share * 100:.0f}%で、残りは余白になる(使う人に伝える。端は切り落とさない)。")


# ---------------------------------------------------------------- どこを描いているか

def cmd_analyze(args) -> int:
    work = Work.open(args.work)
    shape, info = work.shape, work.material
    found = looks.analyze(info, shape["start"], shape["content"])["scenes"]
    found[-1]["end"] = shape["total"]
    font = fonts.find_font()
    times = [shape["start"] + min(shape["content"] - 0.05, s["start"] + (s["end"] - s["start"]) * 0.8) for s in found]
    target = next_free(work.checks, "activity", ".jpg")
    looks.contact_sheet(info, times, target, font, offset=shape["start"], boxes=[s["box"] for s in found],
                        notes=[str(i) for i in range(1, len(found) + 1)], cell=520)
    detail = next_free(work.checks, "look", ".jpg")
    count = 24
    looks.contact_sheet(info, [shape["start"] + shape["content"] * (i + 0.5) / count for i in range(count)], detail, font,
                        offset=shape["start"])
    print("前後のコマの違いから付けた見当(時刻は、確認用の動画の時刻。場所は 左,上,右,下 の%):")
    for index, scene in enumerate(found, 1):
        box = ",".join(map(str, scene["box"])) if scene["box"] else "なし"
        sure = "見当は付いた" if scene["sure"] else "自信なし: " + "、".join(scene["reasons"])
        print(f"  {index}  {fmt_time(scene['start'], True)}-{fmt_time(scene['end'], True)}  場所 {box}  {sure}")
    print(f"見当の枠を描いた画像: {target}")
    print(f"流れの画像: {detail}")
    print("\n次は、画像を自分の目で見て、scenes.json を作り、draft を動かす。枠は見当なので、絵と合わなければ直す。")
    return 0


# ---------------------------------------------------------------- ラフ案

def _box(value) -> list:
    if isinstance(value, str):
        value = value.split(",")
    try:
        box = [float(v) for v in value]
    except (TypeError, ValueError):
        box = []
    if len(box) != 4 or not (0 <= box[0] < box[2] <= 100 and 0 <= box[1] < box[3] <= 100):
        raise EditiaError(f"場所「{value}」は、左,上,右,下 の順に、0から100の%で書いてください(例 30,10,70,40)。")
    return box


def _read_scenes(path: str, total: float) -> dict:
    data = read_json(Path(path).expanduser(), "場面の一覧")
    raw = data.get("scenes") if isinstance(data, dict) else None
    if not raw:
        raise EditiaError("場面の一覧に scenes がありません。")
    scenes, places = [], {}
    for item in raw:
        start = parse_time(item.get("start", ""))
        memo = re.sub(r"\s+", " ", str(item.get("memo", ""))).strip()
        if not memo:
            raise EditiaError(f"{fmt_time(start)} の場面に memo がありません。")
        if start >= total:
            raise EditiaError(f"場面「{memo}」の時刻 {fmt_time(start)} が、動画の長さ {fmt_time(total, True)} を超えています。")
        place = str(item.get("place") or "").strip() or None
        box = _box(item["box"]) if item.get("box") else None
        if place and not box:
            raise EditiaError(f"場面「{memo}」に、「{place}」の場所(box)を書いてください。")
        if place and nfkc(place) in ("全体", "A", "B", "C"):
            raise EditiaError("place には「頭」のような、絵の中の場所の名前を書いてください。全体を映す場面では、place を空にします。")
        if place and place in places and places[place] != box:
            raise EditiaError(f"「{place}」の場所が2通りあります。名前を分けるか、同じ場所にしてください。")
        if place:
            places[place] = box
        scenes.append({"start": start, "memo": memo, "place": place, "box": box})
    scenes.sort(key=lambda s: s["start"])
    if scenes[0]["start"] > 0:
        raise EditiaError("最初の場面は 0:00 から始めてください。")
    for scene, following in zip(scenes, scenes[1:] + [{"start": total}]):
        if following["start"] <= scene["start"]:
            raise EditiaError(f"{fmt_time(scene['start'])} の場面が2つあります。")
        scene["end"] = following["start"]
    position = data.get("caption_position") or "bottom"
    recommend = str(data.get("recommend") or "A").upper()
    if position not in ("bottom", "top") or recommend not in ("A", "B", "C"):
        raise EditiaError("caption_position は bottom か top、recommend は A、B、C のどれかにしてください。")
    return {"scenes": scenes, "places": places, "caption_position": position, "recommend": recommend}


def _view_text(work: Work, scene: dict, mode: str) -> str:
    """場面と A、B、C から、【見せ方】に書く言葉を決める。"""
    info = work.material
    same = (info["width"] >= info["height"]) == (work.shape["orientation"] == "landscape")
    if mode == "A" or (mode == "C" and not scene["place"] and same):
        # 絵の全体を使って描く場面は、並べても同じ絵が2つになるだけなので、全体を映す
        return "全体"
    return view.write(mode, scene["place"])


def _merge_views(lines: list) -> list:
    """[(時刻, 終わり, 言葉)] から、前と同じ見せ方が続くだけの行を省く。"""
    out = []
    for start, end, text in sorted(lines, key=lambda l: l[0]):
        if out and out[-1][1] is None and end is None and out[-1][2] == text:
            continue
        out.append((start, end, text))
    return out


def view_lines(work: Work, scenes: list, mode: str) -> list:
    merged = _merge_views([(s["start"], None, _view_text(work, s, mode)) for s in scenes])
    return [instructions.write_line(*line) for line in merged]


def cmd_draft(args) -> int:
    work = Work.open(args.work)
    shape, info = work.shape, work.material
    _refuse_if_edited(work)
    found = _read_scenes(args.scenes, shape["total"])
    work.state.update(found)
    font = fonts.find_font()
    sound = None if not work.recording["audio"] else "fast" if shape.get("material") else "mute"
    text = instructions.template(str(work.folder), found["scenes"], view_lines(work, found["scenes"], found["recommend"]), sound)
    target = work.instructions
    if target.exists():
        # 使う人が字幕を書いているかもしれないので、ひな形で上書きしない
        old, encoding = read_text(target)
        parsed = instructions.parse(old)
        fresh = not any(c.text for c in parsed.captions) and not parsed.strays
        saved = backup(target)
        if fresh:
            write_atomic(target, text.encode("utf-8-sig"))
            print(f"指示ファイルを作り直しました(前のものは {saved.relative_to(work.folder)})。")
        else:
            memo = [instructions.write_line(s["start"], s["end"], s["memo"]) for s in found["scenes"]]
            old = instructions.replace_section(old, "memo", memo)
            old = instructions.replace_section(old, "views", view_lines(work, found["scenes"], found["recommend"]))
            write_atomic(target, _encode(old, encoding))
            print("指示ファイルには字幕が書いてあるので、【場面メモ】と【見せ方】だけを直しました。字幕などは、そのまま残してあります。")
    else:
        write_atomic(target, text.encode("utf-8-sig"))
    work.save()
    looks.layouts_image(work.state, info, work.path(LAYOUTS), font)
    key = [shape[k] for k in ("speed", "head", "tail")]
    if work.state.get("preview_for") != key or not work.path(PREVIEW).exists():
        plan = _preview_plan(shape, info)
        render.render_preview(plan, font, work.path(PREVIEW), info["audio"])
        work.state["preview_for"] = key
        work.save()
    print("ラフ案ができました。次の3つを、まとめて渡す。")
    print(f"  見せ方の画像: {work.path(LAYOUTS)}")
    print(f"  確認用の動画: {work.path(PREVIEW)}({fmt_time(shape['total'], True)})")
    print(f"  指示ファイル: {target}")
    for name in dict.fromkeys(s["place"] for s in found["scenes"] if s["place"] and s["box"]):
        _warn_small_gain(work, name, next(s["box"] for s in found["scenes"] if s["place"] == name))
    print("渡す前に、見せ方の画像を自分の目で見て、枠と見本が絵に合っているかを確かめる。")
    return 0


def _warn_small_gain(work: Work, name: str, box: list) -> None:
    info = work.material
    gain = view.gain(box, work.shape["orientation"], info["width"], info["height"], work.state.get("caption_position", "bottom"))
    if gain < RULES["view"]["weak_zoom"]:
        print(f"注意: 「{name}」に寄っても、全体を映すときの約{gain:.1f}倍で、ほとんど変わらない。枠が広ければ狭くし"
              "(余白は自動で付く)、それでも変わらなければ、その場面は全体にする。")


def _preview_plan(shape: dict, info: dict) -> dict:
    content = round(shape["content"] * FPS)
    hold = round(shape["hold"] * FPS)
    return {"fps": FPS, "total": content + hold, "source": info,
            "segments": [{"at": 0, "src": shape["start"], "frames": content, "hold": hold}]}


def _encode(text: str, encoding: str) -> bytes:
    try:
        return text.encode(encoding)
    except UnicodeEncodeError:
        return text.encode("utf-8-sig")


def _refuse_if_edited(work: Work) -> None:
    if work.state.get("edited"):
        raise EditiaError(
            f"この作品は、video-editor で直したファイル({work.state['edited']})を正としています。作り直すと、直した所が消えます。\n"
            "足したい字幕は vedp-add で書き足し、書き出しは video-editor でしてもらってください。")


def cmd_layout(args) -> int:
    """指示ファイルの【見せ方】だけを直す。"""
    work = Work.open(args.work)
    _refuse_if_edited(work)
    scenes = work.state.get("scenes")
    if not scenes or not work.instructions.exists():
        raise EditiaError("まだラフ案がありません。先に draft を動かしてください。")
    text, encoding = read_text(work.instructions)
    if args.mode:
        lines = [(s["start"], None, _view_text(work, s, args.mode)) for s in scenes]
    else:
        lines = [(l.start, l.end, l.text) for l in instructions.parse(text).views if l.start is not None and l.text]
        # 省いてある場面にも行を足しておく。1つの場面だけを変えたとき、次の場面まで変わらないようにするため
        for scene in scenes:
            before = [l for l in lines if l[0] <= scene["start"] + 0.05]
            if before and abs(before[-1][0] - scene["start"]) > 0.05 and before[-1][1] is None:
                lines = sorted([*lines, (scene["start"], None, before[-1][2])], key=lambda l: l[0])
    for change in args.set or []:
        number, _, value = change.partition("=")
        if not number.isdigit() or not value or not 1 <= int(number) <= len(scenes):
            raise EditiaError(f"「{change}」を読めません。「2=全体」や「3=頭に寄る」のように、番号は1から{len(scenes)}で書いてください。")
        scene = scenes[int(number) - 1]
        value = value.strip()
        if value.upper() in ("A", "B", "C"):
            value = "全体" if value.upper() == "A" else view.write(value.upper(), scene["place"])
        lines = [l for l in lines if abs(l[0] - scene["start"]) > 0.05] + [(scene["start"], None, value)]
    lines = [instructions.write_line(*line) for line in _merge_views(lines)]
    if args.captions:
        work.state["caption_position"] = args.captions
    # フォントだけを変えるときは、見せ方の行に触らない
    views = args.mode or args.set or not args.font
    updated = instructions.replace_section(text, "views", lines) if views else text
    if args.font:
        updated = instructions.replace_section(updated, "font", [args.font.strip()])
    if updated != text:
        backup(work.instructions)
        write_atomic(work.instructions, _encode(updated, encoding))
    if args.mode:
        work.state["recommend"] = args.mode
    work.save()
    if views:
        print("指示ファイルの【見せ方】を直しました。ほかの行は変えていません。")
        print("\n".join("  " + l for l in lines))
    if args.font:
        print(f"指示ファイルの【字幕のフォント】を「{args.font.strip()}」にしました。")
        if not fonts.choose(args.font, [work.folder, Path(work.recording["path"]).parent]):
            print("注意: このフォントは、このパソコンに見つかりません。check に出る案を伝える。")
    if args.captions:
        print(f"字幕の位置: {'上' if args.captions == 'top' else '下'}の中央")
    return 0


def cmd_place(args) -> int:
    """見せ方に書かれた場所の名前が、絵のどこかを決める。"""
    work = Work.open(args.work)
    name = args.name.strip()
    if nfkc(name) in ("全体", "A", "B", "C", ""):
        raise EditiaError("その名前は、場所の名前に使えません。")
    work.state.setdefault("places", {})[name] = _box(args.box)
    for scene in work.state.get("scenes", []):
        if scene["place"] == name:
            scene["box"] = _box(args.box)
    work.save()
    print(f"「{name}」の場所を決めました: {args.box}")
    if work.state.get("shape"):
        _warn_small_gain(work, name, _box(args.box))
    return 0


# ---------------------------------------------------------------- 調べる

def _load_words(work: Work) -> dict:
    if not work.words.exists():
        return {}
    data = read_json(work.words, "字幕の読みと区切り")
    if not isinstance(data, dict):
        raise EditiaError("captions.json の書き方が違います。")
    return data


def _compile(work: Work):
    if not work.instructions.exists():
        raise EditiaError(f"指示ファイル({INSTRUCTIONS_FILE})がありません。先に draft を動かしてください。")
    work.shape
    state = dict(work.state)
    state["shape"] = dict(state["shape"])
    if state["shape"].get("material"):
        state["shape"]["material"] = work.material
    else:
        state["recording"] = work.material
    parsed = instructions.parse(read_text(work.instructions)[0])
    return compile_plan(state, parsed, _load_words(work), fonts.find_font(), work.folder)


def _ask_words(work: Work, todo: list) -> None:
    words = _load_words(work)
    for text, _ in todo:
        words.setdefault(text, {"reading": "", "phrases": []})
    write_json(work.words, words)
    print(f"字幕の読みと区切りが、まだ足りません。AIが {work.words} に書き足してください。")
    print('  reading: 全部をかなにした読み。 phrases: 改行してもよい所で分けた文章(つなぐと元の文章になる)。')
    print('  例 "体は青で塗ります": {"reading": "からだはあおでぬります", "phrases": ["体は", "青で", "塗ります"]}')
    for text, why in todo:
        print(f"  - 「{text}」: {why}")
    print("書いたら、同じコマンドをもう一度動かす。")


def _print_issues(result) -> None:
    if result.issues:
        print(f"確かめたいことが {len(result.issues)} つあります。1回にまとめて、使う人に伝える。\n")
        for issue in result.issues:
            where = f"(ファイルの{issue.no}行目)" if issue.no else ""
            print(f"[{issue.id}] {issue.message}{where}")
            for letter, option in zip("ABCDEFG", issue.options):
                kind = "" if option.edit is not None or option.accept else "  ※AIが指示ファイルを直す"
                print(f"    {letter}: {option.text}{kind}")
        print("\n伝える前に、字幕の内容と、その時刻の絵が合っているかを look で見る(ここでは文字しか調べていない)。合わなければ、合う時刻の案を足す。")
        print("返事をもらったら、answer <作品> ID=A のように記録する。※の付いた案と、自分で足した案は、AIが指示ファイルを直す。")
    if result.notes:
        print("報告すること(使う人の返事はいらない):")
        for note in result.notes:
            print(f"  - {note}")


def cmd_check(args) -> int:
    work = Work.open(args.work)
    result = _compile(work)
    if result.todo:
        _ask_words(work, result.todo)
        return 3
    _print_issues(result)
    if result.issues:
        return 2
    plan = result.plan
    print(f"問題はありません。完成の長さ {fmt_time(plan['total'] / FPS, True)}、字幕 {len(plan['captions'])}個。")
    _print_captions(plan)
    return 0


def _print_captions(plan: dict) -> None:
    for item in plan["captions"]:
        print(f"  {fmt_time(item['from'] / FPS, True)}-{fmt_time(item['to'] / FPS, True)} {' / '.join(item['lines'])}")


def cmd_answer(args) -> int:
    """使う人が選んだ直し方を、指示ファイルに反映する。"""
    work = Work.open(args.work)
    result = _compile(work)
    if result.todo:
        _ask_words(work, result.todo)
        return 3
    issues = {i.id: i for i in result.issues}
    edits, manual, accepted = {}, [], []
    for answer in args.answers:
        ident, _, letter = answer.partition("=")
        issue = issues.get(ident)
        if not issue:
            raise EditiaError(f"「{ident}」という問題はありません。check を動かし直して、IDを確かめてください。")
        number = "ABCDEFG".find(letter.strip().upper() or "?")
        if not 0 <= number < len(issue.options):
            raise EditiaError(f"「{answer}」を読めません。{ident} は A から {'ABCDEFG'[len(issue.options) - 1]} で答えてください。")
        option = issue.options[number]
        if option.edit is not None:
            for no, lines in option.edit.items():
                if no in edits and edits[no] != lines:
                    raise EditiaError(f"{no}行目に、2つの直し方が重なっています。1つずつ answer を動かしてください。")
                edits[no] = lines
        elif option.accept:
            accepted.append(ident)
        else:
            manual.append(f"{issue.message} → {option.text}")
    if edits:
        text, encoding = read_text(work.instructions)
        backup(work.instructions)
        write_atomic(work.instructions, _encode(instructions.replace_lines(text, edits), encoding))
        print(f"指示ファイルを直しました({', '.join(str(n) for n in sorted(edits))}行目)。")
    if accepted:
        work.state["accepted"] = sorted(set(work.state.get("accepted", [])) | set(accepted))
        work.save()
        print("「このまま」を記録しました: " + ", ".join(accepted))
    for text in manual:
        print(f"AIが指示ファイルを直す: {text}")
    print("続けて check を動かす。")
    return 0


def cmd_receive(args) -> int:
    """使う人から返ってきたファイルを、作品フォルダに受け取る。"""
    work = Work.open(args.work)
    given = Path(args.file).expanduser().resolve()
    if not given.is_file():
        raise EditiaError(f"ファイルが見つかりません: {given}")
    if given.suffix.lower() in (".vedp", ".vedz"):
        project = vedp.load(given)
        last = work.state.get("edited") or work.state.get("exported")
        target = vedp.free_name(work.folder, "edited", given.suffix.lower())
        if target.suffix == ".vedz":
            vedp.repack(project, given, target)
        else:
            write_atomic(target, vedp.dump(project))
        work.state["edited"] = target.name
        work.save()
        print(f"受け取りました: {target}\nこれからは、このファイルを正とする。書き出しは video-editor でしてもらう。\n")
        if last and work.path(last).exists():
            print("前に渡したものとの違い:")
            _print_difference(vedp.compare(vedp.load(work.path(last)), project))
        else:
            print(vedp.describe(project))
        return 0
    text, _ = read_text(given)
    parsed = instructions.parse(text)
    if not parsed.sections:
        raise EditiaError("【字幕】などの見出しが見つかりません。指示ファイルではないようです。")
    if given != work.instructions.resolve():
        saved = backup(work.instructions)
        write_atomic(work.instructions, given.read_bytes())
        print(f"指示ファイルを受け取りました: {work.instructions}" + (f"(前のものは {saved.relative_to(work.folder)})" if saved else ""))
    print(f"文章のある字幕: {sum(1 for c in parsed.captions if c.text)}個。続けて check を動かす。")
    return 0


# ---------------------------------------------------------------- 完成動画

def _ready_plan(work: Work):
    result = _compile(work)
    if result.todo:
        _ask_words(work, result.todo)
        return None, 3
    if result.issues:
        print("解決していない問題があるので、まだ作りません。")
        _print_issues(result)
        return None, 2
    return result, 0


def cmd_make(args) -> int:
    work = Work.open(args.work)
    _refuse_if_edited(work)
    result, code = _ready_plan(work)
    if not result:
        return code
    plan, font = result.plan, result.font
    target = next_free(work.folder, "final", ".mp4")
    render.render_final(plan, font, target)
    made = media.probe(target)
    wanted = plan["total"] / FPS
    loud = plan["sound"]["original"] or bool(plan["sound"]["bgm"])
    if abs(made["duration"] - wanted) > 0.2 or [made["width"], made["height"]] != plan["canvas"] or made["audio"] != loud:
        target.unlink()
        raise EditiaError(f"書き出した動画が、決めた内容と違います({made['duration']}秒、{made['width']}x{made['height']}、音{'あり' if made['audio'] else 'なし'})。")
    # この動画を作ったときの指示を残す。指示ファイルをAIや使う人がじかに直しても、前の形に戻れる
    kept = work.path("old") / f"instructions-{target.stem}.txt"
    kept.parent.mkdir(exist_ok=True)
    write_atomic(kept, work.instructions.read_bytes())
    work.state.setdefault("outputs", []).append(target.name)
    work.save()
    sheets = looks.review_sheets(target, plan, work.checks, f"review-{target.stem.split('-')[-1]}", fonts.find_font())
    print(f"完成動画: {target}({fmt_time(wanted, True)}、{'x'.join(map(str, plan['canvas']))}、"
          f"元の音{'あり' if plan['sound']['original'] else 'なし'}、BGM{'あり' if plan['sound']['bgm'] else 'なし'})")
    _print_captions(plan)
    if result.notes:
        print("報告すること:")
        for note in result.notes:
            print(f"  - {note}")
    print("見直し用の画像(渡す前に、全部を自分の目で見る):")
    for sheet in sheets:
        print(f"  {sheet}")
    return 0


def cmd_vedp(args) -> int:
    work = Work.open(args.work)
    _refuse_if_edited(work)
    result, code = _ready_plan(work)
    if not result:
        return code
    plan, font = result.plan, result.font
    source = plan["source"]
    if args.convert or vedp.needs_copy(source):
        copy = work.folder / "browser-copy.mp4"
        if not copy.exists():
            print("ブラウザで開けない形式の録画なので、開ける形の写しを作ります。", flush=True)
            render.render_copy(source, copy)
        info = media.probe(copy)
        # 写しは1画素だけ大きさが変わることがあるので、設計図を写しの大きさで作り直す
        plan["source"] = {**info, "width": source["width"], "height": source["height"]}
    project = vedp.build(plan, font, work.state["name"])
    problems = vedp.check(project)
    if problems:
        raise EditiaError("書き出した .vedp に誤りがあります: " + "、".join(problems))
    target = vedp.free_name(work.folder, "edit", ".vedp")
    vedp.save(project, target)
    work.state["exported"] = target.name
    work.save()
    print(f"video-editor の編集ファイル: {target}")
    print("使う素材(video-editor で場所を聞かれたら、これを指定する):")
    paths = {"as_video": plan["source"]["path"]}
    if plan["sound"]["bgm"]:
        paths["as_bgm"] = plan["sound"]["bgm"]["path"]
    for path in paths.values():
        print(f"  {path}")
    if font.path.parent.resolve() in (work.folder.resolve(), Path(work.recording["path"]).parent.resolve()):
        print(f"注意: 字幕のフォント({font.path.name})は、開くパソコンに入れておかないと、別の文字で出る。")
    if args.package:
        package = target.with_suffix(".vedz")
        vedp.write_package(project, paths, package)
        print(f"素材ごと1つにまとめたもの(素材を聞かれない): {package}")
    print("開く場所: https://yosshu.github.io/video-editor/")
    return 0


# ---------------------------------------------------------------- video-editor のファイル

def cmd_vedp_read(args) -> int:
    print(vedp.describe(vedp.load(Path(args.file).expanduser())))
    return 0


def _print_difference(found: dict) -> None:
    empty = True
    for key, label in (("added", "足された"), ("removed", "消された"), ("changed", "変わった")):
        for text in found[key]:
            empty = False
            print(f"  {label}: {text}")
    if found["rest"]:
        empty = False
        print("  そのほか変わった所: " + "、".join(found["rest"]))
    if empty:
        print("  違いはありません。")


def cmd_vedp_check(args) -> int:
    project = vedp.load(Path(args.file).expanduser())
    problems = vedp.check(project)
    for text in problems:
        print(f"誤り: {text}")
    if args.before:
        print("前のファイルとの違い:")
        _print_difference(vedp.compare(vedp.load(Path(args.before).expanduser()), project))
    if not problems:
        print("形に誤りはありません。")
    return 1 if problems else 0


def cmd_vedp_add(args) -> int:
    source = Path(args.file).expanduser().resolve()
    project = vedp.load(source)
    parsed = instructions.parse("【字幕】\n" + "\n".join(args.caption))
    words = read_json(Path(args.words).expanduser(), "字幕の読みと区切り") if args.words else {}
    entries, todo = [], []
    for line in parsed.captions:
        if line.start is None or line.status != "ok" or not line.text or (line.end is not None and line.end <= line.start):
            raise EditiaError(f"「{line.raw}」を読めません。「0:05 文章」か「0:05-0:08 文章」の形で書いてください。")
        word = cap.words_for(line.text, words)
        if word["problem"]:
            todo.append(f"  - 「{line.text}」: {word['problem']}")
        entries.append({"text": line.text, "start": line.start, "end": line.end, "phrases": word["phrases"], "mora": word["mora"]})
    if todo:
        print("字幕の読みと区切りを書いた JSON を、--words で渡してください。")
        print('  形: {"体は青で塗ります": {"reading": "からだはあおでぬります", "phrases": ["体は", "青で", "塗ります"]}}')
        print("\n".join(todo))
        return 3
    made, reports = vedp.add_captions(project, entries, fonts.find_font())
    problems = vedp.check(made)
    if problems:
        raise EditiaError("書き足すと形が崩れます: " + "、".join(problems))
    folder = source.parent
    work = Work.open(folder) if (folder / STATE_FILE).exists() else None
    # 作品フォルダの中では edited-2、edited-3 と続け、いちばん新しいものを分かりやすくする
    stem = re.sub(r"-\d+$", "", source.stem) if work else source.stem
    suffix = source.suffix.lower() if source.suffix.lower() == ".vedz" else ".vedp"
    target = Path(args.out).expanduser() if args.out else vedp.free_name(folder, stem, suffix)
    if target.exists():
        raise EditiaError(f"同じ名前のファイルがあります。上書きはしません: {target}")
    if target.suffix.lower() == ".vedz" and suffix != ".vedz":
        raise EditiaError("素材の入っていないファイルなので、.vedz にはできません。名前の終わりを .vedp にしてください。")
    if target.suffix.lower() == ".vedz":
        vedp.repack(made, source, target)
    else:
        vedp.save(made, target)
    print("\n".join(reports))
    print(f"書き足したファイル: {target}(もとのファイルは変えていない)")
    if work and work.state.get("edited") == source.name:
        work.state["edited"] = target.name
        work.save()
    if work and target.suffix.lower() == ".vedp":
        folders = [folder, Path(work.recording["path"]).parent]
        paths, missing = vedp.find_media(made, folders)
        if missing:
            print("開いたときに素材の場所を聞かれる。使う人が選ぶもの: " + "、".join(a["name"] for a in made["assets"]))
        else:
            package = target.with_suffix(".vedz")
            vedp.write_package(made, paths, package)
            print(f"素材ごと1つにまとめたもの(素材を聞かれない): {package}")
    return 0


# ---------------------------------------------------------------- 続きから

def _print_status(work: Work) -> int:
    state = work.state
    print(f"作品「{state['name']}」: {work.folder}")
    recording = state["recording"]
    exists = Path(recording["path"]).exists()
    print(f"録画: {recording['path']}{'' if exists else '(見つからない。使う人に場所を聞いて relink を動かす)'}")
    shape = state.get("shape")
    if not shape:
        print("次にすること: 長さと、縦か横かを聞いて、shape を動かす。")
        return 0
    print(f"形: {ORIENTATION_NAME[shape['orientation']]}、{'そのままの速さ' if shape['speed'] == 1 else fmt_speed(shape['speed'])}、約{fmt_length(shape['total'])}")
    if state.get("edited"):
        print(f"video-editor で直したファイルを正としている: {work.path(state['edited'])}")
        print("次にすること: 頼まれた字幕などは vedp-add で書き足す。書き出しは video-editor でしてもらう。")
        return 0
    if not state.get("scenes") or not work.instructions.exists():
        print("次にすること: analyze を動かし、scenes.json を作って draft を動かす。")
        return 0
    for number, scene in enumerate(state["scenes"], 1):
        print(f"  {number}  {fmt_time(scene['start'], True)}-{fmt_time(scene['end'], True)} {scene['memo']}{'(' + scene['place'] + ')' if scene['place'] else ''}")
    parsed = instructions.parse(read_text(work.instructions)[0])
    filled = sum(1 for c in parsed.captions if c.text)
    print(f"見せ方の画像: {work.path(LAYOUTS)}\n確認用の動画: {work.path(PREVIEW)}\n指示ファイル: {work.instructions}(文章のある字幕 {filled}個)")
    if any(l.raw.strip() for l in parsed.cuts):
        print("途中のカットがあるので、完成動画は、上の長さより短い。")
    modes = "、".join(l.raw.strip() for l in parsed.views if l.text)
    print(f"今の見せ方: {modes or '全体'}")
    outputs = [n for n in state.get("outputs", []) if work.path(n).exists()]
    if outputs:
        newer = work.instructions.stat().st_mtime > work.path(outputs[-1]).stat().st_mtime
        print(f"完成動画: {work.path(outputs[-1])}{'(指示ファイルは、このあとに直されている)' if newer else ''}")
        print("次にすること: 直したい所を聞く。" if not newer else "次にすること: check を動かし、問題がなければ make で作り直す。")
    elif filled:
        print("次にすること: 字幕が書き終わっているかを聞き、終わっていれば check、make の順に動かす。")
    else:
        print("次にすること: 見せ方の返事と、字幕を待つ(字幕なしで作るかも聞いてよい)。")
    return 0


def cmd_status(args) -> int:
    return _print_status(Work.open(args.work))


# ---------------------------------------------------------------- 入口

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="editia.py", description="メイキング動画を、ラフ案から完成まで作る。")
    sub = parser.add_subparsers(dest="command", required=True, metavar="コマンド")

    def add(name: str, func, text: str):
        item = sub.add_parser(name, help=text, description=text)
        item.set_defaults(func=func)
        return item

    add("doctor", cmd_doctor, "ffmpeg とフォントがそろっているかを調べる")
    p = add("start", cmd_start, "録画を調べて、作品フォルダを作る")
    p.add_argument("recording", help="録画のファイル")
    p.add_argument("--dir", help="作品フォルダの場所(省くと、録画の隣)")
    p.add_argument("--new", action="store_true", help="作りかけがあっても、別の作品として始める")
    p = add("look", cmd_look, "コマを並べた画像を作る。--at なら、1コマを目盛り付きで大きく出す")
    p.add_argument("work", help="作品フォルダ")
    p.add_argument("--from", dest="start", help="始まりの時刻")
    p.add_argument("--to", dest="end", help="終わりの時刻")
    p.add_argument("--count", type=int, default=24, help="コマの数(48まで)")
    p.add_argument("--ends", action="store_true", help="--from と --to の、最初と最後の2コマだけを大きく並べる(カットの確認用)")
    p.add_argument("--at", help="この時刻の1コマを、位置(%%)の目盛り付きで出す")
    p.add_argument("--box", help="--at の画像に描く枠。左,上,右,下(%%)")
    p.add_argument("--recording", action="store_true", help="元の録画の時刻で見る")
    p = add("shape", cmd_shape, "長さ、速さ、縦か横か、最初と最後のカットを決める")
    p.add_argument("work", help="作品フォルダ")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--length", help="完成の長さ(例 1:00)。録画がこれより長ければ、速くした動画を作る")
    group.add_argument("--speed", type=float, help="速さ(例 60)。1 なら、そのままの速さ")
    p.add_argument("--orientation", choices=["portrait", "landscape"], help="portrait(縦型) か landscape(横型)")
    p.add_argument("--head", help="最初から切る長さ(録画の時刻で。例 0:05)")
    p.add_argument("--tail", help="最後から切る長さ(録画の時刻で。例 0:10)")
    p = add("analyze", cmd_analyze, "いつ、どこを描いているかの見当を付ける")
    p.add_argument("work", help="作品フォルダ")
    p = add("draft", cmd_draft, "ラフ案の3つ(見せ方の画像、確認用の動画、指示ファイル)を作る")
    p.add_argument("work", help="作品フォルダ")
    p.add_argument("--scenes", required=True, help="AIが書いた場面の一覧(scenes.json)")
    p = add("layout", cmd_layout, "選ばれた見せ方を、指示ファイルの【見せ方】に反映する")
    p.add_argument("work", help="作品フォルダ")
    p.add_argument("mode", nargs="?", choices=["A", "B", "C"], help="A 全体、B 寄る、C 並べる(省くと、--set の所だけ直す)")
    p.add_argument("--set", action="append", metavar="番号=見せ方", help="場面ごとの見せ方(例 2=全体、3=C、1=顔に寄る)")
    p.add_argument("--captions", choices=["bottom", "top"], help="字幕の位置")
    p.add_argument("--font", metavar="文字", help="字幕の文字(ゴシック体、明朝体、丸ゴシック体、またはフォントの名前)")
    p = add("place", cmd_place, "場所の名前(「しっぽ」など)が、絵のどこかを決める")
    p.add_argument("work", help="作品フォルダ")
    p.add_argument("name", help="場所の名前")
    p.add_argument("box", help="左,上,右,下(%%)")
    p = add("receive", cmd_receive, "使う人から返ってきた指示ファイルや .vedp、.vedz を、作品フォルダに受け取る")
    p.add_argument("work", help="作品フォルダ")
    p.add_argument("file", help="返ってきたファイル")
    p = add("check", cmd_check, "指示ファイル全体を調べて、問題を1回にまとめて出す")
    p.add_argument("work", help="作品フォルダ")
    p = add("answer", cmd_answer, "問題への返事(ID=A)を、指示ファイルに反映する")
    p.add_argument("work", help="作品フォルダ")
    p.add_argument("answers", nargs="+", metavar="ID=A")
    p = add("make", cmd_make, "完成動画と、見直し用の画像を作る")
    p.add_argument("work", help="作品フォルダ")
    p = add("vedp", cmd_vedp, "video-editor の編集ファイル(.vedp)を作る")
    p.add_argument("work", help="作品フォルダ")
    p.add_argument("--package", action="store_true", help="素材ごと1つにまとめた .vedz も作る")
    p.add_argument("--convert", action="store_true", help="録画がブラウザで開けないとき、開ける形の写しを作って使う")
    p = add("vedp-read", cmd_vedp_read, ".vedp の中身を、読める一覧にする")
    p.add_argument("file")
    p = add("vedp-check", cmd_vedp_check, ".vedp の形に誤りがないかを調べる")
    p.add_argument("file")
    p.add_argument("--before", help="比べる相手(書き足す前のファイル)")
    p = add("vedp-add", cmd_vedp_add, ".vedp に字幕を書き足した、新しいファイルを作る")
    p.add_argument("file")
    p.add_argument("--caption", action="append", required=True, help="「0:05 文章」か「0:05-0:08 文章」。時刻は、そのファイルを video-editor で開いたときの時刻(確認用の動画の時刻ではない)")
    p.add_argument("--words", help="読みと区切りの JSON(captions.json と同じ形)")
    p.add_argument("--out", help="新しいファイルの名前")
    p = add("relink", cmd_relink, "録画を移したとき、新しい場所を教える")
    p.add_argument("work", help="作品フォルダ")
    p.add_argument("recording", help="録画のファイル")
    p = add("status", cmd_status, "作品がどこまで進んでいるかと、次にすることを出す")
    p.add_argument("work", help="作品フォルダ")
    return parser


def main(argv: list = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except EditiaError as error:
        print(f"できませんでした: {error}", file=sys.stderr)
        return 1
    except BrokenPipeError:
        # 「| head」などで、出力の途中で閉じられたとき
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 0
    except KeyboardInterrupt:
        print("途中で止めました。", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())

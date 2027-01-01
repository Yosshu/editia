#!/usr/bin/env python3
"""editia: 動画の編集を、ラフ案から完成まで手伝う道具。どんな動画でも、進み方は同じ。

使い方: python3 editia.py <コマンド> --help
通信はしない。元の録画は読むだけで、書き込むのは作品フォルダの中だけ。
"""
from __future__ import annotations

import argparse
import dataclasses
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
from editia_lib import fonts, instructions, looks, media, notes, render, vedp, view, voice  # noqa: E402
from editia_lib.common import (  # noqa: E402
    FPS, INSTRUCTIONS_FILE, ORIENTATION_NAME, RULES, SKILL_DIR, STATE_FILE, EditiaError, Work, backup, canvas_of, ends_whole,
    fmt_length, fmt_speed, fmt_time, form_of, next_free, nfkc, parse_time, read_json, read_text, write_atomic, write_json,
)
from editia_lib.plan import compile_plan, excerpt  # noqa: E402

PREVIEW, LAYOUTS = "preview.mp4", "layouts.png"
# 聞き取った文章と、AIが直した文章
HEARD, LINES = "heard.txt", "lines.txt"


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
    # 聞き取りソフトは、声から字幕を作るときだけ要る。なくても、準備はできていることにする
    ready = [m for m in voice.MODELS if voice.find_listener(m)[1] == "ok"]
    print(f"声の聞き取り: {'使えます(' + '、'.join(ready) + ')' if ready else 'まだ使えません(声から字幕を作るときだけ要る。listen を動かすと、入れ方が出る)'}")
    print("準備はできています。" if ok else "上の足りないものを入れてから始めてください。")
    return 0 if ok else 1


# ---------------------------------------------------------------- 2つの木(動画の種類、編集の技術)と、注文票

def _trees() -> tuple:
    trees = notes.load()
    for tree, folder in zip(trees, ("kinds", "techniques")):
        if tree.broken:
            print(f"注意: {folder}/ に、読めないメモがあります({'、'.join(tree.broken)})。ほかのメモは使えます。\n")
    return trees


def cmd_kinds(args) -> int:
    """動画の種類の一覧か、その種類について知っていること。2つなら、決め方の違い。"""
    kinds, cards = _trees()
    if not args.names:
        print("動画の種類。言われた言葉と、録画のコマから、いちばん近いものをAIが選ぶ。")
        print("\n".join("  " + l for l in kinds.listing(notes.NONE, notes.describe_kind)))
        print("選んだら editia order <作品> <種類>。2つで迷ったら editia kinds <種類> <種類> で比べる。")
        return 0
    found = [notes.need_kind(kinds, name) for name in args.names]
    if len(found) > 2:
        raise EditiaError("比べられるのは、2つの種類までです。")
    if len(found) == 1:
        print("\n".join(notes.kind_sheet(kinds, cards, found[0])))
        return 0
    different = notes.compare(kinds, cards, *found)
    print(f"「{found[0].name}」と「{found[1].name}」で、決め方が違う所")
    print("\n".join(different) if different else "  ない。どちらかを聞かずに進める。")
    if different:
        print("言葉や録画から分からない所だけを、1つの質問にまとめて聞く。見せたいものに近いほうを種類に選び、違う所は order の --user か --ai で書き直す。")
    return 0


def cmd_techniques(args) -> int:
    """編集の技術の一覧か、そのカード。"""
    _, cards = _trees()
    if not args.names:
        print("編集の技術。枝に書いてある選び方を読んで、要るものを選ぶ。使う前に editia techniques <名前> でカードを読む(いくつか並べてよい)。")
        print("\n".join("  " + l for l in cards.listing(notes.NONE, notes.describe_card)))
        return 0
    missing = [name for name in args.names if cards.find(name) is None]
    if missing:
        raise EditiaError(f"「{'」「'.join(missing)}」という技術のカードはありません。editia techniques で一覧が出ます。どれにも当たらなければ、できないと伝えてください。")
    print("\n\n".join("\n".join(notes.card_sheet(cards, cards.find(name))) for name in args.names))
    return 0


def cmd_order(args) -> int:
    """注文票。どの種類の動画で、何を、だれが決めたかを残す。"""
    work = Work.open(args.work)
    kinds, cards = _trees()
    order = work.state.get("order")
    if args.kind:
        kind = notes.need_kind(kinds, args.kind)
        order = notes.fill(kinds, cards, kind, order)
        print("\n".join(notes.kind_sheet(kinds, cards, kind, rows=False)) + "\n")
    if not order:
        raise EditiaError("まだ種類が決まっていません。editia kinds の一覧から選んで、editia order <作品> <種類> を動かしてください。")
    for who, changes in (("ai", args.ai), ("user", args.user)):
        for change in changes or []:
            key, sign, value = re.sub("＝", "=", change, count=1).partition("=")
            key, value = nfkc(key).strip(), value.strip()
            if not (key and sign and value):
                raise EditiaError(f"「{change}」を読めません。「長さ=1分」のように書いてください。")
            if value not in notes.FIXED.get(key, (value,)):
                raise EditiaError(f"「{key}」は、{'か'.join(f'「{v}」' for v in notes.FIXED[key])}のどちらかで書いてください。ほかのことは、できないと伝えてください。")
            if key not in order["rows"]:
                print(f"「{key}」は、ふつうの注文票にはない行なので、足しました。")
            order["rows"][key] = {"ask": notes.NEVER, "why": "", **order["rows"].get(key, {}), "value": value, "by": who}
    work.state["order"] = order
    work.save()
    print("\n".join(notes.order_lines(order)))
    waiting = notes.undecided(order)
    if waiting:
        print(f"まだ決まっていない、最初に聞くこと: {'、'.join(waiting)}。言葉や録画から分かるものは --ai で書き、残りを1回にまとめて聞く。")
    shape = work.state.get("shape")
    if shape and ends_whole(shape) != notes.whole_end(work.state, bool(shape.get("as_is"))):
        print("終わり方が変わるので、shape をもう一度動かす。")
    if work.instructions.exists() and any(c.startswith(notes.SOUND) for c in [*(args.user or []), *(args.ai or [])]):
        print("指示ファイルはもうあるので、元の音は、そちらの【元の音】も直す。")
    return 0


# ---------------------------------------------------------------- 録画を受け取る

def _own_size(info: dict) -> list:
    """録画の大きさ。動画は奇数の大きさにできないので、偶数にそろえる。"""
    return [max(2, round(info[k] / 2) * 2) for k in ("width", "height")]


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
    print("次は、この画像を見てから、kinds の一覧でどの種類の動画かを選び、order を動かす。")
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
    print(f"長さと速さ: そのままの速さ {fmt_length(duration)}"
          + "".join(f"、{fmt_length(n)}なら {fmt_speed(duration / n)}" for n in (30, 60, 120, 180) if duration > n * 1.4))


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
        # カットしてよいかを確かめてもらうための、最初と最後の2コマ
        target = next_free(work.checks, "cut", ".jpg")
        looks.contact_sheet(info, [offset + begin, offset + finish - 0.05], target, font, offset=offset, cell=620, columns=2,
                            notes=["ここから", "ここまで"])
        print(f"{target}\n時刻は{base}の時刻。使う人に見せて、この間をカットしてよいかを確かめる(時刻で頼まれたカットなら、いらない)。")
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
    if args.as_is and (args.length or args.speed):
        raise EditiaError("--as-is は、速さも終わり方も変えずに使うときのもの。--length、--speed とは一緒に使えません。")
    before = work.state.get("shape")
    old = before or {}
    duration = recording["duration"]
    # もう編集してある動画などは、速さも、終わり方も、コマ数も変えない
    as_is = args.as_is or bool(old.get("as_is") and not args.length and not args.speed)
    orientation = args.orientation or old.get("orientation") or ("same" if as_is else None)
    if not orientation:
        raise EditiaError("--orientation に portrait(縦型)、landscape(横型)、same(元の形のまま)のどれかを指定してください。")
    head = parse_time(args.head) if args.head is not None else old.get("head", 0.0)
    tail = parse_time(args.tail) if args.tail is not None else old.get("tail", 0.0)
    kept = duration - head - tail
    if kept < 1:
        raise EditiaError(f"最初と最後をカットすると、{fmt_length(max(0, kept))}しか残りません。録画の長さは {fmt_length(duration)} です。")
    whole_end = notes.whole_end(work.state, as_is)
    ending = RULES["view"]["ending_seconds"] if whole_end else 0.0
    if as_is:
        speed = 1.0
    elif args.length:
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
    if not as_is and kept / speed < 3:
        raise EditiaError(f"{fmt_speed(speed)}にすると {fmt_length(kept / speed)} しか残りません。もう少し遅くしてください。")
    shape = {"orientation": orientation, "speed": round(speed, 4), "head": head, "tail": tail, "ending": whole_end}
    if orientation == "same":
        shape["canvas"] = _own_size(recording)
    if as_is:
        shape["as_is"] = True
    if speed == 1 and not whole_end:
        # 速さも終わり方も変えないなら、コマ数も元のまま
        shape["fps"] = media.frame_rate(recording)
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
    still = looks.still_tail(info, shape["start"], shape["content"]) if whole_end else 0.0
    shape["hold"] = round(max(0.0, ending - still), 1)
    if shape["hold"] < 0.4:
        shape["hold"] = 0.0
    shape["total"] = round(shape["content"] + shape["hold"], 3)
    work.state["shape"] = shape
    work.save()
    print(f"{ORIENTATION_NAME[orientation]}({'x'.join(map(str, canvas_of(form_of(shape))))})、"
          f"{'そのままの速さ' if speed == 1 else fmt_speed(speed)}、完成の長さ 約{fmt_length(shape['total'])}")
    if speed > 1:
        print(f"速くした動画: {work.folder / shape['material']['path']}(元の録画は変えていない)")
        if recording["audio"]:
            print("速くしたので、録画の元の音は使えない。")
    if shape["hold"]:
        print(f"動きが終わってすぐ終わる録画なので、最後のコマを約{shape['hold']:g}秒止めて見せる(長さに含めてある)。")
    _warn_margin(recording, form_of(shape))
    if before and work.instructions.exists() and (ends_whole(before) != whole_end or any(
            before.get(k) != shape.get(k) for k in ("speed", "head", "tail", "total", "as_is", "orientation"))):
        _follow_shape(work, before)
    return 0


def _follow_shape(work: Work, before: dict) -> None:
    """形を変えた後で、場面と、指示ファイルに書いてある時刻を、新しい動画に合わせる。"""
    shape = work.shape

    def change(seconds: float) -> float:
        if seconds > before["content"]:
            # 最後のコマを止めてある所は、新しい終わりの続きにする
            return shape["content"] + seconds - before["content"]
        return (seconds * before["speed"] + before["head"] - shape["head"]) / shape["speed"]

    scenes = []
    for scene in work.state.get("scenes", []):
        start, end = (parse_time(fmt_time(min(shape["total"], change(scene[k])), True)) for k in ("start", "end"))
        if end - start > 0.05:
            scenes.append({**scene, "start": start, "end": end})
    if scenes:
        scenes[0]["start"], scenes[-1]["end"] = 0.0, shape["total"]
    drafted = bool(work.state.get("scenes"))
    work.state["scenes"] = scenes
    work.save()
    old, encoding = read_text(work.instructions)
    text, report = instructions.move_times(old, change, shape["total"])
    text = instructions.refresh(text, _hints(work))
    if text != old:
        saved = backup(work.instructions)
        write_atomic(work.instructions, _encode(text, encoding))
        print(f"\n指示ファイルの時刻などを、新しい長さに合わせて直しました(前のものは {saved.relative_to(work.folder)})。")
        for line in report:
            print(f"  - {line}")
    if shape["head"] < before["head"] or shape["tail"] < before["tail"]:
        print("前にカットしていた所が入ったので、その間の絵を look で見て、場面メモと見せ方が合っているかを確かめる。")
        if work.path(HEARD).exists():
            print(f"その間の声の字幕は、まだ入っていない。使う人が直した文章も {LINES} に入れてから、fit を動かすと入る。")
    if drafted:
        print("次は、draft をもう一度動かす(見せ方の画像と確認用の動画を、新しい形で作り直す。"
              + ("--scenes はいらない)。" if scenes else "場面が全部変わったので、analyze からやり直す)。"))


def _estimate(info: dict, speed: float) -> None:
    """長い録画では、読むだけで時間がかかる。少し読んでみて、かかる時間を伝える。"""
    if info["duration"] < 300:
        return
    started = time.time()
    middle = info["duration"] / 2
    media.run(["-ss", f"{middle:.1f}", "-t", "10", "-i", info["path"], "-an", "-f", "null", "-"])
    seconds = (time.time() - started) / 10 * info["duration"] * 1.2
    print(f"{fmt_speed(speed)}の動画を作る。かかる時間の見当: 約{fmt_length(max(10, seconds))}", flush=True)


def _warn_margin(info: dict, form) -> None:
    fit = view.fit_scale(form, info["width"], info["height"])
    canvas_w, canvas_h = canvas_of(form)
    share = info["width"] * fit * info["height"] * fit / (canvas_w * canvas_h)
    if share < 0.8:
        print(f"録画と完成動画の形が違う。全体を映すと、絵は画面の約{share * 100:.0f}%で、残りは余白になる(使う人に伝える。端は切り落とさない)。")


# ---------------------------------------------------------------- どこが動いているか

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
    canvas_w, canvas_h = canvas_of(form_of(work.shape))
    same = (info["width"] >= info["height"]) == (canvas_w >= canvas_h)
    if mode == "A" or (mode == "C" and not scene["place"] and same):
        # 画面の全体を見せる場面は、並べても同じ絵が2つになるだけなので、全体を映す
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


def _hints(work: Work) -> dict:
    """指示ファイルの見出しの説明のうち、速さや終わり方で変わるもの。"""
    return {"sound": "sound_fast" if work.shape.get("material") else "sound",
            "views": "views_ending" if ends_whole(work.shape) else "views"}


def _write_scenes(work: Work) -> None:
    """場面の一覧から、指示ファイルを作る。もうあれば、場面に関わる所だけを直す。"""
    scenes, target = work.state["scenes"], work.instructions
    memo = [instructions.write_line(s["start"], s["end"], s["memo"]) for s in scenes]
    starts = [f"{fmt_time(s['start'], True)} " for s in scenes]
    views = view_lines(work, scenes, work.state["recommend"])
    if not target.exists():
        keep = notes.keeps_sound(work.state) and not work.shape.get("material")
        sound = {"sound": ["残す" if keep else "消す"]} if work.recording["audio"] else {}
        sections = {"memo": memo, "captions": starts, "font": [fonts.GOTHIC], "views": views, "cuts": [], **sound, "bgm": ["なし"]}
        write_atomic(target, instructions.template(str(work.folder), sections, _hints(work)).encode("utf-8-sig"))
        return
    # 使う人が書いたものがあるかもしれないので、ひな形で上書きしない
    text, encoding = read_text(target)
    saved = backup(target)
    written = any(c.text for c in instructions.parse(text).captions)
    for name, body in (("memo", memo), *([] if written else [("captions", starts)]), ("views", views)):
        text = instructions.replace_section(text, name, body)
    write_atomic(target, _encode(instructions.refresh(text, _hints(work)), encoding))
    print(f"指示ファイルの【場面メモ】と【見せ方】を直しました。書いてある字幕や、ほかの行は、そのままです(前のものは {saved.relative_to(work.folder)})。")


def cmd_draft(args) -> int:
    work = Work.open(args.work)
    shape, info = work.shape, work.material
    _refuse_if_edited(work)
    font = fonts.find_font()
    if args.scenes:
        work.state.update(_read_scenes(args.scenes, shape["total"]))
        _write_scenes(work)
        work.save()
    scenes = work.state.get("scenes")
    if not scenes or not work.instructions.exists():
        raise EditiaError("場面の一覧がありません。analyze の画像を見て scenes.json を作り、--scenes で渡してください。")
    looks.layouts_image(work.state, info, work.path(LAYOUTS), font)
    key = [shape[k] for k in ("speed", "head", "tail", "total")]
    if work.state.get("preview_for") != key or not work.path(PREVIEW).exists():
        render.render_preview(_preview_plan(shape, info), font, work.path(PREVIEW), info["audio"])
        work.state["preview_for"] = key
        work.save()
    print("ラフ案ができました。次の3つを、まとめて渡す。")
    print(f"  見せ方の画像: {work.path(LAYOUTS)}")
    print(f"  確認用の動画: {work.path(PREVIEW)}({fmt_time(shape['total'], True)})")
    print(f"  指示ファイル: {work.instructions}")
    for name in dict.fromkeys(s["place"] for s in scenes if s["place"] and s["box"]):
        _warn_small_gain(work, name, next(s["box"] for s in scenes if s["place"] == name))
    print("渡す前に、見せ方の画像を自分の目で見て、枠と見本が絵に合っているかを確かめる。")
    return 0


def _warn_small_gain(work: Work, name: str, box: list) -> None:
    info = work.material
    gain = view.gain(box, form_of(work.shape), info["width"], info["height"], work.state.get("caption_position", "bottom"))
    if gain < RULES["view"]["weak_zoom"]:
        print(f"注意: 「{name}」に寄っても、全体を映すときの約{gain:.1f}倍で、ほとんど変わらない。枠が広ければ狭くし"
              "(余白は自動で付く)、それでも変わらなければ、その場面は全体にする。")


def _preview_plan(shape: dict, info: dict) -> dict:
    fps = shape.get("fps", FPS)
    content, hold = round(shape["content"] * fps), round(shape["hold"] * fps)
    return {"fps": fps, "total": content + hold, "source": info,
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
    """指示ファイルの【見せ方】、【字幕のフォント】と、字幕の位置を直す。"""
    work = Work.open(args.work)
    _refuse_if_edited(work)
    views, scenes = bool(args.mode or args.set), work.state.get("scenes")
    if not (views or args.captions or args.font):
        raise EditiaError("変えるものを書いてください。見せ方なら A、B、C か --set、字幕の位置なら --captions、字幕の文字なら --font です。")
    if not work.instructions.exists() or views and not scenes:
        raise EditiaError("まだラフ案がありません。先に draft を動かしてください。" if views else "まだ指示ファイルがありません。先に draft か fit を動かしてください。")
    updated, encoding = read_text(work.instructions)
    text = updated
    if views:
        lines = _changed_views(work, text, args)
        updated = instructions.replace_section(updated, "views", lines)
    if args.font:
        updated = instructions.replace_section(updated, "font", [args.font.strip()])
    if args.captions:
        work.state["caption_position"] = args.captions
    if args.mode:
        work.state["recommend"] = args.mode
    if updated != text:
        backup(work.instructions)
        write_atomic(work.instructions, _encode(updated, encoding))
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


def _changed_views(work: Work, text: str, args) -> list:
    """選ばれた見せ方を入れた、【見せ方】の新しい行。"""
    scenes = work.state["scenes"]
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
    return [instructions.write_line(*line) for line in _merge_views(lines)]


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
        raise EditiaError(f"指示ファイル({INSTRUCTIONS_FILE})がありません。先に draft か、声の字幕なら fit を動かしてください。")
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
    for text, _, spoken in todo:
        words.setdefault(text, {"phrases": []} if spoken else {"reading": "", "phrases": []})
    write_json(work.words, words)
    print(f"字幕の区切りと読みが、まだ足りません。AIが {work.words} に書き足してください(使う人には聞かない)。")
    print('  phrases: 改行してもよい所で分けた文章(つなぐと元の文章になる)。 reading: 全部をかなにした読み(声の字幕では、いらない)。')
    print('  例 "体は青で塗ります": {"reading": "からだはあおでぬります", "phrases": ["体は", "青で", "塗ります"]}')
    for text, why, spoken in todo:
        print(f"  - 「{text}」: {why}{'(声の字幕)' if spoken else ''}")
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
        if result.written:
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
    print(f"問題はありません。完成の長さ {fmt_time(plan['total'] / plan['fps'], True)}、字幕 {len(plan['captions'])}個。")
    _print_captions(plan)
    return 0


def _print_captions(plan: dict) -> None:
    spoken = [c for c in plan["captions"] if c["voice"]]
    for item in [c for c in plan["captions"] if not c["voice"]] + spoken[:8]:
        print(f"  {fmt_time(item['from'] / plan['fps'], True)}-{fmt_time(item['to'] / plan['fps'], True)} "
              f"{' / '.join(item['lines'])}{'(声)' if item['voice'] else ''}")
    if len(spoken) > 8:
        print(f"  ほかに、声の字幕が{len(spoken) - 8}個")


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
    print(f"文章のある字幕: {sum(1 for c in parsed.captions + parsed.voice if c.text)}個。続けて check を動かす。")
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


def _write_video(work: Work, plan: dict, font, target: Path) -> Path:
    """設計図を動画にして、決めた内容のとおりかを確かめる。作ったときの指示の写しを返す。"""
    render.render_final(plan, font, target)
    made = media.probe(target)
    loud = plan["sound"]["original"] or bool(plan["sound"]["bgm"])
    if abs(made["duration"] - plan["total"] / plan["fps"]) > 0.2 or [made["width"], made["height"]] != plan["canvas"] or made["audio"] != loud:
        target.unlink()
        raise EditiaError(f"書き出した動画が、決めた内容と違います({made['duration']}秒、{made['width']}x{made['height']}、音{'あり' if made['audio'] else 'なし'})。")
    # この動画を作ったときの指示を残す。指示ファイルをAIや使う人がじかに直しても、前の形に戻れる
    kept = work.path("old") / f"instructions-{target.stem}.txt"
    kept.parent.mkdir(exist_ok=True)
    write_atomic(kept, work.instructions.read_bytes())
    return kept


def _print_sheets(sheets: list) -> None:
    print("見直し用の画像(渡す前に、全部を自分の目で見る):")
    for sheet in sheets:
        print(f"  {sheet}")


def _make_sample(work: Work, result, args) -> int:
    """どちらがよいかを選んでもらうための、途中だけの動画。"""
    plan, fps, length = result.plan, result.plan["fps"], work.shape["total"]
    begin = parse_time(args.start) if args.start else 0.0
    finish = min(length, parse_time(args.end)) if args.end else length
    if finish <= begin:
        raise EditiaError(f"終わりの時刻が、始まりより前か、動画の長さ({fmt_time(length, True)})より後です。")
    start, end = (result.to_final(round(seconds * fps)) for seconds in (begin, finish))
    if end - start < fps:
        raise EditiaError("見本が1秒もありません。もっと長くするか、【カット】で消えない所にしてください。")
    target = next_free(work.folder, "sample", ".mp4")
    part = excerpt(plan, start, end)
    kept = _write_video(work, part, result.font, target)
    sheets = looks.review_sheets(target, part, work.checks, f"review-{target.stem}", fonts.find_font())
    print(f"短い見本: {target}(確認用の動画の {fmt_time(begin, True)}-{fmt_time(finish, True)} の所)")
    _print_sheets(sheets)
    print(f"比べてもらうなら、指示ファイルを直して、同じ所でもう一度動かす。この見本の指示は {kept} にあるので、選ばれたら戻せる。")
    return 0


def cmd_make(args) -> int:
    work = Work.open(args.work)
    _refuse_if_edited(work)
    result, code = _ready_plan(work)
    if not result:
        return code
    if args.start or args.end:
        return _make_sample(work, result, args)
    plan = result.plan
    target = next_free(work.folder, "final", ".mp4")
    _write_video(work, plan, result.font, target)
    work.state.setdefault("outputs", []).append(target.name)
    work.save()
    sheets = looks.review_sheets(target, plan, work.checks, f"review-{target.stem.split('-')[-1]}", fonts.find_font())
    print(f"完成動画: {target}({fmt_time(plan['total'] / plan['fps'], True)}、{'x'.join(map(str, plan['canvas']))}、"
          f"元の音{'あり' if plan['sound']['original'] else 'なし'}、BGM{'あり' if plan['sound']['bgm'] else 'なし'})")
    _print_captions(plan)
    if result.notes:
        print("報告すること:")
        for note in result.notes:
            print(f"  - {note}")
    _print_sheets(sheets)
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
    print(f"開く場所: https://yosshu.github.io/video-editor/\n渡す前に、vedp-look {target.name} で、寄った後の絵を自分の目で確かめる。")
    return 0


# ---------------------------------------------------------------- video-editor のファイル

def cmd_srt(args) -> int:
    """字幕だけを、ほかの編集ソフトで読める形で書き出す。"""
    work = Work.open(args.work)
    _refuse_if_edited(work)
    result, code = _ready_plan(work)
    if not result:
        return code
    if not result.plan["captions"]:
        raise EditiaError("書き出す字幕がありません。先に、指示ファイルの【字幕】を書いてください。")

    def clock(frame: int) -> str:
        total = round(frame * 1000 / result.plan["fps"])
        return f"{total // 3600000:02d}:{total // 60000 % 60:02d}:{total // 1000 % 60:02d},{total % 1000:03d}"

    written, spoken = ([c for c in result.plan["captions"] if c["voice"] == kind] for kind in (False, True))
    for stem, items in (("captions", written or spoken), ("captions-voice", spoken if written else [])):
        if not items:
            continue
        blocks = [f"{n}\n{clock(c['from'])} --> {clock(c['to'])}\n" + "\n".join(c["lines"]) + "\n" for n, c in enumerate(items, 1)]
        target = next_free(work.folder, stem, ".srt")
        write_atomic(target, "\n".join(blocks).encode("utf-8"))
        print(f"{'声の字幕' if items is spoken else '書いた字幕'}だけのファイル: {target}")
    print("文章、改行、時刻だけが入っている。文字の大きさや位置は、読み込んだソフトで決める。")
    parsed = instructions.parse(read_text(work.instructions)[0])
    if any(l.raw.strip() for l in parsed.cuts):
        print("途中のカットがあるので、時刻は、カットした後の動画に合わせてある。")
    if result.notes:
        print("報告すること:\n" + "\n".join(f"  - {note}" for note in result.notes))
    return 0


def cmd_vedp_look(args) -> int:
    """使う人がカット割りした .vedp の、編集画面の時刻ごとの絵を見る。"""
    source = Path(args.file).expanduser().resolve()
    project = vedp.load(source)
    videos = vedp.main_videos(project)
    if not videos:
        raise EditiaError("このファイルには、動画が置かれていません。")
    fps = vedp.fps_of(project)
    given = [Path(m).expanduser().resolve() for m in args.media or []]
    out = Path(args.out).expanduser() if args.out else source.parent / f"{source.stem}-checks"
    if SKILL_DIR == out.resolve() or SKILL_DIR in out.resolve().parents:
        raise EditiaError("画像は、skill のフォルダの外に作ってください。--out で場所を指定できます。")
    length = max(v["start"] + v["length"] for v in videos)
    used = {v["assetId"] for v in videos}
    with media.workspace() as folder:
        paths, _ = vedp.find_media(project, [source.parent, source.parent.parent, *[g if g.is_dir() else g.parent for g in given]])
        if source.suffix.lower() == ".vedz":
            paths = {**vedp.unpack_media(source, used, folder), **paths}
        missing = [a["name"] for a in project["assets"] if a["id"] in used and a["id"] not in paths]
        if missing:
            raise EditiaError(f"素材の動画が見つかりません: {'、'.join(missing)}\n使う人に場所を聞いて、--media で教えてください。")
        infos = {ident: media.probe(paths[ident]) for ident in used}
        font = fonts.find_font()

        def shot(seconds: float):
            found = vedp.source_time(project, min(seconds * fps, length - 1))
            return (infos[found[0]["id"]], min(found[1], infos[found[0]["id"]]["duration"] - 0.05)) if found else None

        if args.at is not None:
            at = parse_time(args.at)
            found = shot(at)
            if not found:
                raise EditiaError(f"{fmt_time(at, True)} には、動画がないか、速さが途中で変わっています。")
            out.mkdir(parents=True, exist_ok=True)
            target = next_free(out, "look", ".jpg")
            looks.grid_frame(found[0], found[1], target, font, _box(args.box) if args.box else None, found[1] - at)
        else:
            begin = parse_time(args.start) if args.start else 0.0
            finish = min(length / fps, parse_time(args.end)) if args.end else length / fps
            if finish <= begin:
                raise EditiaError("終わりの時刻が、始まりより前です。")
            count = max(1, min(48, args.count))
            times = [begin + (finish - begin) * (i + 0.5) / count for i in range(count)]
            shots = [(*found, fmt_time(t, True), vedp.view_at(project, min(t * fps, length - 1))) for t in times for found in [shot(t)] if found]
            if not shots:
                raise EditiaError("この間には、動画がないか、速さが途中で変わっています。")
            out.mkdir(parents=True, exist_ok=True)
            target = next_free(out, "look", ".jpg")
            looks.timeline_sheet(shots, (project["settings"]["width"], project["settings"]["height"]), target, font)
    print(f"{target}\n時刻は、編集画面の時刻。"
          + ("絵は、拡大する前の素材そのまま。" if args.at is not None else "位置、拡大、トリミングは反映してある。文字、重ねた物、回転、エフェクトは映らない。"))
    print("映像の区切り: " + "、".join(f"{fmt_time(v['start'] / fps, True)}-{fmt_time((v['start'] + v['length']) / fps, True)}" for v in videos[:40])
          + ("、…" if len(videos) > 40 else ""))
    return 0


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
    if not args.caption and not args.zoom:
        raise EditiaError("足すものを、--caption か --zoom で書いてください。")
    zooms = []
    for text in args.zoom or []:
        line = instructions.read_line(1, text)
        if line.status != "ok" or line.start is None or line.end is None or line.end <= line.start:
            raise EditiaError(f"「{text}」を読めません。「0:05-0:12 25,8,75,42」(時刻の範囲と、左,上,右,下の%)の形で書いてください。")
        zooms.append({"start": line.start, "end": line.end, "box": _box(line.text)})
    parsed = instructions.parse("【字幕】\n" + "\n".join(args.caption or []))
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
    font = fonts.find_font()
    if args.style:
        font = fonts.choose(args.style, [source.parent])
        if not font:
            raise EditiaError(f"「{args.style}」というフォントが、このパソコンにありません。使えるもの: {'、'.join(fonts.available_styles())}")
    made, reports = vedp.add_captions(project, entries, font, fresh=bool(args.style))
    if zooms:
        made, more = vedp.add_zooms(made, zooms)
        reports += more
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


# ---------------------------------------------------------------- 声から字幕を作る

def cmd_listen(args) -> int:
    """録画の声を文字にする。"""
    given = Path(args.work).expanduser().resolve()
    if given.is_file() and not (given.parent / STATE_FILE).exists():
        raise EditiaError("listen には、動画ではなく、作品フォルダを渡します。先に start を動かしてください。")
    work = Work.open(given)
    info = work.recording
    if args.transcript:
        segments = voice.read_subtitles(Path(args.transcript).expanduser())
    else:
        if not Path(info["path"]).exists():
            raise EditiaError(f"録画が見つかりません: {info['path']}\n移したのなら relink で新しい場所を教えてください。")
        if not info["audio"]:
            raise EditiaError("この録画には、音が入っていません。")
        print("声を聞き取ります。長い録画では、しばらくかかります。", flush=True)
        segments = voice.listen(info, args.model, args.language, args.hint or "")
    if not segments:
        raise EditiaError("声が見つかりませんでした。声が小さすぎるか、音楽だけの録画の可能性があります。")
    for name in (HEARD, "heard.json"):
        backup(work.path(name))
    write_json(work.path("heard.json"), segments)
    write_atomic(work.path(HEARD), voice.heard_text(segments, info["duration"]).encode("utf-8"))
    print(f"聞き取った文章: {work.path(HEARD)}(時刻は録画の時刻。[〇〇?] は、聞き取りに自信のない所)")
    print(f"次は、これと録画のコマを見て、直した文章を {work.path(LINES)} に書き、fit を動かす。")
    return 0


def cmd_fit(args) -> int:
    """AIが直した文章に声の時刻を付けて、指示ファイルの【声の字幕】に入れる。"""
    work = Work.open(args.work)
    _refuse_if_edited(work)
    shape, info = work.shape, work.recording
    if shape.get("material"):
        raise EditiaError("録画を速くした動画では、声の字幕を出せません(声も残せないため)。声を使うなら、shape を --speed 1 か --as-is で動かし直してください。")
    for name, what in (("heard.json", "聞き取った文章がありません。先に listen を動かしてください。"),
                       (LINES, f"{work.path(LINES)} がありません。聞き取った文章({HEARD})を直して、1行に1文ずつ書いてください。")):
        if not work.path(name).exists():
            raise EditiaError(what)
    lines = [l.strip().lstrip("\ufeff") for l in read_text(work.path(LINES))[0].splitlines() if l.strip()]
    text, encoding = read_text(work.instructions) if work.instructions.exists() else ("", "utf-8-sig")
    parsed = instructions.parse(text)
    named = [l.text for l in parsed.font if l.text]
    font = named and fonts.choose(named[-1], [work.folder, Path(info["path"]).parent]) or fonts.find_font()
    # 並べる見せ方を使っているなら、狭いほうの幅に入る長さに分ける
    beside = any(view.read(l.text, {})["mode"] == "C" for l in parsed.views if l.text)
    form = form_of(shape)
    area = cap.caption_area(form, work.state.get("caption_position", "bottom"),
                            cap.side_layout(form, info["width"], info["height"]) if beside else None)
    pieces, differences, lost = voice.fit(lines, read_json(work.path("heard.json"), "聞き取った文章"), font, area, info["duration"])
    head, length = shape["start"], shape["content"]
    inside, partly = [], []
    for piece in pieces:
        whole, left = piece["spoken"] - piece["start"], min(piece["spoken"], head + length) - max(piece["start"], head)
        if left > 0 and left >= min(whole, 0.3):
            inside.append(piece)
            partly += [piece["text"]] if left < whole - 0.1 else []
    if not inside:
        raise EditiaError("書いた文章が、聞き取った文章と1つも合いませんでした。lines.txt を確かめてください。" if not pieces
                          else "声が全部、最初と最後にカットする所にあります。shape の --head と --tail を確かめてください。")
    rows = [instructions.write_line(max(0.0, p["start"] - head), min(length, p["end"] - head), p["text"]) for p in inside]
    if text:
        saved = backup(work.instructions)
        made = instructions.replace_section(text, "voice", rows)
        if any(l.text for l in parsed.voice):
            print(f"前の【声の字幕】は {saved.relative_to(work.folder)} に残しました。使う人が直した文章があれば、lines.txt にも入っているかを確かめる。")
    else:
        sound = {"sound": ["残す" if notes.keeps_sound(work.state, voice=True) else "消す"]} if info["audio"] else {}
        made = instructions.template(str(work.folder), {"font": [fonts.GOTHIC], "cuts": [], **sound, "bgm": ["なし"], "voice": rows})
    write_atomic(work.instructions, _encode(made, encoding))
    words = _load_words(work)
    for piece in inside:
        words.setdefault(piece["text"], {})["phrases"] = piece["phrases"]
    write_json(work.words, words)
    print(f"【声の字幕】に入れました: {work.instructions}({len(rows)}個)")
    print("\n".join("  " + r for r in rows))
    if differences:
        print("\n聞き取った文章から変えた所(間違って落としたり、言っていないことを足したりしていないかを見る。時刻は録画の時刻):")
        for at, before, after in differences:
            print(f"  {fmt_time(at, True)} {f'「{before}」→「{after}」' if before and after else f'「{before}」を消した' if before else f'「{after}」を足した'}")
    parsed = instructions.parse(made)
    only = dataclasses.replace(parsed, captions=[])
    plans = [(name, compile_plan({**work.state, "caption_position": key}, only, words, font, work.folder).plan)
             for key, name in (("bottom", "下"), ("top", "上"))]
    if all(plan and plan["captions"] for _, plan in plans):
        print(f"\n字幕を置く場所の見本(下と上): {looks.position_image(plans, work.checks / 'position.jpg', font)}")
    outside = [p["text"] for p in pieces if p not in inside]
    for what, texts in (("声と結び付かず、入れなかった文章", lost), ("最初と最後にカットする所の声なので、入れなかった文章", outside),
                        ("最初と最後のカットで、声の一部がなくなる文章(残った声に合っているかを確かめる)", partly)):
        if texts:
            print(f"\n{what}:\n" + "\n".join(f"  「{x}」" for x in texts))
    if info["audio"] and any("消" in l.text for l in parsed.sound):
        print("\n注意: 【元の音】が「消す」なので、声が聞こえない。声を聞かせるなら「残す」に直す。")
    return 0


# ---------------------------------------------------------------- 続きから

def _print_status(work: Work) -> int:
    state = work.state
    print(f"作品「{state['name']}」: {work.folder}")
    recording = state["recording"]
    exists = Path(recording["path"]).exists()
    print(f"録画: {recording['path']}{'' if exists else '(見つからない。使う人に場所を聞いて relink を動かす)'}")
    order, shape = state.get("order"), state.get("shape")
    if order:
        decided = "、".join(f"{key}={row['value']}({notes.WHO[row['by']]})" for key, row in order["rows"].items() if row["by"] != "normal")
        print(f"種類: {order['name']}{f'。{decided}' if decided else ''}(くわしくは order <作品>)")
    if not shape:
        waiting = notes.undecided(order) if order else []
        print("次にすること: " + ("kinds の一覧でどの種類の動画かを選び、order を動かす。" if not order else
                                f"{'、'.join(waiting)}をまとめて聞いて、shape を動かす。" if waiting else "shape を動かす。"))
        return 0
    print(f"形: {ORIENTATION_NAME[shape['orientation']]}、{'そのままの速さ' if shape['speed'] == 1 else fmt_speed(shape['speed'])}、約{fmt_length(shape['total'])}")
    if state.get("edited"):
        print(f"video-editor で直したファイルを正としている: {work.path(state['edited'])}")
        print("次にすること: 頼まれた字幕などは vedp-add で書き足す。書き出しは video-editor でしてもらう。")
        return 0
    heard = work.path(HEARD).exists()
    if heard:
        print(f"聞き取った文章: {work.path(HEARD)}")
    if not work.instructions.exists():
        print(f"次にすること: 聞き取った文章を読んで {LINES} を書き、fit を動かす。" if heard else
              "次にすること: 見せ方や、書いた字幕を使うなら、analyze を動かし、scenes.json を作って draft を動かす。声から字幕を作るなら listen を動かす。")
        return 0
    scenes = state.get("scenes") or []
    for number, scene in enumerate(scenes, 1):
        print(f"  {number}  {fmt_time(scene['start'], True)}-{fmt_time(scene['end'], True)} {scene['memo']}{'(' + scene['place'] + ')' if scene['place'] else ''}")
    parsed = instructions.parse(read_text(work.instructions)[0])
    filled, spoken = (sum(1 for c in lines if c.text) for lines in (parsed.captions, parsed.voice))
    if scenes:
        print(f"見せ方の画像: {work.path(LAYOUTS)}\n確認用の動画: {work.path(PREVIEW)}")
    print(f"指示ファイル: {work.instructions}(文章のある字幕 {filled}個{f'、声の字幕 {spoken}個' if spoken else ''})")
    if heard and not spoken:
        print(f"声の字幕は、まだ入っていない({LINES} を書いて fit を動かすと入る)。")
    if any(l.raw.strip() for l in parsed.cuts):
        print("途中のカットがあるので、完成動画は、上の長さより短い。")
    modes = "、".join(l.raw.strip() for l in parsed.views if l.text)
    print(f"今の見せ方: {modes or '全体'}")
    outputs = [n for n in state.get("outputs", []) if work.path(n).exists()]
    if outputs:
        newer = work.instructions.stat().st_mtime > work.path(outputs[-1]).stat().st_mtime
        print(f"完成動画: {work.path(outputs[-1])}{'(指示ファイルは、このあとに直されている)' if newer else ''}")
        print("次にすること: 直したい所を聞く。" if not newer else "次にすること: check を動かし、問題がなければ make で作り直す。")
    elif state.get("exported") and work.path(state["exported"]).exists():
        print(f"渡した編集ファイル: {work.path(state['exported'])}")
        print("次にすること: 使う人が仕上げるなら、ここまで。直したファイルが返ってきたら receive。続きを頼まれたら、字幕を聞いて check、make。")
    elif filled:
        print("次にすること: 字幕が書き終わっているかを聞き、終わっていれば check、make の順に動かす。")
    elif spoken:
        print("次にすること: 【声の字幕】を使う人に見せて、直したい所を聞く。なければ check、make の順に動かす。")
    else:
        print("次にすること: 見せ方の返事と、字幕を待つ(字幕なしで作るかも聞いてよい)。")
    return 0


def cmd_status(args) -> int:
    return _print_status(Work.open(args.work))


# ---------------------------------------------------------------- 入口

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="editia.py", description="動画の編集を、ラフ案から完成まで手伝う。")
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
    p = add("kinds", cmd_kinds, "動画の種類の一覧を出す。1つ書けば、その種類について知っていること。2つ書けば、決め方の違い")
    p.add_argument("names", nargs="*", metavar="種類")
    p = add("techniques", cmd_techniques, "編集の技術の一覧を出す。名前を書けば、そのカード(使い方)")
    p.add_argument("names", nargs="*", metavar="名前")
    p = add("order", cmd_order, "注文票。種類を決めて「ふつうの値」で埋め、決まったことを書く")
    p.add_argument("work", help="作品フォルダ")
    p.add_argument("kind", nargs="?", metavar="種類", help="書けば、その種類について知っていることも出す。変えても、もう決めた行は残る")
    p.add_argument("--user", action="append", metavar="項目=内容", help="使う人が決めたこと(何度でも)")
    p.add_argument("--ai", action="append", metavar="項目=内容", help="録画などを見て、AIが決めたこと(何度でも)")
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
    p.add_argument("--as-is", action="store_true", help="速さ、終わり方、コマ数を変えず、元の音も残す(話している動画や、もう編集してある動画)。初めて形を決めるときに --orientation がなければ、画面の形も元のまま")
    p.add_argument("--orientation", choices=["portrait", "landscape", "same"], help="portrait(縦型)、landscape(横型)、same(元の形のまま)")
    p.add_argument("--head", help="最初からカットする長さ(録画の時刻で。例 0:05)")
    p.add_argument("--tail", help="最後からカットする長さ(録画の時刻で。例 0:10)")
    p = add("analyze", cmd_analyze, "いつ、どこが動いているかの見当を付ける")
    p.add_argument("work", help="作品フォルダ")
    p = add("draft", cmd_draft, "ラフ案の3つ(見せ方の画像、確認用の動画、指示ファイル)を作る")
    p.add_argument("work", help="作品フォルダ")
    p.add_argument("--scenes", help="AIが書いた場面の一覧(scenes.json)。形を変えた後に作り直すだけなら、いらない")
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
    p = add("make", cmd_make, "完成動画と、見直し用の画像を作る。時刻を付けると、その間だけの短い見本を作る")
    p.add_argument("work", help="作品フォルダ")
    p.add_argument("--from", dest="start", help="短い見本の、始まりの時刻(確認用の動画の時刻)")
    p.add_argument("--to", dest="end", help="短い見本の、終わりの時刻")
    p = add("vedp", cmd_vedp, "video-editor の編集ファイル(.vedp)を作る")
    p.add_argument("work", help="作品フォルダ")
    p.add_argument("--package", action="store_true", help="素材ごと1つにまとめた .vedz も作る")
    p.add_argument("--convert", action="store_true", help="録画がブラウザで開けないとき、開ける形の写しを作って使う")
    p = add("srt", cmd_srt, "字幕だけを、ほかの編集ソフトで読める .srt で書き出す")
    p.add_argument("work", help="作品フォルダ")
    p = add("vedp-look", cmd_vedp_look, "使う人が編集した .vedp / .vedz の絵を、編集画面の時刻で並べて見る")
    p.add_argument("file")
    p.add_argument("--from", dest="start", help="始まりの時刻")
    p.add_argument("--to", dest="end", help="終わりの時刻")
    p.add_argument("--count", type=int, default=24, help="コマの数(48まで)")
    p.add_argument("--at", help="この時刻の1コマを、位置(%%)の目盛り付きで出す")
    p.add_argument("--box", help="--at の画像に描く枠。左,上,右,下(%%)")
    p.add_argument("--media", action="append", help="素材の動画か、それがあるフォルダ(見つからないときだけ)")
    p.add_argument("--out", help="画像を置くフォルダ(省くと、ファイルの隣)")
    p = add("vedp-read", cmd_vedp_read, ".vedp の中身を、読める一覧にする")
    p.add_argument("file")
    p = add("vedp-check", cmd_vedp_check, ".vedp の形に誤りがないかを調べる")
    p.add_argument("file")
    p.add_argument("--before", help="比べる相手(書き足す前のファイル)")
    p = add("vedp-add", cmd_vedp_add, ".vedp に字幕や寄る動きを書き足した、新しいファイルを作る")
    p.add_argument("file")
    p.add_argument("--caption", action="append", help="「0:05 文章」か「0:05-0:08 文章」。時刻は、そのファイルを video-editor で開いたときの時刻(確認用の動画の時刻ではない)")
    p.add_argument("--style", metavar="文字", help="もうある文字に似せず、標準の見た目で字幕を足す。ゴシック体、明朝体、丸ゴシック体、またはフォントの名前")
    p.add_argument("--zoom", action="append", metavar="範囲 場所", help="「0:05-0:12 25,8,75,42」(0:05.5 のような小数も可)。始まりから1.5秒で寄り、終わりから1.5秒で戻る。映像のその場所(左,上,右,下の%%)に寄る")
    p.add_argument("--words", help="読みと区切りの JSON(captions.json と同じ形)")
    p.add_argument("--out", help="新しいファイルの名前")
    p = add("listen", cmd_listen, "録画の声を、文字にする")
    p.add_argument("work", help="作品フォルダ")
    p.add_argument("--model", default=voice.MODEL, help=f"聞き取り用のデータ(ふつうは {voice.MODEL}。小さいのは small)")
    p.add_argument("--language", default="ja", help="話している言葉(ja、en など)")
    p.add_argument("--hint", help="出てくる名前や専門の言葉。聞き間違いが減ることがある")
    p.add_argument("--transcript", metavar="ファイル", help="ほかで作った .srt か .vtt(時刻は録画の時刻)。これを使い、聞き取りはしない")
    p = add("fit", cmd_fit, "直した文章(lines.txt)に声の時刻を付けて、指示ファイルの【声の字幕】に入れる")
    p.add_argument("work", help="作品フォルダ")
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

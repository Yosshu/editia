"""設計図(plan)を ffmpeg で動画や画像にする。"""
from __future__ import annotations

import math
from pathlib import Path

from . import media
from .captions import CAP
from .fonts import Font

# 動きのなめらかさを保つため、寄る計算は少し大きな絵の上でする
MAX_WORKING_SCALE = 1.5
BORDER = 2


def _hex(color: str) -> str:
    return "0x" + color.lstrip("#")


# ---------------------------------------------------------------- 文字

class TextPen:
    """drawtext の指定を作る。文章はファイルに置き、指定の中には短い名前だけを書く。"""

    def __init__(self, folder: Path, font: Font, tag: str = ""):
        """1つの folder で2つ以上のフォントを使うときは、tag を変える。"""
        self.folder, self.font, self.tag, self.count = folder, font, tag, 0
        self.fontfile = font.copy_to(folder, "font" + tag)

    def line(self, text: str, x: str, middle: float, size: float, color: str = "#ffffff",
             outline: float = 0, outline_color: str = "#000000", enable: str = "") -> str:
        """1行を描く。middle は行の真ん中の高さ。"""
        self.count += 1
        name = f"t{self.tag}{self.count:04d}.txt"
        (self.folder / name).write_text(text, encoding="utf-8")
        baseline = middle + self.font.middle_to_baseline * size
        if media.drawtext_has_baseline():
            place = f"y_align=baseline:y={baseline:.1f}"
        else:
            place = f"y={baseline:.1f}-max_glyph_a"
        common = (f"drawtext=fontfile={self.fontfile}:textfile={name}:expansion=none"
                  f":fontsize={size:g}:x={x}:{place}")
        if enable:
            common += f":enable='{enable}'"
        # 太字のないフォントは、同じ色のふちを細く足して太くする
        extra = 0 if self.font.bold else max(1, round(size * self.font.thicken))
        parts = []
        if outline or extra:
            if outline:
                parts.append(f"{common}:fontcolor={_hex(outline_color)}:borderw={outline + extra:g}"
                             f":bordercolor={_hex(outline_color)}")
            parts.append(f"{common}:fontcolor={_hex(color)}:borderw={extra}:bordercolor={_hex(color)}")
        else:
            parts.append(f"{common}:fontcolor={_hex(color)}")
        return ",".join(parts)


def caption_filters(pen: TextPen, plan: dict, still: bool = False) -> list:
    out = []
    for item in plan["captions"]:
        height = item["size"] * CAP["line_height"]
        first = item["middle"] - height * (len(item["lines"]) - 1) / 2
        enable = "" if still else f"between(n,{item['from']},{item['to'] - 1})"
        for index, text in enumerate(item["lines"]):
            out.append(pen.line(
                text, f"{item['center']:g}-text_w/2", first + height * index, item["size"],
                CAP["color"], item["outline"], CAP["outline_color"], enable))
    return out


def _caption_graph(pen: TextPen, plan: dict) -> list:
    """[scene] に字幕を描いて [out] にする。

    字幕が何百もあると、全部を毎コマ調べて遅くなるので、いくつかの字幕ごとに区切って描き、つなぐ。
    """
    captions = plan["captions"]
    group = max(30, math.ceil(len(captions) / 16))
    edges = sorted({0, plan["total"], *(c["from"] for c in captions[group::group])})
    pieces = list(zip(edges, edges[1:]))
    if len(pieces) == 1:
        return ["[scene]" + ",".join(caption_filters(pen, plan) + ["format=yuv420p"]) + "[out]"]
    graph = [f"[scene]split={len(pieces)}" + "".join(f"[s{i}]" for i in range(len(pieces)))]
    for index, (a, b) in enumerate(pieces):
        own = [{**c, "from": max(a, c["from"]) - a, "to": min(b, c["to"]) - a} for c in captions if c["from"] < b and c["to"] > a]
        graph.append(f"[s{index}]trim=start_frame={a}:end_frame={b}," + ",".join(
            ["setpts=PTS-STARTPTS"] + caption_filters(pen, {"captions": own}) + ["format=yuv420p"]) + f"[c{index}]")
    return graph + ["".join(f"[c{i}]" for i in range(len(pieces))) + f"concat=n={len(pieces)}:v=1:a=0[out]"]


# ---------------------------------------------------------------- 絵の動き

def _track(first: float, changes: list, clock: str) -> str:
    """値が first から始まり、決まった時間だけゆっくり変わる式。"""
    out = f"{first:.6f}"
    last = first
    for begin, finish, value in changes:
        if abs(value - last) > 1e-9:
            step = f"clip(({clock}-{begin})/{finish - begin},0,1)"
            out += f"+({value - last:.6f})*(1-cos(PI*{step}))/2"
        last = value
    return out


def _camera_filters(plan: dict) -> list:
    """録画を画面に置き、全体と寄りの間をなめらかに動かす。"""
    canvas_w, canvas_h = plan["canvas"]
    source = plan["source"]
    fit = min(canvas_w / source["width"], canvas_h / source["height"])
    views = [plan["first_view"]] + [m["view"] for m in plan["moves"]]
    zoom = max(v["scale"] / fit for v in views)
    still = zoom < 1.0001 and all(abs(v["x"]) < 0.01 and abs(v["y"]) < 0.01 for v in views)
    color = _hex(plan["background"])
    if still:
        w, h = (_even(source["width"] * fit), _even(source["height"] * fit))
        return [f"scale={w}:{h}:flags=lanczos", f"pad={canvas_w}:{canvas_h}:(ow-iw)/2:(oh-ih)/2:{color}", "setsar=1"]
    work = min(MAX_WORKING_SCALE, max(1.0, min(zoom, 1 / fit)))
    work_w, work_h = _even(canvas_w * work), _even(canvas_h * work)
    work = work_w / canvas_w
    w, h = _even(source["width"] * fit * work), _even(source["height"] * fit * work)
    total_w, total_h = work_w + BORDER * 2, work_h + BORDER * 2
    # perspective の on は 1 から数えるので、1を引いてコマ番号にする
    clock = "(on-1)"
    tracks = {}
    for axis in ("x", "y", "scale"):
        unit = fit if axis == "scale" else 1
        changes = [(m["from"], m["to"], m["view"][axis] / unit) for m in plan["moves"]]
        tracks[axis] = _track(plan["first_view"][axis] / unit, changes, clock)

    def corner(axis: str, size: int, sign: int) -> str:
        return (f"st(0,{tracks[axis]});st(1,{tracks['scale']});"
                f"{BORDER}+{work:.6f}*({size / 2:g}+({sign * size / 2:g}-ld(0))/ld(1))")

    left, right = corner("x", canvas_w, -1), corner("x", canvas_w, 1)
    top, bottom = corner("y", canvas_h, -1), corner("y", canvas_h, 1)
    warp = (f"perspective=x0='{left}':y0='{top}':x1='{right}':y1='{top}'"
            f":x2='{left}':y2='{bottom}':x3='{right}':y3='{bottom}'"
            ":interpolation=cubic:sense=source:eval=frame")
    return [f"scale={w}:{h}:flags=lanczos",
            f"pad={total_w}:{total_h}:(ow-iw)/2:(oh-ih)/2:{color}", warp,
            f"scale={canvas_w}:{canvas_h}:flags=bicubic", "setsar=1"]


def _even(value: float) -> int:
    return max(2, int(round(value / 2)) * 2)


def _picture_graph(plan: dict, source: str, still: bool = False) -> list:
    """[source] から、字幕の手前までの絵 [scene] を作る。"""
    panels, side = plan["panels"], plan["side"]
    camera = ",".join(_camera_filters(plan))
    if not panels:
        return [f"[{source}]{camera}[scene]"]
    count = len(panels)
    graph = [f"[{source}]split={count + 1}[main]" + "".join(f"[o{i}]" for i in range(count)),
             f"[main]{camera}[base0]"]
    left, top, right, bottom = side["panel"]
    ox, oy, ox2, oy2 = side["overview"]
    for index, panel in enumerate(panels):
        chain = (f"scale={ox2 - ox}:{oy2 - oy}:flags=lanczos,setsar=1,format=yuva444p,"
                 f"pad={right - left}:{bottom - top}:{ox - left}:{oy - top}:{_hex(plan['background'])}")
        if not still:
            if panel["fade_in"]:
                chain += f",fade=t=in:s={panel['from']}:n={panel['fade_in']}:alpha=1"
            if panel["fade_out"]:
                chain += f",fade=t=out:s={panel['to'] - panel['fade_out']}:n={panel['fade_out']}:alpha=1"
        enable = "" if still else f":enable='between(n,{panel['from']},{panel['to'] - 1})'"
        graph.append(f"[o{index}]{chain}[p{index}]")
        graph.append(f"[base{index}][p{index}]overlay={left}:{top}:format=yuv444{enable}[base{index + 1}]")
    graph.append(f"[base{count}]null[scene]")
    return graph


# ---------------------------------------------------------------- 素材を読む

def _segment_inputs(plan: dict, with_audio: bool) -> tuple:
    """使う部分だけを読み、つないで [cut] と [voice] にする。"""
    source, fps = plan["source"], plan["fps"]
    # コマの間隔が一定でない録画では、始まりの時刻に映っているコマが、ずっと前に記録されていることがある
    early = 10.0 if source.get("vfr") else 0.0
    args, graph, names, voices = [], [], [], []
    shape = media.normalize_filter(source)
    for index, part in enumerate(plan["segments"]):
        lead = min(early, part["src"])
        length = part["frames"] / fps
        args += ["-ss", f"{part['src'] - lead:.4f}", "-t", f"{lead + length + 0.5:.4f}", "-i", source["path"]]
        skip = round(lead * fps)
        count = part["frames"] + part["hold"]
        graph.append(
            f"[{index}:v:0]{shape},fps={fps}:start_time=0,trim=start_frame={skip}:end_frame={skip + part['frames']},"
            f"setpts=PTS-STARTPTS,tpad=stop_mode=clone:stop=-1,trim=end_frame={count},"
            f"setpts=N/{fps}/TB[v{index}]")
        names.append(f"[v{index}]")
        if with_audio:
            whole = count / fps
            graph.append(
                f"[{index}:a:0]aresample=48000:async=1:first_pts=0,{media.to_stereo(source.get('channels', 2))},"
                f"atrim=start={lead:.4f}:end={lead + length:.4f},asetpts=PTS-STARTPTS,"
                f"afade=t=in:d=0.01,afade=t=out:st={max(0, length - 0.01):.4f}:d=0.01,"
                f"apad=whole_len={round(whole * 48000)},atrim=end={whole:.4f}[a{index}]")
            voices.append(f"[a{index}]")
    if len(names) == 1:
        graph.append(f"{names[0]}null[cut]")
    else:
        graph.append(f"{''.join(names)}concat=n={len(names)}:v=1:a=0[cut]")
    if with_audio:
        graph.append(f"{''.join(voices)}concat=n={len(voices)}:v=0:a=1[voice]" if len(voices) > 1
                     else f"{voices[0]}anull[voice]")
    return args, graph


def _graph_args(folder: Path, graph: list) -> list:
    """長い指定はファイルに書いて渡す(Windows では、コマンドの長さに上限がある)。"""
    text = ";\n".join(graph)
    if len(text) < 6000:
        return ["-filter_complex", text]
    (folder / "graph.txt").write_text(text, encoding="utf-8")
    option = "-/filter_complex" if media.major_version() >= 7 else "-filter_complex_script"
    return [option, "graph.txt"]


# ---------------------------------------------------------------- 完成動画

def render_final(plan: dict, font: Font, target: Path) -> Path:
    fps, total = plan["fps"], plan["total"]
    length = total / fps
    sound = plan["sound"]
    with media.workspace() as folder:
        pen = TextPen(folder, font)
        args, graph = _segment_inputs(plan, sound["original"])
        graph += _picture_graph(plan, "cut") + _caption_graph(pen, plan)
        tracks = ["[voice]"] if sound["original"] else []
        if sound["bgm"]:
            song = sound["bgm"]
            args += ["-stream_loop", "-1", "-i", song["path"]]
            index = len(plan["segments"])
            # 途中だけの見本では、曲もその所から始まり、最後を小さくしない
            fade, begin = song["fade_out"], song.get("start", 0)
            used = f"atrim=start={begin:.4f}:end={begin + length:.4f}" if begin else f"atrim=end={length:.4f}"
            graph.append(
                f"[{index}:a:0]aresample=48000,{media.to_stereo(song['channels'])},"
                f"{used},asetpts=PTS-STARTPTS,volume={song['volume'] / 100:g}"
                + (f",afade=t=out:st={length - fade:.4f}:d={fade:.4f}" if fade else "") + "[song]")
            tracks.append("[song]")
        sound_args = ["-an"]
        if tracks:
            if len(tracks) == 2:
                graph.append("".join(tracks) + "amix=inputs=2:duration=first:dropout_transition=0,volume=2,"
                             "alimiter=limit=0.95:level=0[mix]")
            else:
                graph.append(f"{tracks[0]}anull[mix]")
            sound_args = ["-map", "[mix]", "-c:a", "aac", "-b:a", "192k", "-t", f"{length:.4f}"]
        media.run(
            args + _graph_args(folder, graph)
            + ["-map", "[out]", "-frames:v", str(total), "-r", str(fps)] + media.h264(18) + sound_args + ["out.mp4"],
            cwd=folder, total=length, label="書き出し")
        return media.finish(folder / "out.mp4", target)


def render_still(plan: dict, font: Font, at: float, folder: Path, name: str) -> Path:
    """見せ方の見本。録画の at 秒のコマに、置き方と字幕を当てはめた1枚。"""
    info = plan["source"]
    media.grab(info, at, folder / "still.png")
    pen = TextPen(folder, font)
    pen.count = sum(1 for _ in folder.glob("t*.txt"))
    graph = ["[0:v]scale=iw:ih:out_color_matrix=bt709:out_range=tv,format=yuv444p[cut]"] + _picture_graph(plan, "cut", still=True)
    graph.append("[scene]" + ",".join(caption_filters(pen, plan, still=True) + [media.TO_IMAGE]) + "[out]")
    media.run(["-i", "still.png"] + _graph_args(folder, graph) + ["-map", "[out]", "-frames:v", "1", "-f", "image2", name], cwd=folder)
    return folder / name


# ---------------------------------------------------------------- 倍速の素材と、確認用の動画

def render_fast(info: dict, speed: float, target: Path) -> Path:
    """録画を速くした動画を、別のファイルに作る。音は入れない。"""
    longest = max(info["width"], info["height"])
    shrink = min(1.0, 3840 / longest)
    w, h = _even(info["width"] * shrink), _even(info["height"] * shrink)
    length = info["duration"] / speed
    # 古い ffmpeg では、終わりの時刻が速くする前のまま伝わり、最後のコマが延々と続くので、長さを決めておく
    chain = f"setpts=(PTS-STARTPTS)/{speed:.6f},fps=30:start_time=0,trim=end_frame={max(1, math.ceil(length * 30))},{media.normalize_filter(info)},scale={w}:{h}:flags=lanczos,setsar=1"
    with media.workspace() as folder:
        media.run(["-i", info["path"], "-map", "0:v:0", "-an", "-sn", "-dn", "-vf", chain, "-r", "30"]
                  + media.h264(17, keyframes=30) + ["out.mp4"], cwd=folder, total=length, label="速くした動画")
        return media.finish(folder / "out.mp4", target, replace=True)


def render_copy(info: dict, target: Path) -> Path:
    """ブラウザで開けない形式の録画を、同じ速さのまま、開ける形に変えた写しを作る。"""
    with media.workspace() as folder:
        w, h = _even(info["width"]), _even(info["height"])
        media.run(["-i", info["path"], "-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn",
                   "-vf", f"{media.normalize_filter(info)},scale={w}:{h},setsar=1"]
                  + media.h264(17, keyframes=30) + ["-c:a", "aac", "-b:a", "192k", "out.mp4"],
                  cwd=folder, total=info["duration"], label="写し")
        return media.finish(folder / "out.mp4", target, replace=True)


def render_preview(plan: dict, font: Font, target: Path, with_audio: bool) -> Path:
    """時刻を大きく出した、確認用の動画。絵を隠さないように、時刻は絵の上の帯に書く。"""
    source, fps, total = plan["source"], plan["fps"], plan["total"]
    shrink = min(1.0, 960 / max(source["width"], source["height"]))
    w, h = _even(source["width"] * shrink), _even(source["height"] * shrink)
    band = 130
    length = total / fps
    with media.workspace() as folder:
        pen = TextPen(folder, font)
        args, graph = _segment_inputs(plan, with_audio)
        size = min(96, w // 5)
        clock = "%{eif\\:trunc(n/" + f"{fps * 60}" + ")\\:d}\\:%{eif\\:mod(trunc(n/" + str(fps) + ")\\,60)\\:d\\:2}"
        if length >= 3600:
            clock = ("%{eif\\:trunc(n/" + f"{fps * 3600}" + ")\\:d}\\:%{eif\\:mod(trunc(n/" + f"{fps * 60}"
                     + ")\\,60)\\:d\\:2}\\:%{eif\\:mod(trunc(n/" + str(fps) + ")\\,60)\\:d\\:2}")
        graph.append(
            f"[cut]scale={w}:{h}:flags=area,setsar=1,pad={w}:{h + band}:0:{band}:0x101012,"
            f"drawtext=fontfile={pen.fontfile}:text='{clock}':fontsize={size}:fontcolor=white"
            f":x=(w-text_w)/2:y=({band}-text_h)/2,format=yuv420p[out]")
        sound_args = ["-map", "[voice]", "-c:a", "aac", "-b:a", "128k"] if with_audio else ["-an"]
        media.run(args + _graph_args(folder, graph)
                  + ["-map", "[out]", "-frames:v", str(total), "-r", str(fps)] + media.h264(23, keyframes=15)
                  + sound_args + ["out.mp4"],
                  cwd=folder, total=length, label="確認用の動画")
        return media.finish(folder / "out.mp4", target, replace=True)


# ---------------------------------------------------------------- 画像を並べる

def compose(folder: Path, width: int, height: int, color: str, pictures: list, filters: list, target: Path) -> Path:
    """何枚かの画像を1枚に置き、文字や枠を描く。pictures は [(ファイル名, 左, 上)]。"""
    # 画像の枚数が多いと一度に開けないことがあるので、少しずつ重ねる
    media.run(["-f", "lavfi", "-i", f"color=c={_hex(color)}:s={width}x{height}:d=1", "-frames:v", "1",
               "-pix_fmt", "rgb24", "-f", "image2", "page.png"], cwd=folder)
    for start in range(0, len(pictures), 12):
        group = pictures[start:start + 12]
        args, graph, last = ["-i", "page.png"], [], "0:v"
        for index, (name, x, y) in enumerate(group, 1):
            args += ["-i", name]
            graph.append(f"[{last}][{index}:v]overlay={x}:{y}:format=gbrp[s{index}]")
            last = f"s{index}"
        media.run(args + ["-filter_complex", ";".join(graph), "-map", f"[{last}]", "-frames:v", "1",
                          "-pix_fmt", "rgb24", "-f", "image2", "next.png"], cwd=folder)
        (folder / "next.png").replace(folder / "page.png")
    name = "done" + target.suffix
    for start in range(0, max(1, len(filters)), 40):
        chain = ",".join(filters[start:start + 40]) or "null"
        media.run(["-i", "page.png", "-vf", chain, "-frames:v", "1", "-pix_fmt", "rgb24", "-f", "image2", "next.png"], cwd=folder)
        (folder / "next.png").replace(folder / "page.png")
    quality = ["-q:v", "3"] if target.suffix.lower() in (".jpg", ".jpeg") else []
    media.run(["-i", "page.png", "-frames:v", "1"] + quality + ["-f", "image2", name], cwd=folder)
    return media.finish(folder / name, target, replace=True)


def box_filter(box: list, x: int, y: int, w: int, h: int, color: str = "#ff8a00", thick: int = 4) -> str:
    """絵 (x, y, w, h) の中の場所(%)に、枠を描く。"""
    left, top = x + round(box[0] / 100 * w), y + round(box[1] / 100 * h)
    right, bottom = x + round(box[2] / 100 * w), y + round(box[3] / 100 * h)
    return (f"drawbox=x={left}:y={top}:w={max(4, right - left)}:h={max(4, bottom - top)}"
            f":color={_hex(color)}:t={thick}")


def cell_size(width: int, height: int, box_w: int, box_h: int) -> tuple:
    scale = min(box_w / width, box_h / height)
    return _even(width * scale), _even(height * scale)


def rows_needed(count: int, columns: int) -> int:
    return math.ceil(count / columns)

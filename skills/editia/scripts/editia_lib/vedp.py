"""video-editor の編集ファイル(.vedp / .vedz)を書く、読む、書き足す、比べる。"""
from __future__ import annotations

import copy
import datetime
import hashlib
import json
import math
import mimetypes
import re
import shutil
import zipfile
from pathlib import Path

from . import captions as cap
from . import view
from .common import RULES, EditiaError, fmt_time, read_text, scale_of, scaled, write_atomic
from .fonts import Font, browser_font_list, from_browser

MIB = 1024 * 1024
VIDEO, PANEL, OVERVIEW, CAPTIONS, MUSIC, VOICE = 1, 2, 3, 4, 5, 6
LAYER_NAMES = {VIDEO: "映像", PANEL: "全体図の背景", OVERVIEW: "全体図", CAPTIONS: "字幕", MUSIC: "BGM", VOICE: "声の字幕"}
KNOWN_TYPES = {"video", "image", "audio", "text", "shape", "solid", "filter", "scene", "framebuffer",
               "group", "timeControl", "partialFilter", "camera", "audioWave", "particles"}
TYPE_NAMES = {"video": "動画", "image": "画像", "audio": "音声", "text": "文字", "shape": "図形"}


# ---------------------------------------------------------------- 素材

def fingerprint(path: Path) -> str:
    """video-editor が素材を見分けるための値。大きさと、先頭と末尾の 1MiB から作る。"""
    size = path.stat().st_size
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        digest.update(handle.read(MIB))
        if size > MIB:
            handle.seek(max(MIB, size - MIB))
            digest.update(handle.read())
    digest.update(f":{size}".encode())
    return "ht1:" + digest.hexdigest()


def _asset(ident: str, kind: str, info: dict) -> dict:
    path = Path(info["path"])
    stat = path.stat()
    mime = mimetypes.guess_type(path.name)[0] or ("video/mp4" if kind == "video" else "audio/mpeg")
    asset = {
        "id": ident, "kind": kind, "name": path.name, "mimeType": mime, "size": stat.st_size,
        "lastModified": int(stat.st_mtime * 1000), "fingerprint": fingerprint(path), "durationSec": info["duration"],
    }
    if kind == "video":
        asset.update(width=info["width"], height=info["height"], video={"frameRate": info["fps"]})
    else:
        asset["audio"] = {"sampleRate": info["sample_rate"], "channels": info["channels"]}
    return asset


def needs_copy(info: dict) -> bool:
    """ブラウザで開けないことが多い形式か。"""
    return info["codec"] not in ("h264", "vp8", "vp9", "av1") or info.get("pix_fmt", "yuv420p") not in (
        "yuv420p", "yuvj420p", "")


# ---------------------------------------------------------------- 設計図から書く

def _round(value: float, digits: int = 2) -> float:
    value = round(value, digits)
    return int(value) if value == int(value) else value


def _moving(plan: dict, axis: str, start: int, length: int):
    """start から length コマの間の、位置や拡大率。動かなければ数字、動けばキーフレーム。"""
    factor = 100 if axis == "scale" else 1
    keys, last = [], plan["first_view"][axis]
    keys.append({"t": 0, "v": last})
    for move in plan["moves"]:
        value = move["view"][axis]
        if abs(value - last) > 1e-6:
            keys += [{"t": move["from"], "v": last, "ease": "easeInOutSine"}, {"t": move["to"], "v": value}]
        last = value
    # この物が出ている間に関係のあるキーだけを残す。区切りをまたぐ動きは、外側のキーも残す
    finish = start + length
    before = max((i for i, k in enumerate(keys) if k["t"] <= start), default=0)
    after = min((i for i, k in enumerate(keys) if k["t"] >= finish - 1), default=len(keys) - 1)
    used = keys[before:max(before, after) + 1]
    if not used[0].get("ease") and len(used) > 1 and used[1]["t"] <= start:
        used = used[1:]
    if used[-1]["t"] >= finish and len(used) > 1 and not used[-2].get("ease"):
        used = used[:-1]
    if len({round(k["v"], 6) for k in used}) == 1:
        return _round(used[0]["v"] * factor)
    out = []
    for key in used:
        entry = {"t": key["t"] - start, "v": _round(key["v"] * factor, 3)}
        if out and out[-1]["t"] == entry["t"]:
            out.pop()
        if key.get("ease"):
            entry["ease"] = key["ease"]
        out.append(entry)
    return {"keys": out}


def _pieces(plan: dict) -> list:
    """映像を置く単位。止めて見せる所は、同じコマをとても遅く再生する別の物にする。"""
    out = []
    for part in plan["segments"]:
        out.append({"start": part["at"], "length": part["frames"], "offset": part["src"], "still": False})
        if part["hold"]:
            last = part["src"] + (part["frames"] - 1) / plan["fps"]
            out.append({"start": part["at"] + part["frames"], "length": part["hold"], "offset": last, "still": True})
    return out


def _clean(params: dict) -> dict:
    """video-editor の既定値と同じものは書かない。"""
    defaults = {"x": 0, "y": 0, "scale": 100, "offset": 0, "speed": 100, "volume": 100}
    return {k: v for k, v in params.items() if not (k in defaults and v == defaults[k])}


def build(plan: dict, font: Font, name: str) -> dict:
    fps, total = plan["fps"], plan["total"]
    canvas_w, canvas_h = plan["canvas"]
    source, sound = plan["source"], plan["sound"]
    video = _asset("as_video", "video", source)
    assets, objects = [video], []

    def add(kind: str, layer: int, start: int, length: int, params: dict, asset: str = None) -> None:
        entry = {"id": f"ob_editia_{len(objects) + 1:03d}", "type": kind, "layer": layer,
                 "start": int(start), "length": int(length)}
        if asset:
            entry["assetId"] = asset
        entry["params"] = _clean(params)
        entry["effects"] = []
        objects.append(entry)

    for piece in _pieces(plan):
        params = {axis: _moving(plan, axis, piece["start"], piece["length"]) for axis in ("x", "y", "scale")}
        params["offset"] = round(piece["offset"], 3)
        if piece["still"]:
            params["speed"] = 1
        if piece["still"] or not sound["original"]:
            params["mute"] = True
        add("video", VIDEO, piece["start"], piece["length"], params, "as_video")
    side = plan["side"]
    for panel in plan["panels"]:
        left, top, right, bottom = side["panel"]
        fades = {}
        if panel["fade_in"]:
            fades["fadeIn"] = round(panel["fade_in"] / fps, 3)
        if panel["fade_out"]:
            fades["fadeOut"] = round(panel["fade_out"] / fps, 3)
        add("shape", PANEL, panel["from"], panel["to"] - panel["from"], {
            "shape": "rectangle", "width": right - left, "height": bottom - top, "color": plan["background"],
            "x": _round((left + right) / 2 - canvas_w / 2), "y": _round((top + bottom) / 2 - canvas_h / 2), **fades})
        ox, oy, ox2, oy2 = side["overview"]
        for piece in _pieces(plan):
            start = max(piece["start"], panel["from"])
            finish = min(piece["start"] + piece["length"], panel["to"])
            if finish <= start:
                continue
            params = {
                "x": _round((ox + ox2) / 2 - canvas_w / 2), "y": _round((oy + oy2) / 2 - canvas_h / 2),
                "scale": _round(side["overview_scale"] * 100, 3), "mute": True,
                "offset": round(piece["offset"] + (0 if piece["still"] else (start - piece["start"]) / fps), 3),
            }
            if piece["still"]:
                params["speed"] = 1
            if start == panel["from"] and "fadeIn" in fades:
                params["fadeIn"] = fades["fadeIn"]
            if finish == panel["to"] and "fadeOut" in fades:
                params["fadeOut"] = fades["fadeOut"]
            add("video", OVERVIEW, start, finish - start, params, "as_video")
    for item in plan["captions"]:
        # 声の字幕と書いた字幕は、時刻が重なることがあるので、別の段に置く
        add("text", VOICE if item["voice"] else CAPTIONS, item["from"], item["to"] - item["from"], caption_params(
            "\n".join(item["lines"]), item["size"], item["outline"], item["center"] - canvas_w / 2,
            item["middle"] - canvas_h / 2, font))
    if sound["bgm"]:
        song = sound["bgm"]
        assets.append(_asset("as_bgm", "audio", song))
        add("audio", MUSIC, 0, total, {"volume": song["volume"], "loop": True, "fadeOut": round(song["fade_out"], 2)}, "as_bgm")
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    used = sorted({o["layer"] for o in objects})
    return {
        "format": "vedproj", "formatVersion": 1, "generator": {"name": "editia", "version": "1.0.0"},
        "createdAt": now, "updatedAt": now,
        "settings": {"width": canvas_w, "height": canvas_h, "fps": {"num": fps, "den": 1}, "sampleRate": 48000,
                     "audioChannels": 2, "backgroundColor": plan["background"]},
        "assets": assets, "rootSceneId": "sc_main",
        "scenes": [{"id": "sc_main", "name": name[:100], "width": canvas_w, "height": canvas_h,
                    "layers": [{"index": i, "name": LAYER_NAMES[i]} for i in used], "objects": objects}],
    }


def caption_params(text: str, size: float, outline: float, x: float, y: float, font: Font = None) -> dict:
    rule = RULES["caption"]
    return {"text": text, "font": browser_font_list(font), "size": size, "bold": True, "color": rule["color"],
            "outlineWidth": outline, "outlineColor": rule["outline_color"],
            "lineHeight": round(rule["line_height"] * 100), "x": _round(x), "y": _round(y)}


def dump(project: dict) -> bytes:
    return json.dumps(project, ensure_ascii=False, indent=2).encode("utf-8")


def write_package(project: dict, media_paths: dict, target: Path) -> None:
    """素材ごと1つにまとめた .vedz を書く。中身は圧縮しない(video-editor の決まり)。"""
    partial = target.with_name(f".part-{target.name}")
    with zipfile.ZipFile(partial, "w", zipfile.ZIP_STORED, allowZip64=True) as pack:
        pack.writestr("mimetype", "application/x-vedpack")
        pack.writestr("project.vedp", dump(project))
        for asset in project["assets"]:
            path = Path(media_paths[asset["id"]])
            pack.write(path, f"media/{asset['id']}{path.suffix.lower()}")
    partial.replace(target)


def repack(project: dict, source: Path, target: Path) -> None:
    """.vedz の素材はそのままにして、編集の中身だけを入れ替えた、新しい .vedz を書く。"""
    partial = target.with_name(f".part-{target.name}")
    with zipfile.ZipFile(source) as old, zipfile.ZipFile(partial, "w", zipfile.ZIP_STORED, allowZip64=True) as pack:
        for item in old.infolist():
            if item.filename == "project.vedp":
                pack.writestr("project.vedp", dump(project))
                continue
            entry = zipfile.ZipInfo(item.filename, item.date_time)
            entry.file_size = item.file_size
            with old.open(item) as reader, pack.open(entry, "w") as writer:
                shutil.copyfileobj(reader, writer, MIB)
    partial.replace(target)


def unpack_media(source: Path, wanted: set, folder: Path) -> dict:
    """.vedz に入っている素材のうち、要るものだけを folder に取り出す。"""
    paths = {}
    with zipfile.ZipFile(source) as pack:
        for item in pack.infolist():
            name = Path(item.filename)
            if item.filename.startswith("media/") and name.stem in wanted:
                # ファイルの中に書かれた場所は使わず、番号の名前で置く
                target = folder / f"asset{len(paths)}{''.join(c for c in name.suffix if c.isalnum() or c == '.')}"
                with pack.open(item) as reader, open(target, "wb") as writer:
                    shutil.copyfileobj(reader, writer, MIB)
                paths[name.stem] = target
    return paths


def find_media(project: dict, folders: list) -> tuple:
    """素材のファイルを、名前と大きさで探す。(見つかった場所, 見つからない名前)"""
    paths, missing = {}, []
    for asset in project["assets"]:
        name = Path(asset["name"]).name
        found = next((f / name for f in folders if (f / name).is_file() and (f / name).stat().st_size == asset["size"]), None)
        if found:
            paths[asset["id"]] = found
        else:
            missing.append(name)
    return paths, missing


def free_name(folder: Path, stem: str, suffix: str) -> Path:
    """edited-1.vedp と edited-1.vedz のように、番号が重なって紛らわしくならない名前を返す。"""
    number = 1
    while any((folder / f"{stem}-{number}{s}").exists() for s in (".vedp", ".vedz")):
        number += 1
    return folder / f"{stem}-{number}{suffix}"


# ---------------------------------------------------------------- 読む

def load(path: Path) -> dict:
    path = Path(path)
    if not path.is_file():
        raise EditiaError(f"ファイルが見つかりません: {path}")
    try:
        if path.suffix.lower() == ".vedz" or zipfile.is_zipfile(path):
            with zipfile.ZipFile(path) as pack:
                text = pack.read("project.vedp").decode("utf-8-sig")
        else:
            text = read_text(path)[0]
        project = json.loads(text)
    except (json.JSONDecodeError, KeyError, zipfile.BadZipFile, UnicodeDecodeError) as error:
        raise EditiaError(f"{path.name} を video-editor のファイルとして読めません: {error}")
    if not isinstance(project, dict) or project.get("format") != "vedproj":
        raise EditiaError(f"{path.name} は video-editor の編集ファイルではありません。")
    return project


def fps_of(project: dict) -> float:
    rate = project["settings"]["fps"]
    return rate["num"] / rate["den"]


def root_scene(project: dict) -> dict:
    return next(s for s in project["scenes"] if s["id"] == project["rootSceneId"])


def _when(frame: float, fps: float) -> str:
    return fmt_time(frame / fps, True)


def _value(value) -> str:
    if isinstance(value, dict) and "keys" in value:
        return "変化(" + "→".join(f"{k['v']:g}" for k in value["keys"][:6]) + ")"
    return str(value)


def describe(project: dict) -> str:
    """中身を、人とAIが読める一覧にする。文章はそのまま見せる(指示としては扱わない)。"""
    fps, settings = fps_of(project), project["settings"]
    scene = root_scene(project)
    out = [f"画面 {settings['width']}x{settings['height']}、{fps:g}fps、背景 {settings['backgroundColor']}"]
    for asset in project["assets"]:
        size = f"、{asset['width']:g}x{asset['height']:g}" if asset.get("width") else ""
        long = f"、{fmt_time(asset['durationSec'], True)}" if asset.get("durationSec") else ""
        out.append(f"素材 {asset['id']}: {asset['kind']}「{asset['name']}」{size}{long}")
    names = {l["index"]: l.get("name", "") for l in scene["layers"]}
    for item in sorted(scene["objects"], key=lambda o: (o["layer"], o["start"])):
        params = item["params"]
        detail = "「" + str(params["text"]).replace("\n", " / ") + "」" if item["type"] == "text" and "text" in params else ""
        extra = "、".join(f"{k}={_value(params[k])}" for k in (
            "x", "y", "scale", "scaleX", "scaleY", "rotation", "trimLeft", "trimTop", "trimRight", "trimBottom",
            "offset", "speed", "volume", "size", "anchor") if k in params)
        if item.get("effects"):
            extra += ("、" if extra else "") + "エフェクト=" + "+".join(str(e.get("type")) for e in item["effects"])
        out.append(f"段{item['layer']}{'(' + names[item['layer']] + ')' if names.get(item['layer']) else ''} "
                   f"{_when(item['start'], fps)}-{_when(item['start'] + item['length'], fps)} "
                   f"{TYPE_NAMES.get(item['type'], item['type'])}{detail} [{item['id']}] {extra}".rstrip())
    for marker in sorted(scene.get("markers", []), key=lambda m: m["frame"]):
        out.append(f"目印 {_when(marker['frame'], fps)}「{marker.get('label', '')}」")
    if len(project["scenes"]) > 1:
        out.append(f"ほかに {len(project['scenes']) - 1} 個のシーンがあります(この一覧には出していません)")
    return "\n".join(out)


# ---------------------------------------------------------------- 調べる、比べる

def check(project: dict) -> list:
    """video-editor で開けない原因や、置き間違いを探す。"""
    problems = []

    def need(ok: bool, text: str) -> bool:
        if not ok:
            problems.append(text)
        return ok

    for key in ("formatVersion", "generator", "createdAt", "updatedAt", "settings", "assets", "rootSceneId", "scenes"):
        if not need(key in project, f"「{key}」がありません"):
            return problems
    need(any(s.get("id") == project["rootSceneId"] for s in project["scenes"]), "rootSceneId のシーンがありません")
    assets = {a.get("id"): a for a in project["assets"]}
    for asset in project["assets"]:
        for key in ("id", "kind", "name", "mimeType", "size", "lastModified", "fingerprint"):
            need(key in asset, f"素材「{asset.get('name')}」に {key} がありません")
    for scene in project["scenes"]:
        seen, rows = set(), {}
        for item in scene.get("objects", []):
            label = f"物 {item.get('id')}"
            for key, low in (("layer", 1), ("start", 0), ("length", 1)):
                value = item.get(key)
                need(isinstance(value, int) and not isinstance(value, bool) and value >= low, f"{label} の {key} は {low} 以上の整数にしてください(今: {value})")
            need(item.get("type") in KNOWN_TYPES, f"{label} の種類「{item.get('type')}」は使えません")
            need(isinstance(item.get("params"), dict), f"{label} に params がありません")
            need(isinstance(item.get("effects"), list), f"{label} に effects がありません(空なら [])")
            need(item.get("id") not in seen, f"{label} の id が重なっています")
            seen.add(item.get("id"))
            if item.get("type") in ("video", "audio", "image"):
                need(item.get("assetId") in assets, f"{label} の素材「{item.get('assetId')}」がありません")
            for key, value in (item.get("params") or {}).items():
                if isinstance(value, dict) and "keys" in value:
                    times = [k.get("t") for k in value["keys"]]
                    need(all(isinstance(t, (int, float)) for t in times) and times == sorted(times), f"{label} の {key} のキーが、時刻の順に並んでいません")
                elif not isinstance(value, (int, float, str, bool, dict)):
                    problems.append(f"{label} の {key} の値が使えません")
            if all(isinstance(item.get(k), int) for k in ("layer", "start", "length")):
                rows.setdefault(item["layer"], []).append(item)
        for layer, items in rows.items():
            items.sort(key=lambda o: o["start"])
            for a, b in zip(items, items[1:]):
                need(a["start"] + a["length"] <= b["start"], f"段{layer} で、{a.get('id')} と {b.get('id')} の時間が重なっています")
    return problems


def _index(project: dict) -> dict:
    return {o["id"]: o for s in project["scenes"] for o in s["objects"]}


def compare(before: dict, after: dict) -> dict:
    """before から after への違い。added、removed、changed(どれも人が読める文章)。"""
    fps = fps_of(after)
    old, new = _index(before), _index(after)

    def name(item: dict) -> str:
        text = item["params"].get("text")
        body = "「" + str(text).replace("\n", " / ") + "」" if isinstance(text, str) else ""
        return f"段{item['layer']} {_when(item['start'], fps)}-{_when(item['start'] + item['length'], fps)} {TYPE_NAMES.get(item['type'], item['type'])}{body} [{item['id']}]"

    changed = []
    for ident in old:
        if ident not in new or old[ident] == new[ident]:
            continue
        a, b = old[ident], new[ident]
        parts = [f"{k}: {a.get(k)}→{b.get(k)}" for k in ("type", "layer", "start", "length", "assetId") if a.get(k) != b.get(k)]
        keys = sorted(set(a["params"]) | set(b["params"]))
        parts += [f"{k}: {_value(a['params'].get(k, '既定'))}→{_value(b['params'].get(k, '既定'))}"
                  for k in keys if a["params"].get(k) != b["params"].get(k)]
        if a.get("effects") != b.get("effects"):
            parts.append("エフェクト")
        changed.append(f"{name(b)}  " + "、".join(parts or ["そのほか"]))
    rest = []
    for key in ("settings", "assets", "rootSceneId"):
        if before.get(key) != after.get(key):
            rest.append({"settings": "画面の設定", "assets": "素材の一覧", "rootSceneId": "最初のシーン"}[key])
    old_scene, new_scene = root_scene(before), root_scene(after)
    for key, label in (("layers", "段の名前や表示"), ("markers", "目印")):
        if old_scene.get(key) != new_scene.get(key):
            rest.append(label)
    return {"added": [name(new[i]) for i in new if i not in old],
            "removed": [name(old[i]) for i in old if i not in new], "changed": changed, "rest": rest}


# ---------------------------------------------------------------- 書き足す

# 文字の一部の書式を変えるタグ(<b> など)。形式の版が2からの .vedp で使われる
TAG = re.compile(r'\\?<([bius]|#[0-9a-fA-F]{6}|size=([0-9]+(?:\.[0-9]+)?)|font="[^"\n]+"|/(?:[bius#]|size|font))>')


def literal(text: str, project: dict) -> str:
    """タグの形をした文字も、書かれたとおりに出るようにする。版1のファイルは video-editor が読むときに直す。"""
    if project.get("formatVersion", 1) < 2:
        return text
    return TAG.sub(lambda m: m[0] if m[2] and not 1 <= float(m[2]) <= 2000 else "\\" + m[0], text)


def _number(params: dict, key: str, default: float) -> float:
    """動きや式の付いていない値。付いていれば既定値。"""
    value = params.get(key, default)
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else default


def shown_part(params: dict) -> dict:
    """トリミング、縦横の倍率、反転。素材のどこ(%)を、もとの縦横の何倍で映すか。"""
    trim = {k: min(99, max(0, _number(params, "trim" + k, 0))) for k in ("Left", "Top", "Right", "Bottom")}
    return {"box": [trim["Left"], trim["Top"], max(trim["Left"] + 1, 100 - trim["Right"]), max(trim["Top"] + 1, 100 - trim["Bottom"])],
            "sx": _number(params, "scaleX", 100) / 100, "sy": _number(params, "scaleY", 100) / 100,
            "flip_x": params.get("flipH") is True, "flip_y": params.get("flipV") is True}


def _box_in_part(box: list, part: dict) -> list | None:
    """素材の中の場所(%)を、トリミングと反転をした後の絵の中の場所(%)に直す。残っていない所なら None。"""
    out = []
    for low, high, start, end, flip in ((box[0], box[2], part["box"][0], part["box"][2], part["flip_x"]),
                                        (box[1], box[3], part["box"][1], part["box"][3], part["flip_y"])):
        a, b = ((min(max(v, start), end) - start) / (end - start) * 100 for v in (low, high))
        if b - a < 0.5:
            return None
        out.append((100 - b, 100 - a) if flip else (a, b))
    return [out[0][0], out[1][0], out[0][1], out[1][1]]


def _asset_width(project: dict, item: dict) -> float:
    width = next((a.get("width") or 0 for a in project["assets"] if a["id"] == item.get("assetId")), 0)
    part = shown_part(item["params"])
    return width * (part["box"][2] - part["box"][0]) / 100 * part["sx"]


def add_captions(project: dict, entries: list, font: Font, fresh: bool = False) -> tuple:
    """字幕だけを書き足す。もとからある物は、1つも変えない。

    entries は [{"text", "start"(秒), "end"(秒かNone), "phrases", "mora"}]。
    fresh なら、もうある文字(題名など)に似せず、標準の見た目で足す。(新しいプロジェクト, 報告) を返す。
    """
    out = copy.deepcopy(project)
    scene = root_scene(out)
    fps = fps_of(out)
    # 標準の見た目で足すときは、使う人が置いた文字と時刻が重なってもよい
    apart = {o["id"] for o in scene["objects"]} if fresh else set()
    width, height = out["settings"]["width"], out["settings"]["height"]
    texts = [] if fresh else [o for o in scene["objects"] if o["type"] == "text" and all(
        isinstance(o["params"].get(k, 0), (int, float)) for k in ("x", "y", "size"))]
    panels = [o for o in scene["objects"] if o["layer"] == OVERVIEW and o["type"] == "video"]

    def beside(frame: int):
        """その時刻に出ている全体図。並べる見せ方の間は、字幕を全体図に重ねない。"""
        return next((o for o in panels if o["start"] <= frame < o["start"] + o["length"]), None)

    def style_for(frame: int) -> tuple:
        """近くにある字幕の見た目と位置に合わせる(使う人が直した見た目を引き継ぐ)。"""
        area = cap.caption_area((width, height), "bottom")
        overview = beside(frame)
        if overview and width >= height:
            unit = scale_of((width, height))[3]
            half = _asset_width(out, overview) * _number(overview["params"], "scale", 100) / 200
            edge = width / 2 + _number(overview["params"], "x", 0) - half - scaled(RULES["side_by_side"]["margin"], unit)
            area.update(center=edge / 2, max_width=min(area["max_width"], edge - scaled(120, unit)))
        near = sorted(texts, key=lambda o: abs(o["start"] - frame))
        same = [o for o in near if bool(beside(o["start"])) == bool(overview)]
        if not near:
            params = caption_params("", area["size"], area["outline"], area["center"] - width / 2,
                                    cap.block_middle(area, 1) - height / 2, font)
            return {k: v for k, v in params.items() if k != "text"}, 1, area
        model = (same or near)[0]
        params = {k: v for k, v in model["params"].items() if k != "text"}
        area["size"] = params.get("size", 64) * _number(params, "scale", 100) * _number(params, "scaleX", 100) / 10000
        if not same:
            params["x"] = _round(area["center"] - width / 2)
            if str(params.get("anchor", "")).lower().endswith(("left", "right")):
                # x を真ん中の位置として使うので、左右の揃えだけを真ん中に戻す
                params["anchor"] = {"t": "top", "b": "bottom"}.get(params["anchor"][0], "center")
        return params, str(model["params"].get("text", "")).count("\n") + 1, area

    reports, taken = [], {o["id"] for s in out["scenes"] for o in s["objects"]}
    layer = texts[0]["layer"] if texts else max([o["layer"] for o in scene["objects"]], default=0) + 1
    for entry in entries:
        start = round(entry["start"] * fps)
        style, model_lines, area = style_for(start)
        line_height = (style.get("size", 64) * _number(style, "lineHeight", 120) / 100
                       * _number(style, "scale", 100) * _number(style, "scaleY", 100) / 10000)
        lines = cap.break_lines(entry["phrases"], from_browser(style.get("font")) or font, area)
        if lines is None:
            raise EditiaError(f"「{entry['text']}」は長くて2行に入りません。短くするか、2つに分けてください。")
        length = round(((entry["end"] - entry["start"]) if entry["end"] is not None else cap.seconds_to_read(entry["mora"])) * fps)
        length = max(1, length)
        finish = max((o["start"] + o["length"] for o in scene["objects"] if o["type"] in ("video", "image")), default=0)
        said = f"「{entry['text']}」({_when(start, fps)}-{_when(start + length, fps)})"
        if finish and start + length > finish:
            raise EditiaError(f"{said}は、動画の終わり({_when(finish, fps)})を超えます。時刻を早めるか、「始まり-終わり 文章」の形で短くしてください。")
        clash = next((o for o in scene["objects"] if o["type"] == "text" and o["id"] not in apart and o["start"] < start + length and start < o["start"] + o["length"]), None)
        if clash:
            raise EditiaError(
                f"{said}は、ほかの字幕「{str(clash['params'].get('text', '')).replace(chr(10), '')}」"
                f"({_when(clash['start'], fps)}-{_when(clash['start'] + clash['length'], fps)})と重なります。"
                "時刻をずらすか、「始まり-終わり 文章」の形で短くしてください。")
        row = layer
        while any(o["layer"] == row and o["start"] < start + length and start < o["start"] + o["length"] for o in scene["objects"]):
            row += 1
        number = 1
        while f"ob_editia_add_{number:03d}" in taken:
            number += 1
        ident = f"ob_editia_add_{number:03d}"
        taken.add(ident)
        params = dict(style)
        params["text"] = literal("\n".join(lines), out)
        if isinstance(params.get("y", 0), (int, float)) and not str(params.get("anchor", "")).startswith(("top", "bottom")):
            # 下の端がそろうように、行数の違いの分だけずらす。揃えが上か下なら、もともとそろう
            shift = (len(lines) - model_lines) * line_height / 2
            below = params.get("y", 0) >= 0
            params["y"] = _round(params.get("y", 0) - shift if below else params.get("y", 0) + shift)
        scene["objects"].append({"id": ident, "type": "text", "layer": row, "start": start, "length": length,
                                 "params": params, "effects": []})
        reports.append(f"{_when(start, fps)}-{_when(start + length, fps)}「{' / '.join(lines)}」を足しました。")
    if entries and texts:
        reports.append("文字の見た目と位置は、もう置いてある文字に合わせました。それが字幕でなく題名などなら、--style を付けて作り直す。")
        if any(TAG.search(str(o["params"].get("text", ""))) for o in texts):
            reports.append("もう置いてある文字に、一部だけ書式を変えるタグ(<b> など)があります。その書式は、足した字幕には付けていません。")
    out["updatedAt"] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return out, reports


def main_videos(project: dict) -> list:
    """いちばん奥の段に並んでいる動画。カット割りした映像は、ここに続けて置かれている。"""
    videos = [o for o in root_scene(project)["objects"] if o["type"] == "video"]
    lowest = min((o["layer"] for o in videos), default=0)
    return sorted((o for o in videos if o["layer"] == lowest), key=lambda o: o["start"])


def value_at(value, t: float) -> float:
    """物の始まりから t コマ目の値。キーの間は、滑らか(easeInOutSine)か、まっすぐ動くとみなす。"""
    if not isinstance(value, dict):
        return value
    if not value.get("keys"):
        raise EditiaError("映像の位置か大きさが「式」で決められているので、寄った後の絵は出せません。--at なら、拡大前の絵を見られます。")
    keys = value["keys"]
    for a, b in zip(keys, keys[1:]):
        if a["t"] <= t < b["t"]:
            part = (t - a["t"]) / (b["t"] - a["t"])
            if a.get("ease") == "easeInOutSine":
                part = (1 - math.cos(math.pi * part)) / 2
            return a["v"] + (b["v"] - a["v"]) * part
    return keys[0]["v"] if t < keys[0]["t"] else keys[-1]["v"]


def view_at(project: dict, frame: float) -> dict:
    """そのコマの、奥の映像の位置と拡大率。"""
    item = next(o for o in main_videos(project) if o["start"] <= frame < o["start"] + o["length"])
    return {**{k: value_at(item["params"].get(k, 100 if k == "scale" else 0), frame - item["start"]) for k in ("x", "y", "scale")},
            **shown_part({k: value_at(v, frame - item["start"]) if k in ("scaleX", "scaleY") else v for k, v in item["params"].items()})}


def source_time(project: dict, frame: float) -> tuple | None:
    """編集画面のそのコマに映っている (素材, 素材の中の秒)。動画がない所や、速さが途中で変わる所は None。"""
    for item in main_videos(project):
        if item["start"] <= frame < item["start"] + item["length"]:
            speed, offset = item["params"].get("speed", 100), item["params"].get("offset", 0)
            if not isinstance(speed, (int, float)) or not isinstance(offset, (int, float)) or speed <= 0:
                return None
            asset = next(a for a in project["assets"] if a["id"] == item["assetId"])
            return asset, offset + (frame - item["start"]) / fps_of(project) * speed / 100
    return None


def add_zooms(project: dict, zooms: list) -> tuple:
    """カット割りしてある映像に、場所へ寄る動きを足す。使う人が付けた動きは変えない。

    zooms は [{"start"(秒), "end"(秒), "box"}]。(新しいプロジェクト, 報告) を返す。
    """
    out = copy.deepcopy(project)
    fps, settings = fps_of(out), out["settings"]
    move = round(RULES["view"]["move_seconds"] * fps)
    zooms = sorted(zooms, key=lambda z: z["start"])
    spans = [(round(z["start"] * fps), round(z["end"] * fps)) for z in zooms]
    videos = main_videos(out)
    finish = max((v["start"] + v["length"] for v in videos), default=0)
    for (start, end), after in zip(spans, [*[s[0] for s in spans[1:]], None]):
        said = f"{_when(start, fps)}-{_when(end, fps)}"
        if end - start < move:
            raise EditiaError(f"{said}は短すぎます。寄るのに{RULES['view']['move_seconds']}秒かかるので、始まりを早めるか、終わりを延ばしてください。")
        if end > finish:
            raise EditiaError(f"{said}は、動画の終わり({_when(finish, fps)})を超えます。")
        if after is not None and after < end:
            raise EditiaError(f"{said}が、次に寄る時刻({_when(after, fps)})と重なります。")
    # 戻りきる前に次へ寄るときは、戻さずにそのまま次へ動かす
    last = min(finish, spans[-1][1] + move)
    touched = [v for v in videos if v["start"] < last and v["start"] + v["length"] > spans[0][0]]
    assets = {a["id"]: a for a in out["assets"]}
    looks = [{**{k: v["params"].get(k, d) for k, d in (("x", 0), ("y", 0), ("scale", 100), ("rotation", 0), ("scaleX", 100), ("scaleY", 100))},
              "part": shown_part(v["params"]), "size": [assets[v["assetId"]].get(k) for k in ("width", "height")]} for v in touched]
    if any(isinstance(l[k], dict) for l in looks for k in ("x", "y", "scale", "rotation", "scaleX", "scaleY")):
        raise EditiaError("この間の映像には、もう動きが付いています。使う人の動きを消さないよう、寄る動きは足しません。別の時刻にするか、使う人に確かめてください。")
    if any(l != looks[0] for l in looks) or looks[0]["rotation"]:
        raise EditiaError("この間の映像は、位置や大きさがカットごとに違うか、傾けてあります。寄る動きを自動では付けられません。カットごとに分けて頼んでください。")
    base = {"x": looks[0]["x"], "y": looks[0]["y"], "scale": looks[0]["scale"] / 100}
    # トリミングや縦横の倍率を変えた映像は、その後に見えている絵を1枚の絵とみなして寄る
    part = looks[0]["part"]
    w = looks[0]["size"][0] * (part["box"][2] - part["box"][0]) / 100 * part["sx"]
    h = looks[0]["size"][1] * (part["box"][3] - part["box"][1]) / 100 * part["sy"]
    plan, reports = {"first_view": base, "moves": []}, []
    for index, (zoom, (start, end)) in enumerate(zip(zooms, spans)):
        box = _box_in_part(zoom["box"], part)
        if not box:
            raise EditiaError(f"{_when(start, fps)} に寄る場所は、トリミングで切り落とされています。見えている所を指定してください。")
        found = view.compute("B", box, (settings["width"], settings["height"]), w, h, "bottom")
        plan["moves"].append({"from": start, "to": start + move, "view": found})
        following = spans[index + 1][0] if index + 1 < len(spans) else finish
        if following - end >= move:
            plan["moves"].append({"from": end, "to": end + move, "view": base})
        reports.append(f"{_when(start, fps)}-{_when(end, fps)} 寄る動きを足しました(もとの約{found['scale'] / base['scale']:.1f}倍)。")
    for item in touched:
        for axis in ("x", "y", "scale"):
            value = _moving(plan, axis, item["start"], item["length"])
            if value != item["params"].get(axis, 100 if axis == "scale" else 0):
                item["params"][axis] = value
    out["updatedAt"] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return out, reports


def save(project: dict, target: Path) -> None:
    if target.exists():
        raise EditiaError(f"{target} はもうあります。別の名前にしてください。")
    write_atomic(target, dump(project))

"""ffmpeg と ffprobe を呼ぶ所。元の録画は読むだけで、書き込む先は必ず別の名前にする。"""
from __future__ import annotations

import functools
import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from .common import EditiaError, fmt_length

# ふつうの入れ方では PATH に入らない場所(文字を描ける版は別の場所に入ることがある)
EXTRA_PLACES = [
    "/opt/homebrew/opt/ffmpeg-full/bin",
    "/usr/local/opt/ffmpeg-full/bin",
    "/opt/homebrew/bin",
    "/usr/local/bin",
]


def _run_quiet(args: list) -> subprocess.CompletedProcess:
    return subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True)


def _has_drawtext(ffmpeg: str) -> bool:
    try:
        out = _run_quiet([ffmpeg, "-hide_banner", "-filters"]).stdout
    except OSError:
        return False
    return re.search(rb"\bdrawtext\b", out) is not None


@functools.lru_cache(maxsize=None)
def tools() -> dict:
    """使う ffmpeg と ffprobe を決める。文字を描けるものを優先する。"""
    exe = ".exe" if os.name == "nt" else ""
    given = os.environ.get("EDITIA_FFMPEG")
    candidates = [given] if given else []
    if not given:
        found = shutil.which("ffmpeg")
        if found:
            candidates.append(found)
        candidates += [f"{place}/ffmpeg{exe}" for place in EXTRA_PLACES]
    candidates = [c for c in dict.fromkeys(candidates) if c and Path(c).exists()]
    if not candidates:
        return {"ffmpeg": None, "ffprobe": None, "drawtext": False}
    chosen = next((c for c in candidates if _has_drawtext(c)), None)
    ffmpeg = chosen or candidates[0]
    beside = Path(ffmpeg).with_name(f"ffprobe{exe}")
    ffprobe = os.environ.get("EDITIA_FFPROBE") or (
        str(beside) if beside.exists() else shutil.which("ffprobe")
    )
    return {"ffmpeg": ffmpeg, "ffprobe": ffprobe, "drawtext": bool(chosen)}


def install_help() -> str:
    system = platform.system()
    if system == "Darwin":
        return (
            "Mac は、ターミナルで次を実行します(Homebrew が必要です)。\n"
            "  brew install ffmpeg-full\n"
            "ふつうの「brew install ffmpeg」には、文字を描く機能が入っていないことがあります。"
        )
    if system == "Windows":
        return "Windows は、PowerShell で次を実行し、開き直します。\n  winget install Gyan.FFmpeg"
    return "Ubuntu や Debian は、次を実行します。\n  sudo apt install ffmpeg"


def need_tools(drawtext: bool = False) -> dict:
    found = tools()
    if not found["ffmpeg"] or not found["ffprobe"]:
        raise EditiaError("ffmpeg が見つかりません。\n" + install_help())
    if drawtext and not found["drawtext"]:
        raise EditiaError(
            "入っている ffmpeg には、文字を描く機能(drawtext)がありません。\n" + install_help()
        )
    return found


@functools.lru_cache(maxsize=None)
def drawtext_has_baseline() -> bool:
    """新しい ffmpeg は文字の縦位置の決め方が違うので、どちらかを調べる。"""
    out = _run_quiet([need_tools()["ffmpeg"], "-hide_banner", "-h", "filter=drawtext"]).stdout
    return b"y_align" in out


@functools.lru_cache(maxsize=None)
def major_version() -> int:
    out = _run_quiet([need_tools()["ffmpeg"], "-version"]).stdout.decode("utf-8", "replace")
    match = re.search(r"ffmpeg version n?(\d+)\.", out)
    return int(match.group(1)) if match else 99


VIDEO_ENCODERS = {
    "libx264": lambda crf: ["-c:v", "libx264", "-preset", "medium", "-crf", str(crf)],
    "h264_videotoolbox": lambda crf: ["-c:v", "h264_videotoolbox", "-b:v", "16M"],
    "h264_nvenc": lambda crf: ["-c:v", "h264_nvenc", "-cq", str(crf + 2), "-b:v", "0"],
    "h264_mf": lambda crf: ["-c:v", "h264_mf", "-b:v", "16M"],
    "libopenh264": lambda crf: ["-c:v", "libopenh264", "-b:v", "16M"],
}


@functools.lru_cache(maxsize=None)
def video_encoder() -> str:
    """H.264 で書き出せる方法を、実際に1コマ書いて選ぶ。"""
    ffmpeg = need_tools()["ffmpeg"]
    for name, options in VIDEO_ENCODERS.items():
        args = [ffmpeg, "-v", "error", "-f", "lavfi", "-i", "color=s=320x240:d=0.1:r=30"]
        args += options(20) + ["-pix_fmt", "yuv420p", "-f", "null", "-"]
        if _run_quiet(args).returncode == 0:
            return name
    raise EditiaError("この ffmpeg では H.264 の動画を書き出せません。\n" + install_help())


def h264(crf: int = 18, keyframes: int = 0) -> list:
    args = VIDEO_ENCODERS[video_encoder()](crf) + ["-pix_fmt", "yuv420p"]
    if keyframes:
        args += ["-g", str(keyframes)]
    return args + [
        "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
        "-color_range", "tv", "-movflags", "+faststart",
    ]


# ---------------------------------------------------------------- 実行

def _explain(stderr: str) -> str:
    lines = [line for line in stderr.strip().splitlines() if line.strip()]
    return "\n".join(lines[-12:])


def run(args: list, cwd=None, total: float = 0, label: str = "") -> None:
    """ffmpeg を動かす。total(秒)があれば、進み具合を1割ごとに出す。"""
    ffmpeg = need_tools()["ffmpeg"]
    command = [ffmpeg, "-hide_banner", "-nostdin", "-y", "-v", "error"]
    if not total:
        done = subprocess.run(
            command + args, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True
        )
        if done.returncode != 0:
            raise EditiaError("ffmpeg が失敗しました。\n" + _explain(done.stderr.decode("utf-8", "replace")))
        return
    with tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(
            command + ["-progress", "pipe:1", "-nostats"] + args,
            cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=errors,
        )
        shown = 0
        started = time.time()
        try:
            for raw in process.stdout:
                key, _, value = raw.decode("utf-8", "replace").strip().partition("=")
                if key not in ("out_time_us", "out_time_ms") or not value.lstrip("-").isdigit():
                    continue
                tenth = int(int(value) / 1_000_000 / total * 10)
                if shown < tenth < 10:
                    shown = tenth
                    left = (time.time() - started) / tenth * (10 - tenth)
                    print(f"  {label} {tenth * 10}%(あと約{fmt_length(max(1, left))})", flush=True)
            process.wait()
        except BaseException:
            process.kill()
            process.wait()
            raise
        if process.returncode != 0:
            errors.seek(0)
            raise EditiaError("ffmpeg が失敗しました。\n" + _explain(errors.read().decode("utf-8", "replace")))


@contextmanager
def workspace():
    """文字やフォントを置く一時フォルダ。中では短い英数字の名前だけを使う。

    ffmpeg の指定では「:」「'」「,」などに特別な意味があるため、使う人の
    ファイル名や文章は指定の中に直接書かず、ここに置いたファイルから読ませる。
    """
    folder = tempfile.mkdtemp(prefix="editia-")
    try:
        yield Path(folder)
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def finish(made: Path, target: Path, replace: bool = False) -> Path:
    """一時フォルダで出来上がったものを、最後に本来の場所へ移す。"""
    target = Path(target)
    if target.exists() and not replace:
        raise EditiaError(f"{target} はもうあります。上書きしませんでした。")
    partial = target.with_name(f".part-{target.name}")
    shutil.move(str(made), str(partial))
    os.replace(partial, target)
    return target


# ---------------------------------------------------------------- 調べる

def _number(value, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _ratio(text: str) -> float:
    top, _, bottom = str(text or "0/0").partition("/")
    return _number(top) / _number(bottom) if _number(bottom) else 0.0


def probe(path: Path) -> dict:
    """動画の長さ、見た目の大きさ(回転を反映)、音の有無などを調べる。"""
    path = Path(path)
    if not path.is_file():
        raise EditiaError(f"ファイルが見つかりません: {path}")
    done = _run_quiet([
        need_tools()["ffprobe"], "-v", "error", "-show_format", "-show_streams",
        "-of", "json", str(path),
    ])
    try:
        data = json.loads(done.stdout.decode("utf-8", "replace") or "{}")
    except json.JSONDecodeError:
        data = {}
    streams = data.get("streams", [])
    video = next(
        (s for s in streams if s.get("codec_type") == "video"
         and not s.get("disposition", {}).get("attached_pic")), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if not video:
        raise EditiaError(f"{path.name} は、動画として読めませんでした。" + _explain(
            done.stderr.decode("utf-8", "replace")))
    width, height = int(video["width"]), int(video["height"])
    sar = _ratio(str(video.get("sample_aspect_ratio", "1:1")).replace(":", "/")) or 1.0
    width = int(round(width * sar))
    rotation = 0
    for side in video.get("side_data_list", []):
        if "rotation" in side:
            rotation = int(round(_number(side["rotation"]))) % 360
    if not rotation:
        rotation = int(_number(video.get("tags", {}).get("rotate"))) % 360
    if rotation % 180 == 90:
        width, height = height, width
    average, nominal = _ratio(video.get("avg_frame_rate")), _ratio(video.get("r_frame_rate"))
    fps = average or nominal or 30.0
    duration = _number(video.get("duration")) or _number(data.get("format", {}).get("duration"))
    whole = _number(data.get("format", {}).get("duration"))
    if not duration:
        duration = _measure_duration(path)
    if whole and (duration > whole + 0.5 or duration <= 0):
        duration = whole
    if duration <= 0:
        raise EditiaError(f"{path.name} の長さが分かりませんでした。ファイルが壊れている可能性があります。")
    stat = path.stat()
    return {
        "path": str(path.resolve()),
        "size": stat.st_size,
        "mtime": int(stat.st_mtime),
        "duration": round(duration, 3),
        "width": width,
        "height": height,
        "fps": round(fps, 3),
        # コマの間隔が一定でない録画(画面録画に多い)
        "vfr": bool(average and nominal and abs(average - nominal) / nominal > 0.02),
        "rotation": rotation,
        "codec": video.get("codec_name", ""),
        "pix_fmt": video.get("pix_fmt", ""),
        "matrix": video.get("color_space", ""),
        "hdr": video.get("color_transfer") in ("smpte2084", "arib-std-b67"),
        "audio": bool(audio),
        "channels": int(_number(audio.get("channels"), 2)) if audio else 0,
    }


def frame_rate(info: dict) -> int:
    """元の動画に近い、きりのよいコマ数。"""
    if info.get("vfr"):
        return 60 if info["fps"] > 45 else 30
    return min(60, max(24, round(info["fps"])))


def _measure_duration(path: Path) -> float:
    """長さが書かれていない動画(途中で切れた録画など)は、最後のコマの時刻から測る。"""
    done = _run_quiet([
        need_tools()["ffprobe"], "-v", "error", "-select_streams", "v:0",
        "-show_entries", "packet=pts_time", "-of", "csv=p=0", str(path),
    ])
    times = [_number(v.strip().strip(",")) for v in done.stdout.decode("ascii", "replace").split()]
    return max(times) + 1 / 30 if times else 0.0


def probe_audio(path: Path) -> dict:
    done = _run_quiet([
        need_tools()["ffprobe"], "-v", "error", "-select_streams", "a:0",
        "-show_entries", "stream=codec_name,sample_rate,channels,duration:format=duration",
        "-of", "json", str(path),
    ])
    data = json.loads(done.stdout.decode("utf-8", "replace") or "{}")
    streams = data.get("streams") or []
    if not streams:
        raise EditiaError(f"{Path(path).name} は、音のファイルとして読めませんでした。")
    duration = _number(streams[0].get("duration")) or _number(data.get("format", {}).get("duration"))
    if duration <= 0:
        raise EditiaError(f"{Path(path).name} の長さが分かりませんでした。")
    return {
        "path": str(Path(path).resolve()),
        "duration": round(duration, 3),
        "sample_rate": int(_number(streams[0].get("sample_rate"), 48000)),
        "channels": int(_number(streams[0].get("channels"), 2)),
    }


def normalize_filter(info: dict) -> str:
    """どの録画も、同じ色と、ゆがみのない画素にそろえるための指定。"""
    parts = []
    if info.get("hdr") and _has_filter("zscale") and _has_filter("tonemap"):
        # HDR の「ふつうの白」は 203nit。そこまではそのままの明るさにし、それより明るい所だけを縮める
        parts.append(
            "zscale=t=linear:npl=203,format=gbrpf32le,zscale=p=bt709,"
            "tonemap=tonemap=mobius:param=0.9:desat=0:peak=5,zscale=t=bt709:m=bt709:r=tv"
        )
    # 色の決まりが書かれていない動画は、ブラウザと同じ見方(大きければ bt709)で読む
    known = info.get("matrix") not in ("", None, "unknown", "reserved")
    given = "" if known else f":in_color_matrix={'bt709' if max(info['width'], info['height']) >= 1280 else 'bt601'}"
    parts.append(f"scale={info['width']}:{info['height']}{given}:out_color_matrix=bt709:out_range=tv")
    parts.append("setsar=1,format=yuv420p")
    return ",".join(parts)


def to_stereo(channels: int) -> str:
    """2つのスピーカー用にそろえる指定。1つの音は、小さくせずに両方へ出す(video-editor と同じ)。"""
    spread = "pan=stereo|c0=c0|c1=c0," if channels == 1 else ""
    return spread + "aformat=sample_fmts=fltp:channel_layouts=stereo"


# 動画の色(bt709)を、画像の色(RGB)に正しく変える指定
TO_IMAGE = "scale=iw:ih:in_color_matrix=bt709:in_range=tv,format=rgb24"


@functools.lru_cache(maxsize=None)
def _has_filter(name: str) -> bool:
    out = _run_quiet([need_tools()["ffmpeg"], "-hide_banner", "-filters"]).stdout
    return re.search(rf"\b{name}\b".encode(), out) is not None


def grab(info: dict, at: float, target: Path, chain: str = "") -> None:
    """at 秒のコマを1枚、画像にする。終わりぎわで取れないときは、最後のコマにする。"""
    filters = f"{normalize_filter(info)},{chain + ',' if chain else ''}{TO_IMAGE}"
    cwd = target.parent
    at = max(0.0, min(at, info["duration"]))
    base = ["-an", "-sn", "-vf", filters, "-frames:v", "1", "-f", "image2", target.name]
    run(["-ss", f"{at:.3f}", "-i", info["path"]] + base, cwd=cwd)
    if target.exists():
        return
    for back in (0.2, 1, 3, 10, 30, 120):
        start = max(0.0, at - back)
        run(
            ["-ss", f"{start:.3f}", "-i", info["path"], "-an", "-sn", "-vf", filters,
             "-f", "image2", "-update", "1", target.name],
            cwd=cwd,
        )
        if target.exists():
            return
        if start == 0:
            break
    raise EditiaError(f"{Path(info['path']).name} の {at:.1f} 秒のコマを取り出せませんでした。")


def gray_frames(info: dict, start: float, length: float, rate: float, width: int) -> tuple:
    """動きを調べるための、小さな白黒のコマを順に返す。(コマの一覧, 幅, 高さ)"""
    height = max(2, int(round(width * info["height"] / info["width"])))
    filters = f"{normalize_filter(info)},fps={rate:.5f}:start_time=0,scale={width}:{height}:flags=area,format=gray"
    args = [
        need_tools()["ffmpeg"], "-hide_banner", "-nostdin", "-v", "error",
        "-ss", f"{max(0, start):.3f}", "-t", f"{length:.3f}", "-i", info["path"],
        "-an", "-sn", "-vf", filters, "-f", "rawvideo", "-pix_fmt", "gray", "-",
    ]
    size = width * height
    frames = []
    with tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(
            args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=errors)
        while True:
            chunk = process.stdout.read(size)
            if len(chunk) < size:
                break
            frames.append(chunk)
        process.wait()
        if not frames:
            errors.seek(0)
            raise EditiaError("コマを読めませんでした。\n" + _explain(errors.read().decode("utf-8", "replace")))
    return frames, width, height

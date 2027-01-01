"""テストで共通に使う道具。標準の Python と ffmpeg だけで動く。"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SKILL = REPO / "skills" / "editia"
SCRIPT = SKILL / "scripts" / "editia.py"
sys.dont_write_bytecode = True
sys.path.insert(0, str(SKILL / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from editia_lib import captions as cap  # noqa: E402
from editia_lib import fonts, instructions, media  # noqa: E402
from editia_lib.common import fmt_time, nfkc  # noqa: E402
from editia_lib.plan import compile_plan  # noqa: E402

FFMPEG = media.need_tools()["ffmpeg"]
_FONT = None


def font():
    global _FONT
    _FONT = _FONT or fonts.find_font()
    return _FONT


# ---------------------------------------------------------------- 動画を作らない検査

def marked(text: str) -> tuple:
    """「まずは|頭から|描きます」を、文章と区切りに分ける。漢字の読みは1文字2音とみなす。"""
    plain = text.replace("|", "")
    reading = "".join("かん" if "一" <= c <= "鿿" else c for c in plain if "一" <= c <= "鿿" or cap.count_mora(c) is not None)
    return plain, {"reading": reading, "phrases": text.split("|")}


SCENES = [
    {"start": 0.0, "end": 18.0, "memo": "頭を描いている", "place": "頭", "box": [25, 8, 75, 42]},
    {"start": 18.0, "end": 36.0, "memo": "体を塗っている", "place": "体", "box": [22, 40, 78, 85]},
    {"start": 36.0, "end": 58.5, "memo": "背景を描いている", "place": None, "box": None},
]


def drafted(*views: str, **sections) -> str:
    """場面の一覧から作った、指示ファイルのひな形。"""
    memo = [instructions.write_line(s["start"], s["end"], s["memo"]) for s in SCENES]
    starts = [f"{fmt_time(s['start'], True)} " for s in SCENES]
    return instructions.template("/work/絵", {"memo": memo, "captions": starts, "font": ["ゴシック体"], "views": list(views),
                                            "cuts": [], "bgm": ["なし"], **sections})


def make_state(**changes) -> dict:
    recording = {"path": "/tmp/recording.mp4", "duration": 58.5, "width": 1080, "height": 1440, "fps": 30,
                 "audio": changes.pop("audio", False), "rotation": 0, "vfr": False, "hdr": False}
    total = changes.pop("total", 58.5)
    shape = {"orientation": changes.pop("orientation", "portrait"), "speed": 1.0, "head": 0.0, "tail": 0.0,
             "start": 0.0, "content": total, "hold": changes.pop("hold", 0.0), "ending": True, **changes.pop("shape", {})}
    shape["total"] = shape["content"] + shape["hold"]
    if changes.pop("fast", False):
        shape.update(speed=60.0, material=dict(recording, path="/tmp/fast-60x.mp4", audio=False))
    state = {"name": "テスト", "recording": recording, "shape": shape, "scenes": SCENES,
             "places": {"頭": [25, 8, 75, 42], "体": [22, 40, 78, 85]}, "caption_position": "bottom", "accepted": []}
    state.update(changes)
    return state


def compile_text(captions: str = "", views: str = "0:00 全体", cuts: str = "", sound: str = None, bgm: str = "なし",
                 folder: Path = None, extra: str = "", head: str = "", voice: str = "", **changes):
    """指示ファイルの中身を渡して、設計図と問題を受け取る。字幕の「|」は、言葉の切れ目。"""
    words, lines = {}, []
    if voice:
        extra += "\n【声の字幕】\n" + voice.replace("|", "") + "\n"
        for raw in voice.splitlines():
            if "|" in raw:
                phrases = instructions.read_line(1, raw).text.split("|")
                words["".join(phrases)] = {"phrases": phrases}
    for raw in captions.splitlines():
        lines.append(raw.replace("|", ""))
        text = instructions.read_line(1, raw).text
        if text:
            plain, entry = marked(text)
            words[plain] = entry
    text = head + "【字幕】\n" + "\n".join(lines) + "\n\n【見せ方】\n" + views + "\n\n【カット】\n" + cuts + "\n"
    if sound is not None:
        text += "\n【元の音】\n" + sound + "\n"
    text += "\n【BGM】\n" + bgm + "\n" + extra
    return compile_plan(make_state(**changes), instructions.parse(text), words, font(), folder or Path("/tmp"))


def kinds(result) -> list:
    return [i.kind for i in result.issues]


# ---------------------------------------------------------------- 動画を作る検査

class Sandbox:
    """1つのテストの間だけ使うフォルダ。"""

    def __init__(self):
        self._dir = tempfile.TemporaryDirectory(prefix="editia-test-")
        self.path = Path(self._dir.name).resolve()

    def close(self):
        self._dir.cleanup()


def run(*args, code: int = 0, cwd: Path = None, script: Path = SCRIPT, env: dict = None) -> str:
    """editia.py を、使う人と同じようにコマンドとして動かす。"""
    done = subprocess.run([sys.executable, str(script), *map(str, args)], capture_output=True, text=True,
                          encoding="utf-8", cwd=cwd, env={**os.environ, **(env or {})})
    said = done.stdout + done.stderr
    if code is not None and done.returncode != code:
        raise AssertionError(f"終了コード {done.returncode}(期待 {code}): editia.py {' '.join(map(str, args))}\n{said}")
    return said


def ffmpeg(*args) -> None:
    """テスト用の素材を作る。古い ffmpeg を試すときも、素材はふつうの ffmpeg で作る。"""
    subprocess.run([shutil.which("ffmpeg") or FFMPEG, "-v", "error", "-y", *map(str, args)], check=True)


def digest(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class Frame:
    """動画の1コマ。(x, y) の色を (r, g, b) で返す。"""

    def __init__(self, video: Path, seconds: float):
        info = media.probe(video)
        self.width, self.height = info["width"], info["height"]
        # 狙ったコマの真ん中の時刻を読む
        self.data = subprocess.run(
            [FFMPEG, "-v", "error", "-ss", f"{max(0.0, seconds):.4f}", "-i", str(video), "-frames:v", "1",
             "-vf", f"scale={self.width}:{self.height}:in_color_matrix=bt709:in_range=tv", "-pix_fmt", "rgb24", "-f", "rawvideo", "-"],
            capture_output=True, check=True).stdout
        if len(self.data) != self.width * self.height * 3:
            raise AssertionError(f"{video} の {seconds}秒のコマを読めません")

    def at(self, x: int, y: int) -> tuple:
        index = (int(y) * self.width + int(x)) * 3
        return tuple(self.data[index:index + 3])

    def rows_with_caption(self, left: int = 0, right: int = None) -> list:
        """字幕の白と黒が、近くに並んでいる行。"""
        found = []
        right = right or self.width
        for y in range(0, self.height, 2):
            row = self.data[(y * self.width + left) * 3:(y * self.width + right) * 3]
            white = black = 0
            for x in range(0, len(row), 6):
                value = row[x:x + 3]
                if min(value) > 252:
                    white += 1
                elif max(value) < 6:
                    black += 1
            if white > 6 and black > 6:
                found.append(y)
        return found


def near(color: tuple, wanted: tuple, tolerance: int = 14) -> bool:
    return all(abs(a - b) <= tolerance for a, b in zip(color, wanted))


def loudness(path: Path, start: float, length: float) -> float:
    """その区間の音の大きさ(dB)。音がなければ -91 くらいになる。"""
    said = subprocess.run([FFMPEG, "-hide_banner", "-ss", str(start), "-t", str(length), "-i", str(path), "-vn",
                           "-af", "volumedetect", "-f", "null", "-"], capture_output=True, text=True).stderr
    return float(re.search(r"mean_volume: (-?[\d.]+|-inf) dB", said).group(1))


def same_text(a: str, b: str) -> bool:
    return nfkc(a) == nfkc(b)

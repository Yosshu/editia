"""どの部品からも使う、小さな道具。"""
from __future__ import annotations

import datetime
import json
import os
import re
import shutil
import tempfile
import unicodedata
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parents[2]
RULES = json.loads((SKILL_DIR / "rules.json").read_text(encoding="utf-8"))
FPS = RULES["fps"]

STATE_FILE = "project.json"
INSTRUCTIONS_FILE = "instructions.txt"
WORDS_FILE = "captions.json"

ORIENTATION_NAME = {"portrait": "縦型", "landscape": "横型", "same": "元の形のまま"}


def canvas_of(form) -> tuple:
    """画面の大きさ。form は "portrait"(縦型)、"landscape"(横型)か、(幅, 高さ)。"""
    return tuple(RULES["canvas"][form]) if isinstance(form, str) else (int(form[0]), int(form[1]))


def form_of(shape: dict):
    """作品の画面の形。元の形のまま使う作品だけが、canvas を持っている。"""
    return shape.get("canvas") or shape["orientation"]


def ends_whole(shape: dict) -> bool:
    """最後に全体を見せて終わるか。"""
    return bool(shape["ending"])


def scale_of(form, name: str = None) -> tuple:
    """(使う決まりの名前, 横の比, 縦の比, 短い辺の比)。

    rules.json の数は、1080×1920 と 1920×1080 のときのもの。ほかの大きさでは、この比を掛ける。
    """
    width, height = canvas_of(form)
    name = name or ("portrait" if height / width >= 1.6 else "landscape")
    base_w, base_h = RULES["canvas"][name]
    return name, width / base_w, height / base_h, min(width, height) / 1080


def scaled(value: float, ratio: float) -> float:
    return value if ratio == 1 else round(value * ratio, 1)


class EditiaError(Exception):
    """使う人(とAI)に、そのまま見せてよい文章のエラー。"""


def nfkc(text: str) -> str:
    return unicodedata.normalize("NFKC", text)


# ---------------------------------------------------------------- 時刻

def fmt_time(seconds: float, tenths: bool = False) -> str:
    """12.0 → 0:12。tenths なら、端数があるときだけ 0:12.5 と書く。"""
    seconds = max(0.0, seconds)
    if tenths:
        value = round(seconds * 10)
        whole, tenth = divmod(value, 10)
    else:
        whole, tenth = int(seconds + 1e-6), 0
    h, rest = divmod(int(whole), 3600)
    m, s = divmod(rest, 60)
    text = f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"
    return f"{text}.{tenth}" if tenth else text


def fmt_length(seconds: float) -> str:
    """人に見せる長さ。例: 2時間5分、1分30秒、8.5秒"""
    if seconds < 10 and abs(seconds - round(seconds)) > 0.05:
        return f"{seconds:.1f}秒"
    total = int(round(seconds))
    h, rest = divmod(total, 3600)
    m, s = divmod(rest, 60)
    parts = []
    if h:
        parts.append(f"{h}時間")
    if m:
        parts.append(f"{m}分")
    if s and not h:
        parts.append(f"{s}秒")
    return "".join(parts) or "0秒"


def fmt_speed(speed: float) -> str:
    return f"{speed:.0f}倍" if speed >= 9.95 else f"{speed:.1f}".rstrip("0").rstrip(".") + "倍"


_TIME = re.compile(r"^(?:(\d+):)?(\d{1,3}):(\d{2})(?:\.(\d+))?$")


def parse_time(text: str) -> float:
    """コマンドの引数の時刻。0:12、1:02:03、12.5(秒)を受け取る。"""
    text = nfkc(str(text)).strip()
    match = _TIME.match(text)
    if match:
        h, m, s, frac = match.groups()
        return int(h or 0) * 3600 + int(m) * 60 + int(s) + float(f"0.{frac or 0}")
    if re.match(r"^\d+(\.\d+)?$", text):
        return float(text)
    raise EditiaError(f"時刻「{text}」を読めません。0:12 のように書いてください。")


# ---------------------------------------------------------------- ファイル

def read_text(path: Path) -> tuple:
    """メモ帳などで保存し直されたファイルも読む。(文章, 文字コード) を返す。"""
    raw = Path(path).read_bytes()
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16"), "utf-16"
    for encoding in ("utf-8-sig", "cp932"):
        try:
            return raw.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    raise EditiaError(f"{path} の文字を読めません。UTF-8 で保存し直してください。")


def write_atomic(path: Path, data: bytes) -> None:
    """書いている途中で止まっても、元のファイルが壊れないように書く。"""
    path = Path(path)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def write_json(path: Path, value) -> None:
    text = json.dumps(value, ensure_ascii=False, indent=2) + "\n"
    write_atomic(path, text.encode("utf-8"))


def read_json(path: Path, what: str = "ファイル"):
    try:
        return json.loads(read_text(path)[0])
    except FileNotFoundError:
        raise EditiaError(f"{what}({path})がありません。")
    except json.JSONDecodeError as error:
        raise EditiaError(f"{what}({path})の書き方が崩れています: {error}")


def next_free(folder: Path, stem: str, suffix: str) -> Path:
    """final-1.mp4、final-2.mp4 …と、まだない名前を返す。上書きを防ぐ。"""
    number = 1
    while (folder / f"{stem}-{number}{suffix}").exists():
        number += 1
    return folder / f"{stem}-{number}{suffix}"


def backup(path: Path) -> Path | None:
    """書き換える前のファイルを old/ に残す。"""
    path = Path(path)
    if not path.exists():
        return None
    folder = path.parent / "old"
    folder.mkdir(exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    target = folder / f"{path.stem}-{stamp}{path.suffix}"
    number = 2
    while target.exists():
        target = folder / f"{path.stem}-{stamp}-{number}{path.suffix}"
        number += 1
    shutil.copy2(path, target)
    return target


# ---------------------------------------------------------------- 作品フォルダ

class Work:
    """作品1つ分のフォルダ。録画の情報と、決めたことを project.json に持つ。"""

    def __init__(self, folder: Path, state: dict):
        self.folder = Path(folder)
        self.state = state

    @classmethod
    def open(cls, folder) -> "Work":
        folder = Path(folder).expanduser().resolve()
        if folder.is_file():
            folder = folder.parent
        path = folder / STATE_FILE
        if not path.exists():
            raise EditiaError(
                f"{folder} は editia の作品フォルダではありません({STATE_FILE} がありません)。"
            )
        return cls(folder, read_json(path, "作品の記録"))

    def save(self) -> None:
        write_json(self.folder / STATE_FILE, self.state)

    def path(self, name: str) -> Path:
        return self.folder / name

    @property
    def checks(self) -> Path:
        """AIが見るための画像を置く所。使う人に渡すファイルと混ざらないように分ける。"""
        folder = self.folder / "checks"
        folder.mkdir(exist_ok=True)
        return folder

    @property
    def instructions(self) -> Path:
        return self.folder / INSTRUCTIONS_FILE

    @property
    def words(self) -> Path:
        return self.folder / WORDS_FILE

    @property
    def recording(self) -> dict:
        return self.state["recording"]

    @property
    def shape(self) -> dict:
        shape = self.state.get("shape")
        if not shape:
            raise EditiaError("まだ長さと形が決まっていません。先に shape を動かしてください。")
        return shape

    @property
    def material(self) -> dict:
        """完成動画の材料にする動画。倍速の素材があればそれ、なければ録画そのもの。"""
        info = dict(self.shape.get("material") or self.recording)
        path = Path(info["path"])
        if not path.is_absolute():
            path = self.folder / path
        info["path"] = str(path)
        if not path.exists():
            raise EditiaError(
                f"動画が見つかりません: {path}\n"
                "移したのなら、editia.py relink で新しい場所を教えてください。"
            )
        return info

"""字幕に使う日本語のフォントを探し、文字の幅を測る。"""
from __future__ import annotations

import difflib
import functools
import os
import platform
import re
import struct
import unicodedata
from pathlib import Path

from .common import EditiaError, nfkc

# (ファイル名の始まり, 太字か)。上にあるものほど優先する
PREFERRED = [
    ("ヒラギノ角ゴシック W7", True),
    ("ヒラギノ角ゴシック W6", True),
    ("NotoSansCJK-Bold", True),
    ("NotoSansCJKjp-Bold", True),
    ("NotoSansJP-Bold", True),
    ("BIZ-UDGothicB", True),
    ("YuGothB", True),
    ("meiryob", True),
    ("NotoSansCJK-Regular", False),
    ("NotoSansCJKjp-Regular", False),
    ("ipaexg", False),
    ("ipag", False),
    ("fonts-japanese-gothic", False),
    ("TakaoGothic", False),
    ("VL-Gothic-Regular", False),
    ("msgothic", False),
]

# 使う人に選んでもらう字幕の文字。ゴシック体は、上の PREFERRED から探す
GOTHIC, MINCHO, ROUND = "ゴシック体", "明朝体", "丸ゴシック体"
STYLE_FILES = {
    MINCHO: ["ヒラギノ明朝 ProN", "NotoSerifCJK-Bold", "NotoSerifCJKjp-Bold", "NotoSerifJP-Bold", "yumindb", "BIZ-UDMincho",
             "NotoSerifCJK-Regular", "NotoSerifCJKjp-Regular", "yumin", "ipaexm", "ipam", "msmincho"],
    ROUND: ["ヒラギノ丸ゴ ProN", "MPLUSRounded1c-Bold", "ZenMaruGothic-Bold", "KosugiMaru", "HGRSMP", "MTLmr3m"],
}
_STYLE_WORDS = [
    (GOTHIC, r"(角|太い|太字の?|普通の?|ふつうの?)?(ゴシック|ごしっく|gothic)(体|たい)?|角ゴ|おまかせ|なし"),
    (MINCHO, r"(明朝|みんちょう|ミンチョウ|mincho)(体|たい)?"),
    (ROUND, r"(丸|まる)(い|っこい)?(ゴシック|ごしっく|ゴ|文字|もじ|gothic)?(体|たい)?"),
]
FONT_FILES = (".ttf", ".ttc", ".otf", ".otc")


def _font_folders() -> list:
    home = Path.home()
    system = platform.system()
    if system == "Darwin":
        return [Path("/System/Library/Fonts"), Path("/Library/Fonts"), home / "Library/Fonts"]
    if system == "Windows":
        windows = Path(os.environ.get("WINDIR", "C:/Windows"))
        local = Path(os.environ.get("LOCALAPPDATA", home / "AppData/Local"))
        return [windows / "Fonts", local / "Microsoft/Windows/Fonts"]
    return [
        Path("/usr/share/fonts"), Path("/usr/local/share/fonts"),
        home / ".local/share/fonts", home / ".fonts",
    ]


class Font:
    """TrueType / OpenType フォントから、幅と縦の位置だけを読む。"""

    def __init__(self, path: Path, bold: bool | None = True, index: int = 0):
        self.path = Path(path)
        self.index = index
        data = self.path.read_bytes()
        self._data = data
        start = 0
        if data[:4] == b"ttcf":
            start = struct.unpack(">I", data[12 + index * 4:16 + index * 4])[0]
        self._version = data[start:start + 4]
        count = struct.unpack(">H", data[start + 4:start + 6])[0]
        self._tables = {}
        for i in range(count):
            tag, _, offset, length = struct.unpack(">4sIII", data[start + 12 + i * 16:start + 28 + i * 16])
            self._tables[tag.decode("latin-1")] = (offset, length)
        # bold が None なら、フォントに書いてある太さで決める
        weight = struct.unpack(">H", data[self._tables["OS/2"][0] + 4:self._tables["OS/2"][0] + 6])[0] if "OS/2" in self._tables else 400
        self.bold = weight >= 600 if bold is None else bold
        # 太字でないとき、ふちで太らせる量。ふつうのゴシック体より線の太いものがあるので、選ばれた文字では控えめにする
        self.thicken = 1 / 60 if bold is None else 1 / 30
        head = self._tables["head"][0]
        self.units = struct.unpack(">H", data[head + 18:head + 20])[0]
        hhea = self._tables["hhea"][0]
        self._metrics = struct.unpack(">H", data[hhea + 34:hhea + 36])[0]
        self._hmtx = self._tables["hmtx"][0]
        ascent, descent = struct.unpack(">hh", data[hhea + 4:hhea + 8])
        if "OS/2" in self._tables:
            table = self._tables["OS/2"][0]
            typo = struct.unpack(">hh", data[table + 68:table + 72])
            if typo[0] > 0:
                ascent, descent = typo
        # 行の真ん中から、文字の足元(ベースライン)までの距離。文字の大きさに対する比
        self.middle_to_baseline = (ascent + descent) / 2 / max(1, ascent - descent)
        self._cmap = self._find_cmap()
        self.family = self._read_family()

    def copy_to(self, folder: Path, stem: str) -> str:
        """ffmpeg に渡す写しを作り、名前を返す。何書体か入ったファイルの2つ目以降は、その書体だけを取り出す。"""
        if self.index == 0:
            name = stem + self.path.suffix.lower()
            data = self._data
        else:
            name = stem + (".otf" if self._version == b"OTTO" else ".ttf")
            count = len(self._tables)
            power = 1 << (count.bit_length() - 1)
            head = self._version + struct.pack(">HHHH", count, power * 16, power.bit_length() - 1, (count - power) * 16)
            at, body = 12 + count * 16, b""
            for tag, (offset, length) in sorted(self._tables.items()):
                head += struct.pack(">4sIII", tag.encode("latin-1"), 0, at + len(body), length)
                body += self._data[offset:offset + length] + b"\0" * (-length % 4)
            data = head + body
        if not (folder / name).exists():
            (folder / name).write_bytes(data)
        return name

    def _find_cmap(self) -> tuple:
        data, (base, _) = self._data, self._tables["cmap"]
        best = None
        for i in range(struct.unpack(">H", data[base + 2:base + 4])[0]):
            platform_id, encoding, offset = struct.unpack(">HHI", data[base + 4 + i * 8:base + 12 + i * 8])
            kind = struct.unpack(">H", data[base + offset:base + offset + 2])[0]
            if kind in (4, 12) and (platform_id == 0 or (platform_id == 3 and encoding in (1, 10))):
                if best is None or kind > best[0]:
                    best = (kind, base + offset)
        if best is None:
            raise EditiaError(f"フォントを読めません: {self.path}")
        return best

    @functools.lru_cache(maxsize=None)
    def glyph(self, char: str) -> int:
        data, (kind, at), code = self._data, self._cmap, ord(char)
        if kind == 12:
            low, high = 0, struct.unpack(">I", data[at + 12:at + 16])[0] - 1
            while low <= high:
                middle = (low + high) // 2
                first, last, glyph = struct.unpack(">III", data[at + 16 + middle * 12:at + 28 + middle * 12])
                if code < first:
                    high = middle - 1
                elif code > last:
                    low = middle + 1
                else:
                    return glyph + code - first
            return 0
        if code > 0xFFFF:
            return 0
        doubled = struct.unpack(">H", data[at + 6:at + 8])[0]
        for i in range(0, doubled, 2):
            end = struct.unpack(">H", data[at + 14 + i:at + 16 + i])[0]
            if code > end:
                continue
            start_at = at + 16 + doubled + i
            start = struct.unpack(">H", data[start_at:start_at + 2])[0]
            if code < start:
                return 0
            delta = struct.unpack(">H", data[start_at + doubled:start_at + doubled + 2])[0]
            range_at = start_at + doubled * 2
            offset = struct.unpack(">H", data[range_at:range_at + 2])[0]
            if offset == 0:
                return (code + delta) & 0xFFFF
            spot = range_at + offset + (code - start) * 2
            glyph = struct.unpack(">H", data[spot:spot + 2])[0]
            return (glyph + delta) & 0xFFFF if glyph else 0
        return 0

    def _advance(self, char: str) -> float:
        index = min(self.glyph(char), self._metrics - 1)
        return struct.unpack(">H", self._data[self._hmtx + index * 4:self._hmtx + index * 4 + 2])[0] / self.units

    def width(self, text: str, size: float) -> float:
        """文字列の幅(px)。別のPCのフォントでもはみ出さないよう、目安の幅と比べて広いほうを採る。"""
        return max(sum(self._advance(c) for c in text), rough_width(text) * 0.95) * size

    def missing(self, text: str) -> list:
        """このフォントで描けない文字(絵文字など)。"""
        found = [c for c in text if not c.isspace() and not self.glyph(c)
                 and unicodedata.category(c) not in ("Mn", "Cf", "Cc")]
        # 絵文字の飾り(異体字セレクタなど)は、元の絵文字と一緒に消えるので数えない
        return list(dict.fromkeys(found))

    def _read_family(self) -> str:
        data, (base, _) = self._data, self._tables["name"]
        count, strings = struct.unpack(">HH", data[base + 2:base + 6])
        names = {}
        for i in range(count):
            platform_id, _, language, name_id, length, offset = struct.unpack(
                ">HHHHHH", data[base + 6 + i * 12:base + 18 + i * 12])
            if name_id not in (1, 16) or platform_id not in (0, 3):
                continue
            raw = data[base + strings + offset:base + strings + offset + length]
            names[(name_id, language)] = raw.decode("utf-16-be", "replace")
        for key in ((16, 0x409), (1, 0x409), (16, 0x411), (1, 0x411)):
            if key in names:
                return names[key]
        return next(iter(names.values()), "sans-serif")


def rough_width(text: str) -> float:
    """フォントを使わない幅の目安。全角を1、半角を0.55と数える。"""
    total = 0.0
    for char in text:
        if unicodedata.category(char) in ("Mn", "Cf"):
            continue
        total += 1.0 if unicodedata.east_asian_width(char) in ("W", "F", "A") else 0.55
    return total


@functools.lru_cache(maxsize=None)
def _font_files() -> list:
    """パソコンにあるフォントのファイル [(名前, 場所)]。"""
    files = []
    for folder in _font_folders():
        if folder.is_dir():
            for root, _, names in os.walk(folder):
                files += [(unicodedata.normalize("NFC", name), Path(root) / name)
                          for name in names if name.lower().endswith(FONT_FILES)]
    return sorted(files)


def style_of(text: str) -> str | None:
    """「明朝」「丸文字」などの言い方から、3つの書体のどれかを決める。フォントの名前なら None。"""
    plain = re.sub(r"[\s「」。]", "", nfkc(text)).lower()
    plain = re.sub(r"(にして|がいい|でいい|で|を使う)(です|ください)?$", "", plain)
    return next((style for style, words in _STYLE_WORDS if re.fullmatch(words, plain)), None)


@functools.lru_cache(maxsize=None)
def find_style(style: str) -> Font | None:
    """3つの書体のどれかを探す。このパソコンになければ None。"""
    if style == GOTHIC:
        return find_font()
    for prefix in STYLE_FILES[style]:
        for name, path in _font_files():
            if name.lower().startswith(prefix.lower()):
                # 何書体か入ったファイルでは、いちばん太いものを使う
                faces = sorted(_faces(path), key=lambda f: (-f[2], f[0]))
                font = _open(path, faces[0][0]) if faces else None
                if font:
                    return font
    return None


def available_styles() -> list:
    return [style for style in (GOTHIC, MINCHO, ROUND) if find_style(style)]


def _open(path: Path, index: int) -> Font | None:
    """日本語を描けるフォントだけを開く。"""
    try:
        font = Font(path, None, index)
    except (OSError, KeyError, IndexError, struct.error, EditiaError):
        return None
    return font if font.glyph("あ") and font.glyph("描") else None


@functools.lru_cache(maxsize=None)
def _faces(path: Path) -> list:
    """ファイルに入っている書体 [(番号, 名前の一覧, 太さ, 家族の名前の一覧)]。大きいファイルでも、要る所だけを読む。"""
    found = []
    try:
        with open(path, "rb") as file:
            def read(at: int, length: int) -> bytes:
                file.seek(at)
                return file.read(length)

            starts = [0]
            if read(0, 4) == b"ttcf":
                count = min(64, struct.unpack(">I", read(8, 4))[0])
                starts = struct.unpack(f">{count}I", read(12, count * 4))
            for index, start in enumerate(starts):
                count = struct.unpack(">H", read(start + 4, 2))[0]
                records = read(start + 12, count * 16)
                tables = {tag: (offset, length) for tag, _, offset, length in struct.iter_unpack(">4sIII", records)}
                weight = struct.unpack(">H", read(tables[b"OS/2"][0] + 4, 2))[0] if b"OS/2" in tables else 400
                data = read(*tables[b"name"])
                total, strings = struct.unpack(">HH", data[2:6])
                names, families = set(), set()
                for i in range(total):
                    platform_id, _, _, name_id, length, offset = struct.unpack(">HHHHHH", data[6 + i * 12:18 + i * 12])
                    if platform_id in (0, 3) and name_id in (1, 4, 6, 16):
                        text = data[strings + offset:strings + offset + length].decode("utf-16-be", "replace")
                        (families if name_id in (1, 16) else names).add(text)
                found.append((index, sorted(names | families), weight, sorted(families)))
    except (OSError, KeyError, struct.error):
        return []
    return found


def _plain(name: str) -> str:
    return re.sub(r"[\s_\-]", "", nfkc(name)).lower()


@functools.lru_cache(maxsize=None)
def find_named(name: str, partly: bool = True) -> Font | None:
    """名前でフォントを探す。ぴったりの名前、始まりが同じ名前の順。同じ名前なら、太いものを選ぶ。"""
    wanted = _plain(name)
    if not wanted:
        return None
    hits = []
    for file_name, path in _font_files():
        for index, names, weight, _ in _faces(path):
            plain = [_plain(n) for n in [*names, file_name, Path(file_name).stem]]
            rank = 0 if wanted in plain else 1 if partly and len(wanted) >= 2 and any(n.startswith(wanted) for n in plain) else None
            if rank is not None:
                # 太さは700に近いもの。極太は、ふちを付けると字がつぶれる
                hits.append((rank, abs(weight - 700), str(path), index))
    for _, _, path, index in sorted(hits):
        font = _open(Path(path), index)
        if font:
            return font
    return None


def find_file(name: str, folders: list) -> Path | None:
    """フォントのファイルを、書かれた場所か、folders の中から探す。"""
    given = Path(name).expanduser()
    if given.suffix.lower() not in FONT_FILES:
        return None
    return next((p for p in ([given] if given.is_absolute() else [Path(f) / name for f in folders]) if p.is_file()), None)


def choose(text: str, folders: list) -> Font | None:
    """指示ファイルの【字幕のフォント】に書かれたものを探す。なければ None。"""
    style = style_of(text)
    if style:
        return find_style(style)
    path = find_file(text, folders)
    return _open(path, 0) if path else find_named(text)


def similar(text: str) -> list:
    """書かれた名前に似た、このパソコンにある日本語フォントの名前(3つまで)。"""
    wanted, close = _plain(text), {}
    for _, path in _font_files():
        for index, _, _, families in _faces(path):
            for family in families:
                score = difflib.SequenceMatcher(None, wanted, _plain(family)).ratio()
                if score >= 0.5 and family not in close:
                    close[family] = (score, path, index)
    ranked = sorted(close, key=lambda f: -close[f][0])[:12]
    return [f for f in ranked if _open(*close[f][1:])][:3]


def from_browser(value) -> Font | None:
    """.vedp に書かれたフォントの並びから、このパソコンで最初に見つかるものを開く。"""
    for name in str(value or "").split(","):
        font = find_named(name.strip().strip("\"'"), partly=False)
        if font:
            return font
    return None


@functools.lru_cache(maxsize=None)
def find_font() -> Font:
    """ゴシック体。画面の説明にも使う。"""
    given = os.environ.get("EDITIA_FONT")
    if given:
        return Font(Path(given), bold=True if "bold" in given.lower() or "W6" in given else None)
    for prefix, bold in PREFERRED:
        for name, path in _font_files():
            if not name.lower().startswith(prefix.lower()):
                continue
            try:
                font = Font(path, bold)
            except (OSError, KeyError, struct.error, EditiaError):
                continue
            if font.glyph("あ") and font.glyph("描"):
                return font
    raise EditiaError(
        "日本語のフォントが見つかりません。\n"
        "Ubuntu や Debian は「sudo apt install fonts-noto-cjk」で入ります。\n"
        "使いたいフォントがあれば、環境変数 EDITIA_FONT にファイルの場所を書いてください。"
    )


# video-editor で開いたときに使う、フォントの名前の並び。先頭から、PCにあるものが使われる
BROWSER_FONTS = {
    GOTHIC: ["Hiragino Sans", "Noto Sans CJK JP", "Noto Sans JP", "BIZ UDGothic", "Yu Gothic", "Meiryo", "sans-serif"],
    MINCHO: ["Hiragino Mincho ProN", "Noto Serif CJK JP", "Noto Serif JP", "Yu Mincho", "BIZ UDMincho", "serif"],
    ROUND: ["Hiragino Maru Gothic ProN", "M PLUS Rounded 1c", "Zen Maru Gothic", "Kosugi Maru", "HGMaruGothicMPRO", "sans-serif"],
}


def browser_font_list(font: Font = None) -> str:
    style = next((s for s in (MINCHO, ROUND) if font and find_style(s) and find_style(s).path == font.path), GOTHIC)
    names = ([font.family.replace('"', "")] if font else []) + BROWSER_FONTS[style]
    # 数字で始まる言葉のある名前などは、引用符で囲まないと読まれない
    return ", ".join(n if re.fullmatch(r"[A-Za-z-]+( [A-Za-z-]+)*", n) else f'"{n}"' for n in dict.fromkeys(names))

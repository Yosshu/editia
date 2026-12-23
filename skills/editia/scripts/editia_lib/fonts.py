"""日本語の太字フォントを探し、文字の幅を測る。"""
from __future__ import annotations

import functools
import os
import platform
import struct
import unicodedata
from pathlib import Path

from .common import EditiaError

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

    def __init__(self, path: Path, bold: bool = True):
        self.path = Path(path)
        self.bold = bold
        data = self.path.read_bytes()
        self._data = data
        start = 0
        if data[:4] == b"ttcf":
            start = struct.unpack(">I", data[12:16])[0]
        count = struct.unpack(">H", data[start + 4:start + 6])[0]
        self._tables = {}
        for i in range(count):
            tag, _, offset, length = struct.unpack(">4sIII", data[start + 12 + i * 16:start + 28 + i * 16])
            self._tables[tag.decode("latin-1")] = (offset, length)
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
def find_font() -> Font:
    given = os.environ.get("EDITIA_FONT")
    if given:
        return Font(Path(given), bold="bold" in given.lower() or "W6" in given)
    files = []
    for folder in _font_folders():
        if folder.is_dir():
            for root, _, names in os.walk(folder):
                files += [
                    (unicodedata.normalize("NFC", name), Path(root) / name)
                    for name in names if name.lower().endswith((".ttf", ".ttc", ".otf"))
                ]
    for prefix, bold in PREFERRED:
        for name, path in sorted(files):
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
BROWSER_FONTS = ["Hiragino Sans", "Noto Sans CJK JP", "Noto Sans JP", "BIZ UDGothic", "Yu Gothic", "Meiryo"]


def browser_font_list(font: Font = None) -> str:
    names = ([font.family] if font else []) + BROWSER_FONTS
    return ", ".join(list(dict.fromkeys(names)) + ["sans-serif"])

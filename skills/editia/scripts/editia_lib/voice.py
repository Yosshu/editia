"""声から字幕を作る。声を文字にし、AIが直した文章を、声の時刻に合わせる。

声を聞き取るのは、使う人が入れた faster-whisper。このファイルの中では、通信も、部品の追加もしない。
"""
from __future__ import annotations

import bisect
import difflib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from . import captions as cap
from . import media
from .common import RULES, EditiaError, fmt_time, nfkc, read_text

RULE = RULES["voice"]
MODELS = {"large-v3-turbo": "約1.6GB", "small": "約0.5GB"}
MODEL = "large-v3-turbo"
LISTEN = Path(__file__).resolve().parent.parent / "listen.py"


# ---------------------------------------------------------------- 聞き取りソフト

def _home() -> Path:
    return Path.home() / ".editia-listen"


def _inside(folder: Path) -> Path:
    return folder / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def _ask(python: str, *args) -> int:
    try:
        return subprocess.run([python, str(LISTEN), *args], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode
    except OSError:
        return 3


def find_listener(model: str) -> tuple:
    """(使う Python, 状態)。状態は ok、no_model(データがない)、none(ソフトがない)。"""
    waiting = None
    for python in (os.environ.get("EDITIA_LISTEN_PYTHON"), str(_inside(_home())), sys.executable):
        if not python or not Path(python).exists():
            continue
        code = _ask(python, "--model", model)
        if code == 0:
            return python, "ok"
        if code == 4 and not waiting:
            waiting = python
    return (waiting, "no_model") if waiting else (None, "none")


def install_help(model: str, python: str | None) -> str:
    """足りないものの入れ方。動かすのは、使う人がよいと言ってから。"""
    out = ["声を文字にする、無料のソフト(faster-whisper)が要ります。パソコンの中だけで動き、動画や声を外へ送りません。",
           "入れてよいかを使う人に聞き、よいと言われてから、次を順に動かす。"]
    venv = _inside(_home())
    if not python:
        starter = "py" if os.name == "nt" else "python3"
        out += [f'  {starter} -m venv "{_home()}"', f'  "{venv}" -m pip install faster-whisper']
        python = str(venv)
    size = MODELS.get(model, "大きさは種類による")
    out += [f'  "{python}" -c "from faster_whisper import download_model; download_model(\'{model}\')"',
            f"最後の1行は、聞き取り用のデータ({size})を取りに行く。1回だけでよい。"]
    if model == MODEL:
        out.append(f"大きすぎるときは、--model small({MODELS['small']})もある。聞き間違いは増える。")
    out.append(f"消すときは、{_home()} と、聞き取り用のデータの置き場所(ふつうは ~/.cache/huggingface の中の whisper)を消す。")
    out.append("ほかで作った字幕のファイル(.srt、.vtt)があれば、--transcript で渡せば、このソフトは要らない。")
    return "\n".join(out)


def listen(info: dict, model: str, language: str, hint: str) -> list:
    python, state = find_listener(model)
    if state != "ok":
        raise EditiaError(install_help(model, python))
    with media.workspace() as folder:
        media.run(["-i", info["path"], "-map", "0:a:0", "-vn", "-af", "aresample=16000:async=1:first_pts=0", "-ac", "1",
                   "-c:a", "pcm_s16le", "sound.wav"], cwd=folder, total=info["duration"], label="音の取り出し")
        done = subprocess.run([python, str(LISTEN), "--model", model, "--sound", str(folder / "sound.wav"),
                               "--out", str(folder / "heard.json"), "--language", language, "--hint", hint],
                              stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                              env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        if done.returncode or not (folder / "heard.json").exists():
            raise EditiaError("声の聞き取りが、途中で止まりました。\n" + "\n".join(done.stderr.strip().splitlines()[-3:]))
        return json.loads((folder / "heard.json").read_text(encoding="utf-8"))


_STAMP = r"(?:(\d+):)?(\d{1,2}):(\d{2})[,.](\d{1,3})"


def read_subtitles(path: Path) -> list:
    """ほかで作った .srt や .vtt を、聞き取った結果と同じ形にする。"""
    def seconds(parts: tuple) -> float:
        hour, minute, second, rest = parts
        return int(hour or 0) * 3600 + int(minute) * 60 + int(second) + int(rest.ljust(3, "0")) / 1000

    out = []
    for block in re.split(r"\n\s*\n", read_text(path)[0].replace("\r\n", "\n")):
        match = re.search(rf"{_STAMP}\s*-->\s*{_STAMP}[^\n]*\n(.*)", block, re.S)
        if match:
            text = re.sub(r"<[^>\n]*>", "", " ".join(match.group(9).split()))
            if text:
                out.append({"words": [{"text": text, "start": seconds(match.groups()[:4]), "end": seconds(match.groups()[4:8]), "sure": 1.0}]})
    if not out:
        raise EditiaError(f"{Path(path).name} から、時刻の付いた字幕を読めませんでした。.srt か .vtt を渡してください。")
    return out


def heard_text(segments: list, duration: float) -> str:
    """AIが読むための一覧。自信のない言葉には印を付け、声の見つからない長い間も書く。"""
    out, last = [], 0.0

    def quiet(until: float) -> None:
        if until - last >= RULE["quiet_seconds"]:
            out.append(f"({fmt_time(last, True)}-{fmt_time(until, True)} 声が見つからない)")

    for part in segments:
        words = part["words"]
        quiet(words[0]["start"])
        text = "".join(f"[{w['text'].strip()}?]" if w["sure"] < RULE["unsure"] and _keep(w["text"]) else w["text"] for w in words)
        out.append(f"{fmt_time(words[0]['start'], True)}-{fmt_time(words[-1]['end'], True)} {text.strip()}")
        last = words[-1]["end"]
    quiet(duration)
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- 直した文章を、声の時刻に合わせる

def _keep(text: str) -> str:
    """比べるための形。記号と空白を除き、全角と半角の違いをなくす。"""
    return "".join(c for c in nfkc(text).lower() if c.isalnum() or c == "ー")


def _heard_letters(segments: list) -> tuple:
    letters, times = [], []
    for part in segments:
        for word in part["words"]:
            kept = _keep(word["text"])
            if not kept:
                continue
            start, end = word["start"], max(word["end"], word["start"] + 0.02)
            if len(part["words"]) > 1:
                # 前の無音まで含めて長くなった言葉は、声のありそうな所まで縮める
                start = max(start, end - 0.5 - 0.25 * len(kept))
            step = (end - start) / len(kept)
            for index, char in enumerate(kept):
                letters.append(char)
                times.append((start + step * index, start + step * (index + 1)))
    return letters, times


def _match(heard: list, written: list) -> list:
    """2つの文章の、同じ所と違う所。長いものは、同じ並びが1か所しかない所で区切ってから比べる。"""
    size, spots = 8, {}
    joined, other = "".join(heard), "".join(written)
    for index in range(len(joined) - size + 1):
        piece = joined[index:index + size]
        spots[piece] = None if piece in spots else index
    seen = {}
    for index in range(len(other) - size + 1):
        piece = other[index:index + size]
        seen[piece] = None if piece in seen else index
    pairs = sorted((spots[p], i) for p, i in seen.items() if i is not None and spots.get(p) is not None)
    # 順番が前後しない、いちばん長い並びだけを区切りに使う
    tails, links, order = [], [], []
    for number, (_, second) in enumerate(pairs):
        place = bisect.bisect_left(tails, second)
        links.append(order[place - 1] if place else -1)
        if place == len(tails):
            tails.append(second)
            order.append(number)
        else:
            tails[place], order[place] = second, number
    cuts, number = [], order[-1] if order else -1
    while number >= 0:
        cuts.append(pairs[number])
        number = links[number]
    out, a, b = [], 0, 0
    for next_a, next_b in [*cuts[::-1], (len(heard), len(written))]:
        if (next_a - a < 300 and next_b - b < 300 and next_a < len(heard)) or next_a < a or next_b < b:
            continue
        for tag, a1, a2, b1, b2 in difflib.SequenceMatcher(None, heard[a:next_a], written[b:next_b], autojunk=False).get_opcodes():
            out.append((tag, a + a1, a + a2, b + b1, b + b2))
        a, b = next_a, next_b
    return out


def fit(lines: list, segments: list, font, area: dict, duration: float) -> tuple:
    """AIの書いた文章(「|」が区切り)に時刻を付ける。(字幕の一覧, 違いの一覧, 声と結び付かなかった文章)"""
    heard, times = _heard_letters(segments)
    written, owners, entries = [], [], []
    for line in lines:
        phrases = [p for p in line.split("|") if p]
        if phrases:
            entries.append(phrases)
            for number, phrase in enumerate(phrases):
                for char in _keep(phrase):
                    written.append(char)
                    owners.append((len(entries) - 1, number))
    spans, differences = {}, []
    for tag, a1, a2, b1, b2 in _match(heard, written):
        if tag != "equal":
            at = times[min(a1, len(times) - 1)][0] if times else 0.0
            differences.append((at, "".join(heard[a1:a2]), "".join(written[b1:b2])))
        for index in range(b1, b2):
            if a2 == a1:
                continue
            first = times[a1 + (index - b1) * (a2 - a1) // (b2 - b1)]
            last = times[min(a2, a1 + max(1, -(-(index - b1 + 1) * (a2 - a1) // (b2 - b1)))) - 1]
            old = spans.get(owners[index])
            spans[owners[index]] = (min(old[0], first[0]), max(old[1], last[1])) if old else (first[0], last[1])
    pieces, lost = [], []
    for number, phrases in enumerate(entries):
        known = [spans.get((number, i)) for i in range(len(phrases))]
        if not any(known):
            lost.append("".join(phrases))
            continue
        # 声の間があく所で分け、それでも長ければ、2行に入る長さに分ける
        groups, last = [[]], None
        for index, span in enumerate(known):
            if last is not None and span and span[0] - last >= RULE["pause_seconds"] and groups[-1]:
                # 「えーと」などを消した跡なら、本当の間ではないので、長くあかない限り分けない
                spoken = any(last - 0.01 <= start and end <= span[0] + 0.01 for start, end in times)
                if not spoken or span[0] - last >= RULE["filler_pause_seconds"]:
                    groups.append([])
            groups[-1].append(index)
            last = span[1] if span else last
        for group in groups:
            parts = cap.split_phrases([phrases[i] for i in group], font, area)
            if parts is None:
                raise EditiaError(f"「{''.join(phrases)}」は、区切り(|)の間が長くて、1行に入りません。区切りを増やしてください。")
            for part in parts:
                here, group = group[:len(part)], group[len(part):]
                found = [known[i] for i in here if known[i]]
                if not found:
                    if pieces and pieces[-1]["entry"] == number:
                        pieces[-1]["phrases"] += part
                    else:
                        lost.append("".join(part))
                    continue
                pieces.append({"entry": number, "phrases": part, "start": found[0][0], "end": found[-1][1]})
    for index, piece in enumerate(pieces):
        piece["phrases"][0] = piece["phrases"][0].lstrip()
        piece["phrases"][-1] = piece["phrases"][-1].rstrip()
        piece["text"] = "".join(piece["phrases"])
        if index:
            piece["start"] = max(piece["start"], pieces[index - 1]["start"] + 0.1)
    for piece, following in zip(pieces, [*pieces[1:], None]):
        limit = following["start"] if following else duration
        # 声そのものが終わる時刻。字幕は、それより少し長く出す
        piece["spoken"] = piece["end"]
        end = max(piece["end"] + RULE["linger_seconds"], piece["start"] + RULE["min_seconds"])
        # 次の字幕がすぐ出るなら、ちらつかないように、つなげて出す
        piece["end"] = limit if limit - end < RULE["join_seconds"] else end
    return pieces, differences, lost

"""指示ファイルと録画の情報から、完成動画の設計図(plan)を作る。

設計図の時刻は、すべて完成動画のコマ番号。ffmpeg の書き出しと .vedp の書き出しは、
どちらも同じ設計図だけを見る。だから、2つの見た目がそろう。
途中で見つけた問題は issues に集め、最後にまとめて伝える。
"""
from __future__ import annotations

import hashlib
import math
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from . import captions as cap
from . import fonts, media, view
from .common import FPS, RULES, EditiaError, canvas_of, ends_whole, fmt_time, form_of, nfkc
from .instructions import Parsed, write_line
from .notes import keeps_sound

AUDIO_FILES = (".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".wma", ".aif", ".aiff")


@dataclass
class Option:
    text: str
    # {行番号: [新しい行]}。スクリプトが書き換えられる直し方だけにある
    edit: dict = None
    accept: bool = False


@dataclass
class Issue:
    id: str
    kind: str
    message: str
    options: list
    no: int = 0


@dataclass
class Result:
    plan: dict = None
    issues: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    # AIが captions.json に書く必要があるもの [(文章, 理由, 声の字幕か)]
    todo: list = field(default_factory=list)
    # 字幕に使うフォント
    font: object = None
    # 使う人が書いた字幕があるか
    written: bool = False
    # 確認用の動画のコマ番号を、完成動画のコマ番号にする
    to_final: object = None


def short(text: str, limit: int = 18) -> str:
    return text if len(text) <= limit else text[:limit - 1] + "…"


class Compiler:
    def __init__(self, state: dict, parsed: Parsed, words: dict, font, folder: Path):
        self.state, self.parsed, self.words, self.font = state, parsed, words, font
        self.folder = Path(folder)
        self.shape = state["shape"]
        self.form = form_of(self.shape)
        self.fps = self.shape.get("fps", FPS)
        self.move = self.frames(RULES["view"]["move_seconds"])
        self.ending = self.frames(RULES["view"]["ending_seconds"])
        self.fade = self.frames(RULES["side_by_side"]["fade_seconds"])
        self.max_delay = self.frames(cap.CAP["max_delay_seconds"])
        # このくらいの不足は、見ても分からない
        self.slack = self.frames(0.1)
        self.position = state.get("caption_position", "bottom")
        self.material = self.shape.get("material") or state["recording"]
        self.size = (self.material["width"], self.material["height"])
        self.content = self.frames(self.shape["content"])
        self.total = self.content + self.frames(self.shape["hold"])
        self.accepted = set(state.get("accepted", []))
        self.result = Result()
        self.side = cap.side_layout(self.form, *self.size)

    def frames(self, seconds: float) -> int:
        return int(round(seconds * self.fps))

    def ceil_tenth(self, frame: int) -> float:
        return math.ceil(frame / self.fps * 10 - 1e-6) / 10

    def seconds_text(self, frame_count: float) -> str:
        return f"{round(frame_count / self.fps, 1):g}秒"

    # ------------------------------------------------------------ 問題を集める

    def _id(self, kind: str, key: str) -> str:
        return f"{kind}-{hashlib.sha1(f'{kind}|{key}'.encode('utf-8')).hexdigest()[:4]}"

    def issue(self, kind: str, key: str, message: str, options: list, no: int = 0) -> bool:
        """問題を記録する。使う人が「このまま」と答えた問題なら記録せず、False を返す。"""
        ident = self._id(kind, key)
        if ident in self.accepted:
            return False
        if not any(i.id == ident for i in self.result.issues):
            self.result.issues.append(Issue(ident, kind, message, options, no))
        return True

    def note(self, text: str) -> None:
        self.result.notes.append(text)

    # ------------------------------------------------------------ 全体の流れ

    def run(self) -> Result:
        self.items = [c for c in self.parsed.captions if c.text]
        self.spoken = [c for c in self.parsed.voice if c.text]
        self.result.written = bool(self.items)
        self._check_words()
        if self.result.todo:
            return self.result
        self._read_font()
        self._read_cuts()
        self._read_strays()
        self._read_memo()
        shots = self._read_views()
        plan = {
            "fps": self.fps,
            "canvas": list(canvas_of(self.form)),
            "background": RULES["background"],
            "total": self.length,
            "source": dict(self.material),
            "segments": self._segments(),
        }
        self._camera(plan, shots)
        plan["captions"] = sorted(self._captions(plan) + self._voice(plan), key=lambda c: c["from"])
        if self.result.todo:
            return self.result
        plan["sound"] = self._sound()
        self.result.issues.sort(key=lambda i: i.no)
        self.result.plan, self.result.to_final = plan, self.to_final
        return self.result

    def _read_font(self) -> None:
        """【字幕のフォント】を読む。書かれていなければ、渡されたもの(ゴシック体)のまま。"""
        self.result.font = self.font
        lines = [l for l in self.parsed.font if l.text]
        if not lines:
            return
        line = lines[-1]
        name = line.text.strip("\"'「」 ")
        style = fonts.style_of(name)
        if style == fonts.GOTHIC:
            return
        found = fonts.choose(name, [self.folder, Path(self.state["recording"]["path"]).parent])
        if found:
            self.font = self.result.font = found
            if not style:
                self.note(f"字幕のフォントは「{found.family}」を使います。")
            return
        options = [Option(f"{s}にする{'(おすすめ)' if s == fonts.GOTHIC else ''}", edit={line.no: [s]})
                   for s in fonts.available_styles()]
        if style:
            message = f"【字幕のフォント】の「{name}」に使えるフォントが、このパソコンにありません。"
        else:
            message = f"【字幕のフォント】の「{name}」が見つからないか、日本語を描けないフォントです。"
            options += [Option(f"「{near}」を使う", edit={line.no: [near]}) for near in fonts.similar(name)]
        options.append(Option("使いたいフォントを、使う人に入れてもらう(フォントのファイルを、録画と同じ場所に置いてもらうのでもよい)"))
        self.issue("font", line.raw, message, options, line.no)

    def _check_words(self) -> None:
        for item in self.items:
            word = cap.words_for(item.text, self.words)
            if word["problem"] and not any(t[0] == item.text for t in self.result.todo):
                self.result.todo.append((item.text, word["problem"], False))

    # ------------------------------------------------------------ 途中のカット

    def _read_cuts(self) -> None:
        cuts = []
        for line in self.parsed.cuts:
            if nfkc(line.text).strip(" ()（）。") in ("なし", "無し", "ない") and line.start is None:
                continue
            if line.start is None:
                self.issue("cut", line.raw, f"【カット】の「{line.raw.strip()}」は、どこからどこまでカットするのか分かりません。",
                           [Option("「0:25-0:30」のように、始まりと終わりを決める"),
                            Option("ここはカットしない", edit={line.no: []})], line.no)
                continue
            if line.end is None:
                self.issue("cut", line.raw, f"【カット】の「{line.raw.strip()}」には、終わりの時刻がありません。",
                           [Option(f"「{fmt_time(line.start, True)}-{fmt_time(line.start + 5, True)}」のように、終わりを決める"),
                            Option("ここはカットしない", edit={line.no: []})], line.no)
                continue
            if line.status == "loose":
                self._confirm_reading(line, "カット")
            start, end = self.frames(line.start), self.frames(line.end)
            if end <= start:
                fixed = write_line(line.end, line.start, line.text)
                self.issue("cut", line.raw, f"【カット】の「{line.raw.strip()}」は、終わりが始まりより前です。",
                           [Option(f"「{fixed}」の書き間違いとして直す(おすすめ)", edit={line.no: [fixed]}),
                            Option("ここはカットしない", edit={line.no: []})], line.no)
                continue
            if start >= self.total or end > self.total + self.slack:
                last = fmt_time(self.total / self.fps, True)
                options = [Option("ここはカットしない", edit={line.no: []})]
                if start < self.total:
                    fixed = write_line(line.start, self.total / self.fps, line.text)
                    options.insert(0, Option(f"終わりを動画の最後({last})にする(おすすめ)", edit={line.no: [fixed]}))
                self.issue("cut", line.raw, f"【カット】の「{line.raw.strip()}」は、動画の長さ({last})を超えています。", options, line.no)
                if start >= self.total:
                    continue
            cuts.append((start, min(end, self.total)))
        self.cuts = []
        for start, end in sorted(cuts):
            if self.cuts and start <= self.cuts[-1][1]:
                self.cuts[-1] = (self.cuts[-1][0], max(end, self.cuts[-1][1]))
            else:
                self.cuts.append((start, end))
        self.length = self.total - sum(end - start for start, end in self.cuts)
        if self.length < self.fps:
            raise EditiaError("【カット】で、動画のほとんどがなくなってしまいます。カットする所を見直してください。")

    def to_final(self, frame: int) -> int:
        """確認用の動画のコマ番号を、カットした後のコマ番号にする。"""
        return frame - sum(min(frame, end) - start for start, end in self.cuts if start < frame)

    def to_preview(self, frame: int) -> int:
        for start, end in self.cuts:
            if frame >= start:
                frame += end - start
        return frame

    def cut_at(self, frame: int) -> tuple | None:
        return next(((s, e) for s, e in self.cuts if s <= frame < e), None)

    def _segments(self) -> list:
        """素材のどこを、何コマ使うか。hold は、最後のコマを止めて見せるコマ数。"""
        edges, at = [], 0
        for start, end in self.cuts + [(self.total, self.total)]:
            if start > at:
                edges.append((at, start))
            at = end
        out, where = [], 0
        for start, end in edges:
            moving = max(0, min(end, self.content) - start)
            first = start
            if moving == 0:
                first, moving = self.content - 1, 1
            out.append({"at": where, "src": round(self.shape["start"] + first / self.fps, 4),
                        "frames": moving, "hold": end - start - moving})
            where += end - start
        return out

    # ------------------------------------------------------------ 迷子の行

    def _confirm_reading(self, line, section: str) -> None:
        self.issue("read", f"{line.no}|{line.raw}",
                   f"【{section}】の「{line.raw.strip()}」は、書き方が少し違います。"
                   f"「{line.reading}」と読みましたが、合っていますか?",
                   [Option(f"合っている。「{line.reading}」に書き直す(おすすめ)", edit={line.no: [line.reading]}),
                    Option("違う(正しい時刻と文章を教えてもらう)")], line.no)

    def _read_strays(self) -> None:
        for line, why in self.parsed.strays:
            fixed = line.reading or write_line(line.start, line.end, line.text) if line.start is not None else line.raw.strip()
            self.issue("stray", line.raw, f"「{line.raw.strip()}」は、{why}にあるので、動画に入りません。",
                       [Option(f"字幕なら、【{'声の字幕' if self.spoken and not self.items else '字幕'}】の中に「{fixed}」と移す(おすすめ)"),
                        Option("動画には使わない", accept=True)], line.no)

    def _read_memo(self) -> None:
        known = {nfkc(s["memo"]).strip() for s in self.state.get("scenes", [])}
        for line in self.parsed.memo:
            if line.text and nfkc(line.text).strip() not in known:
                fixed = line.reading or (write_line(line.start, line.end, line.text) if line.start is not None else line.text)
                self.issue("memo", line.raw,
                           f"【場面メモ】の「{line.raw.strip()}」が書き変わっています。場面メモは動画に出ません。",
                           [Option(f"字幕のつもりなら、【字幕】の中に「{fixed}」と移す"),
                            Option("メモのままでよい", accept=True)], line.no)

    # ------------------------------------------------------------ 見せ方

    def _scene_at(self, seconds: float) -> dict | None:
        found = None
        for scene in self.state.get("scenes", []):
            if scene["start"] <= seconds + 0.05:
                found = scene
        return found

    def _read_views(self) -> list:
        places = self.state.get("places", {})
        shots, before = [], None
        for line in self.parsed.views:
            if line.start is None:
                self.issue("view", f"{line.no}|{line.raw}", f"【見せ方】の「{line.raw.strip()}」に、時刻がありません。",
                           [Option("いつからかを確かめて、「0:18 全体」のように時刻を書く")], line.no)
                continue
            if not line.text:
                continue
            if line.status == "loose":
                self._confirm_reading(line, "見せ方")
            if line.start * self.fps >= self.total:
                self.issue("view", f"{line.no}|{line.raw}",
                           f"【見せ方】の「{line.raw.strip()}」は、動画の長さ({fmt_time(self.total / self.fps, True)})を超えています。",
                           [Option("正しい時刻に直す"), Option("この行を消す", edit={line.no: []})], line.no)
                continue
            if before is not None and line.start < before:
                self.issue("view", f"{line.no}|{line.raw}",
                           f"【見せ方】の「{line.raw.strip()}」は、前の行より早い時刻です。",
                           [Option("書いた時刻のまま使う(並びは自動でそろえる。おすすめ)", accept=True),
                            Option("正しい時刻に直す")], line.no)
            before = line.start
            read = view.read(line.text, places)
            scene = self._scene_at(line.start)
            if read["mode"] is None:
                self.issue("view", f"{line.no}|{line.raw}",
                           f"【見せ方】の「{line.raw.strip()}」が、どの見せ方か分かりません。",
                           [Option("「全体」「(場所)に寄る」「(場所)と全体を並べる」のどれかに直す")], line.no)
                continue
            box = view.union([places[p] for p in read["places"]]) if read["places"] else None
            if read["mode"] != "A" and not box:
                if read["unknown"]:
                    self.issue("place", read["unknown"],
                               f"【見せ方】の「{line.raw.strip()}」の「{read['unknown']}」が、絵のどこか分かりません。",
                               [Option(f"AIがその時刻のコマを見て、place コマンドで「{read['unknown']}」の場所を決める(使う人に聞く前に、まず見る)")],
                               line.no)
                elif scene and scene.get("box"):
                    box = scene["box"]
            shots.append({"frame": self.to_final(self.frames(line.start)), "mode": read["mode"], "box": box, "text": line.text})
            if line.end is not None:
                shots.append({"frame": self.to_final(min(self.total, self.frames(line.end))), "mode": "A", "box": None,
                              "text": "全体", "filler": True})
        shots.sort(key=lambda s: (s["frame"], not s.get("filler", False)))
        kept = []
        for shot in shots:
            if kept and shot["frame"] == kept[-1]["frame"]:
                kept.pop()
            if shot["frame"] < self.length:
                kept.append(shot)
        if not kept or kept[0]["frame"] > 0:
            kept.insert(0, {"frame": 0, "mode": "A", "box": None, "text": "全体"})
        return self._add_ending(kept)

    def _add_ending(self, shots: list) -> list:
        """最後は、全体を見せて終わる。終わり方を変えない動画では、何もしない。"""
        if not ends_whole(self.shape):
            return shots
        if shots[-1]["mode"] == "A" and self.length - shots[-1]["frame"] >= self.ending + self.move:
            return shots
        begin = max(1, self.length - self.ending - self.move, round(self.length * 0.3) if self.length < 6 * self.fps else 0)
        kept = [s for s in shots if s["frame"] < begin]
        for shot in shots:
            if shot not in kept and shot["mode"] != "A":
                self.note(f"「{shot['text']}」は、最後に全体を見せる時間と重なるので、入れませんでした。")
        if not kept:
            kept = [{"frame": 0, "mode": "A", "box": None, "text": "全体"}]
        if kept[-1]["mode"] != "A":
            kept.append({"frame": begin, "mode": "A", "box": None, "text": "全体(最後)"})
        return kept

    def _camera(self, plan: dict, shots: list) -> None:
        for shot in shots:
            shot["view"] = view.compute(shot["mode"], shot["box"], self.form, *self.size, self.position)
        fit = view.fit_scale(self.form, *self.size)
        for shot in shots:
            if shot["mode"] == "B" and shot["box"] and shot["view"]["scale"] / fit < 1.12:
                self.note(f"「{shot['text']}」は、ぼやけない範囲では、ほとんど大きくできません(場所が広いか、録画が小さいため)。")
        moves = []
        for index in range(1, len(shots)):
            shot, last = shots[index], shots[index - 1]
            until = shots[index + 1]["frame"] if index + 1 < len(shots) else self.length
            if shot["view"] != last["view"]:
                moves.append({"from": shot["frame"],
                              "to": shot["frame"] + max(1, min(self.move, int((until - shot["frame"]) * 0.4))),
                              "view": shot["view"]})
        panels = []
        for index, shot in enumerate(shots):
            if shot["mode"] != "C":
                continue
            until = shots[index + 1]["frame"] if index + 1 < len(shots) else self.length
            if panels and panels[-1]["to"] == shot["frame"]:
                panels[-1]["to"] = until
            else:
                panels.append({"from": shot["frame"], "to": until})
        for panel in panels:
            panel["fade_in"] = self.fade if panel["from"] > 0 else 0
            # 見せ方が変わる時刻までに消し終える。同時に出る字幕を、真ん中に置けるようにするため
            panel["fade_out"] = min(self.fade, (panel["to"] - panel["from"]) // 3) if panel["to"] < self.length else 0
        plan["first_view"] = shots[0]["view"]
        plan["moves"] = moves
        plan["panels"] = panels
        plan["side"] = self.side
        plan["shots"] = [{k: s[k] for k in ("frame", "mode", "text", "view")} for s in shots]

    # ------------------------------------------------------------ 字幕

    def _captions(self, plan: dict) -> list:
        ready = []
        for item in self.items:
            if item.status == "untimed":
                self._untimed(item)
                continue
            if item.status == "loose":
                self._confirm_reading(item, "字幕")
            entry = {"item": item, "word": cap.words_for(item.text, self.words)}
            entry["need"] = math.ceil(cap.seconds_to_read(entry["word"]["mora"]) * self.fps)
            if self._check_clock(entry, ready):
                ready.append(entry)
        ready.sort(key=lambda e: e["start"])
        ready = [e for e in ready if self._check_cut(e)]
        ready.sort(key=lambda e: e["at"])
        for number, entry in enumerate(ready, 1):
            entry["number"], entry["label"] = number, f"{number}つ目の字幕"
        self._schedule(ready)
        position = self.position
        if self.spoken:
            # 声の字幕と同じ場所に出すと重なるので、反対側に出す
            position = "top" if position == "bottom" else "bottom"
            if ready:
                self.note(f"声の字幕と重ならないように、書いた字幕は{'上' if position == 'top' else '下'}に出します。")
        return [placed for entry in ready for placed in [self._layout(entry, plan, position)] if placed]

    def _untimed(self, item) -> None:
        """時刻のない字幕。場面メモから、置く場所の案を出す。"""
        listed = self.parsed.captions
        index = listed.index(item)
        before = next((c for c in reversed(listed[:index]) if c.start is not None and c.text), None)
        after = next((c for c in listed[index + 1:] if c.start is not None and c.text), None)
        low = before.start if before else -1
        high = after.start if after else self.total / self.fps
        used = {c.start for c in listed if c.start is not None and c.text}
        scene = next((s for s in self.state.get("scenes", [])
                      if low < s["start"] < high and s["start"] not in used), None)
        if scene:
            when, reason = scene["start"], f"「{scene['memo']}」が始まる時刻"
        else:
            need = cap.words_for(before.text, self.words)["mora"] if before else 0
            when = min(low + cap.seconds_to_read(need or 0), max(low, high - 1)) if before else 0.0
            when, reason = math.ceil(when * 10) / 10, "前の字幕のすぐ後" if before else "動画の始まり"
        fixed = write_line(when, None, item.text)
        options = [Option(f"{fmt_time(when, True)}({reason})に出す", edit={item.no: [fixed]})]
        previous = listed[index - 1] if index else None
        if previous is not None and previous.text and previous.start is not None and previous.no == item.no - 1:
            joined = write_line(previous.start, previous.end, previous.text + item.text)
            follow = Option("前の行の文章の続きとして、1つの字幕にする", edit={previous.no: [joined], item.no: []})
            unfinished = previous.text.rstrip().endswith(("、", ","))
            options.insert(0 if unfinished else 1, follow)
        options[0].text += "(おすすめ)"
        self.issue("untimed", f"{item.no}|{item.raw}",
                   f"【字幕】の「{short(item.text, 30)}」に、時刻がありません。", options, item.no)

    def _likely_time(self, seconds: float, low: float, high: float) -> float | None:
        """数字を1つ打ち間違えたと考えて、low と high の間に入る時刻を探す。"""
        text = fmt_time(seconds)
        digits = [i for i, c in enumerate(text) if c.isdigit()]
        found = []
        for index in digits:
            for digit in "0123456789":
                changed = text[:index] + digit + text[index + 1:]
                minute, second = changed.split(":")[-2:]
                value = int(minute) * 60 + int(second)
                if int(second) < 60 and low < value < high and changed != text:
                    found.append((index, abs(value - seconds), value))
        return float(min(found)[2]) if found else None

    def _check_clock(self, entry: dict, ready: list) -> bool:
        """時刻そのものの間違い(長さを超える、順番が逆)を調べる。"""
        item = entry["item"]
        start = self.frames(item.start)
        end = self.frames(item.end) if item.end is not None else None
        last = fmt_time(self.total / self.fps, True)
        key = f"{item.raw.strip()}"
        listed = [c for c in self.parsed.captions if c.start is not None and c.text]
        position = listed.index(item)
        before = max([e["item"].start for e in ready], default=-1)
        after = next((c.start for c in listed[position + 1:] if c.start > before), self.total / self.fps)
        after = min(after, self.total / self.fps)
        if end is not None and end <= start:
            fixed = write_line(item.end, item.start, item.text)
            self.issue("clock", key, f"【字幕】の「{short(item.raw.strip(), 30)}」は、終わりの時刻が始まりより前です。",
                       [Option(f"始まりと終わりを入れ替えて「{fmt_time(item.end, True)}-{fmt_time(item.start, True)}」にする(おすすめ)", edit={item.no: [fixed]}),
                        Option(f"始まりだけにして「{fmt_time(item.start, True)}」にする", edit={item.no: [write_line(item.start, None, item.text)]})], item.no)
            return False
        if start >= self.total or (end is not None and end > self.total + self.slack):
            options = []
            if start < self.total:
                options.append(Option(f"終わりを動画の最後({last})にする(おすすめ)",
                                      edit={item.no: [write_line(item.start, self.total / self.fps, item.text)]}))
            else:
                likely = self._likely_time(item.start, before, after)
                if likely is None:
                    likely = max(0.0, math.floor((self.total - entry["need"]) / self.fps))
                options.append(Option(f"{fmt_time(likely, True)} の書き間違いとして直す(おすすめ)",
                                      edit={item.no: [write_line(likely, None, item.text)]}))
            options.append(Option("正しい時刻を教えてもらう"))
            self.issue("clock", key, f"【字幕】の「{short(item.raw.strip(), 30)}」は、動画の長さ({last})を超えています。", options, item.no)
            return False
        entry["start"], entry["end"] = start, end
        if start < self.frames(max(0, before)) and before >= 0:
            near = [e for e in ready if e["start"] - entry["need"] < start < e["start"] + e["need"]]
            likely = self._likely_time(item.start, before, after)
            keep = Option(f"書いた時刻のまま、{fmt_time(item.start, True)} に出す(並びは自動でそろえる)", accept=True)
            options = [keep]
            if likely is not None:
                fix = Option(f"{fmt_time(likely, True)} の書き間違いとして直す", edit={item.no: [write_line(likely, None, item.text)]})
                options = [fix, keep] if near else [keep, fix]
            options[0].text += "(おすすめ)"
            self.issue("order", key, f"【字幕】の「{short(item.raw.strip(), 30)}」は、前の行の字幕より早い時刻です。", options, item.no)
        return True

    def _check_cut(self, entry: dict) -> bool:
        item, start, end = entry["item"], entry["start"], entry["end"]
        hit = self.cut_at(start)
        if not hit and end is not None:
            hit = next(((s, e) for s, e in self.cuts if s < end and e > start), None)
        entry["at"] = self.to_final(start)
        entry["until"] = self.to_final(end) if end is not None else None
        if not hit:
            return True
        cut_text = f"{fmt_time(hit[0] / self.fps, True)}-{fmt_time(hit[1] / self.fps, True)}"
        length = (end - start) if end is not None else entry["need"]
        options = []
        if hit[1] + length <= self.total:
            later = write_line(self.ceil_tenth(hit[1]), self.ceil_tenth(hit[1] + length) if end is not None else None, item.text)
            options.append(Option(f"字幕を、カットの後({fmt_time(self.ceil_tenth(hit[1]), True)})にずらす(おすすめ)", edit={item.no: [later]}))
        elif hit[0] - length >= 0:
            sooner = math.floor((hit[0] - length) / self.fps * 10) / 10
            options.append(Option(f"字幕を、カットの前({fmt_time(sooner, True)})にずらす(おすすめ)", edit={
                item.no: [write_line(sooner, sooner + length / self.fps if end is not None else None, item.text)]}))
        options.append(Option("カットの場所を変える"))
        options.append(Option("このまま(カットのつなぎ目から出す)", accept=True))
        self.issue("cutcap", f"{item.raw.strip()}|{cut_text}",
                   f"【字幕】の「{short(item.text, 30)}」が、カットする場所({cut_text})に重なっています。", options, item.no)
        if entry["until"] is not None and entry["until"] - entry["at"] < self.slack:
            entry["until"] = None
        return True

    def _schedule(self, ready: list) -> None:
        """読む時間が足りるかを、順に調べる。開始だけの字幕は、1秒以内なら遅らせる。"""
        busy = 0
        self._all = ready
        for index, entry in enumerate(ready):
            item = entry["item"]
            following = ready[index + 1] if index + 1 < len(ready) else None
            begin = entry["at"]
            if busy > begin:
                late = busy - begin
                if entry["until"] is None and late <= self.max_delay:
                    begin = busy
                    self.note(f"{entry['number']}つ目の字幕「{short(item.text)}」を、前の字幕と重ならないように{self.seconds_text(late)}遅らせました"
                              f"({fmt_time(self.to_preview(begin) / self.fps, True)}から)。")
                else:
                    # 足りないことは、前の字幕の問題としてもう伝えてある
                    ready[index - 1]["until_final"] = max(ready[index - 1]["from"] + 1, begin)
                    if begin <= ready[index - 1]["from"]:
                        begin = busy
            entry["from"] = begin
            fixed = entry["until"] is not None
            finish = max(begin + 1, entry["until"]) if fixed else begin + entry["need"]
            entry["until_final"] = finish
            busy = finish
            if fixed and finish - begin < entry["need"] - self.slack:
                self._range_short(entry, following)
            if following and finish > following["at"]:
                over = finish - following["at"]
                movable = following["until"] is None and over <= self.max_delay
                if not movable and over > self.slack:
                    self._collision(entry, following, over)
                elif not movable:
                    entry["until_final"] = busy = max(begin + 1, following["at"])
            if finish > self.length:
                if not fixed and finish - self.length > self.slack:
                    self._end_short(entry, ready[index - 1] if index else None)
                entry["until_final"] = busy = self.length

    def _shorter(self, available: int) -> Option:
        mora = max(0, int((available / self.fps - cap.CAP["extra_seconds"]) * cap.CAP["mora_per_second"]))
        if mora < 5:
            return Option("文をごく短くするか、この字幕をなくす")
        return Option(f"文を短くする(かなで約{mora}文字まで)")

    def _recommend(self, first: Option, *others) -> list:
        first.text += "(おすすめ)"
        return [first, *others]

    def _range_short(self, entry: dict, following: dict | None) -> None:
        item, have = entry["item"], entry["until"] - entry["from"]
        limit = min(following["at"] if following else self.length, self.length)
        wanted = entry["from"] + entry["need"]
        shorter, keep = self._shorter(have), Option("このまま", accept=True)
        if wanted <= limit + self.slack:
            until = min(self.ceil_tenth(self.to_preview(wanted)), self.to_preview(limit) / self.fps)
            longer = Option(f"終わりを{self.seconds_text(wanted - entry['until'])}延ばして {fmt_time(until, True)} にする",
                            edit={item.no: [write_line(item.start, until, item.text)]})
            options = self._recommend(longer, shorter, keep)
        else:
            options = self._recommend(shorter, keep)
        self.issue("range", item.raw.strip(),
                   f"{entry['number']}つ目の字幕「{short(item.text)}」は読むのに約{self.seconds_text(entry['need'])}かかりますが、"
                   f"範囲は{self.seconds_text(have)}しかありません。", options, item.no)

    def _collision(self, entry: dict, following: dict, over: int) -> None:
        item, after = entry["item"], following["item"]
        have = following["at"] - entry["from"]
        shorter, keep = self._shorter(have), Option("このまま(次の字幕が出たら消える)", accept=True)
        options = []
        moved = self.ceil_tenth(self.to_preview(entry["until_final"]))
        shifted = write_line(moved, after.end + (moved - after.start) if after.end is not None else None, after.text)
        later = Option(f"次の字幕を{self.seconds_text(over)}遅らせて {fmt_time(moved, True)} からにする", edit={after.no: [shifted]})
        third = min([e["at"] for e in self._all if e["at"] > following["at"]], default=self.length)
        length = following["until"] - following["at"] if following["until"] is not None else following["need"]
        room = following["at"] + over + length <= third + self.max_delay and over <= 4 * self.fps
        if have <= 0:
            keep = None
        if room and following["until"] is None:
            options = self._recommend(later, shorter)
        else:
            options = self._recommend(shorter, later) if have > 0 else self._recommend(later, shorter)
        if keep:
            options.append(keep)
        if entry["until"] is not None:
            message = (f"{entry['number']}つ目の字幕「{short(item.text)}」は {fmt_time(self.to_preview(entry['until']) / self.fps, True)} まで出ますが、"
                       f"次の字幕「{short(after.text)}」がその前に始まります。")
        elif have <= 0:
            message = f"{entry['number']}つ目の字幕「{short(item.text)}」と、次の字幕「{short(after.text)}」が、同じ時刻に始まります。"
        else:
            message = (f"{entry['number']}つ目の字幕「{short(item.text)}」は読むのに約{self.seconds_text(entry['need'])}かかりますが、"
                       f"次の字幕まで{self.seconds_text(have)}しかありません。")
        self.issue("crowded", f"{item.raw.strip()}|{after.raw.strip()}", message, options, item.no)

    def _end_short(self, entry: dict, previous: dict | None) -> None:
        item = entry["item"]
        have = self.length - entry["from"]
        begin = self.length - entry["need"]
        shorter, keep = self._shorter(have), Option("このまま(動画が先に終わる)", accept=True)
        free = previous["until_final"] if previous else 0
        if begin >= free:
            when = math.floor(self.to_preview(begin) / self.fps * 10) / 10
            sooner = Option(f"始まりを {fmt_time(when, True)} に早める", edit={item.no: [write_line(when, None, item.text)]})
            options = self._recommend(sooner, shorter, keep)
        else:
            options = self._recommend(shorter, keep)
        self.issue("ending", item.raw.strip(),
                   f"{entry['number']}つ目の字幕「{short(item.text)}」は読むのに約{self.seconds_text(entry['need'])}かかりますが、"
                   f"動画の終わりまで{self.seconds_text(have)}しかありません。", options, item.no)

    def _layout(self, entry: dict, plan: dict, position: str) -> dict | None:
        item, phrases = entry["item"], entry["word"]["phrases"]
        begin, finish = entry["from"], entry["until_final"]
        beside = any(p["from"] < finish and p["to"] > begin for p in plan["panels"])
        area = cap.caption_area(self.form, position, self.side if beside else None)
        missing = self.font.missing(item.text)
        if missing:
            marks = "".join(missing)
            plain = "".join(c for c in item.text if c not in missing and unicodedata.category(c) not in ("Mn", "Cf")).strip()
            self.issue("glyph", item.text, f"{entry['label']}「{short(item.text)}」の「{marks}」は、完成動画の文字では描けません(四角になります)。",
                       self._recommend(Option("その文字だけ外す", edit={item.no: [write_line(item.start, item.end, plain)]}),
                                       Option("video-editor で書き出す(.vedp を渡す)"), Option("このまま", accept=True)), item.no)
        lines = cap.break_lines(phrases, self.font, area)
        if lines is None and entry.get("voice") and len(phrases) == 1:
            if not any(t[0] == item.text for t in self.result.todo):
                self.result.todo.append((item.text, "1行に入らないので、改行してよい所が要ります", True))
            return None
        if lines is None:
            self._too_long(entry, area)
            return None
        return {"from": begin, "to": finish, "lines": lines, "text": item.text, "no": item.no, "voice": bool(entry.get("voice")),
                "center": area["center"], "middle": cap.block_middle(area, len(lines)),
                "size": area["size"], "outline": area["outline"]}

    def _too_long(self, entry: dict, area: dict) -> None:
        item, phrases = entry["item"], entry["word"]["phrases"]
        shorter = Option(f"文を短くする(全角で約{int(area['max_width'] // area['size']) * 2}文字まで)")
        groups = cap.split_phrases(phrases, self.font, area)
        if not groups:
            options = self._recommend(shorter)
        else:
            pieces = ["".join(g).strip() for g in groups]
            weights = [cap.rough_mora(p) for p in pieces]
            whole = max(1, sum(weights))
            begin = item.start
            span = (item.end - item.start) if item.end is not None else None
            lines = []
            for piece, weight in zip(pieces, weights):
                share = span * weight / whole if span else cap.seconds_to_read(entry["word"]["mora"] * weight / whole)
                stop = begin + share
                lines.append(write_line(begin, round(stop, 1) if span else None, piece))
                begin = math.ceil(stop * 10 - 1e-6) / 10 if not span else round(stop, 1)
            split = Option(f"{len(pieces)}枚に分けて続けて出す: " + " / ".join(f"「{p}」" for p in pieces), edit={item.no: lines})
            options = self._recommend(split, shorter)
        self.issue("long", item.raw.strip(), f"{entry['label']}「{short(item.text)}」は、長くて2行に入りません。", options, item.no)

    # ------------------------------------------------------------ 声の字幕

    def _voice(self, plan: dict) -> list:
        """声の字幕。時刻は声に合わせてあるので、読む時間を調べず、自分からは動かさない。"""
        if not self.spoken:
            return []
        if self.shape.get("material"):
            self.issue("voice", "fast", "録画を速くした動画では、声の字幕を出せません(声も残せないため)。",
                       [Option("録画の速さを変えない長さに、作り直す"),
                        Option("声の字幕を使わない", edit={line.no: [] for line in self.spoken})], self.spoken[0].no)
            return []
        ready = sorted(filter(None, map(self._voice_clock, self.spoken)), key=lambda e: e["start"])
        for entry, following in zip(ready, ready[1:]):
            item, after = entry["item"], following["item"]
            if following["start"] == entry["start"]:
                joined = write_line(item.start, max(item.end or 0, after.end or 0) or None, item.text + after.text)
                self.issue("voice", item.raw.strip(), f"【声の字幕】の「{short(item.text)}」と、次の「{short(after.text)}」が、同じ時刻に始まります。",
                           [Option("1つの字幕にまとめる(おすすめ)", edit={item.no: [joined], after.no: []}), Option("正しい時刻に直す")], item.no)
            entry["end"] = min(entry["end"], following["start"])
        out, gone, less = [], [], []
        for number, entry in enumerate(ready, 1):
            text, whole = entry["item"].text, entry["end"] - entry["start"]
            begin, finish = self.to_final(entry["start"]), self.to_final(entry["end"])
            if whole <= 0 or not cap.voice_remains(whole / self.fps, (finish - begin) / self.fps, bool(self.cut_at(entry["start"]))):
                gone += [text] if whole > 0 else []
                continue
            less += [text] if finish - begin < whole else []
            phrases = (self.words.get(text) or {}).get("phrases") or [text]
            entry.update({"from": begin, "until_final": finish, "voice": True, "label": f"{number}つ目の声の字幕",
                          "word": {"phrases": phrases if "".join(phrases) == text else [text], "mora": cap.rough_mora(text)}})
            placed = self._layout(entry, plan, self.position)
            out += [placed] if placed else []
        for texts, why in ((gone, "カットする所の声なので、出しません"), (less, "カットで声の一部がなくなるので、短い間だけ出ます")):
            if texts:
                rest = f" ほか{len(texts) - 5}個" if len(texts) > 5 else ""
                self.note(f"声の字幕 {len(texts)}個は、{why}: " + "".join(f"「{short(x)}」" for x in texts[:5]) + rest)
        return out

    def _voice_clock(self, line) -> dict | None:
        """声の字幕の、時刻の書き間違いを調べる。"""
        drop, fix = Option("この字幕を消す", edit={line.no: []}), Option("正しい時刻に直す")
        name = f"【声の字幕】の「{short(line.raw.strip(), 30)}」"
        if line.start is None:
            before = next((l for l in self.spoken if l.no == line.no - 1 and l.start is not None), None)
            joined = [Option("前の行の続きとして、1つの字幕にする(おすすめ)", edit={
                before.no: [write_line(before.start, before.end, before.text + line.text)], line.no: []})] if before else []
            self.issue("voice", f"{line.no}|{line.raw}", f"{name}に、時刻がありません。", [*joined, fix, drop], line.no)
            return None
        if line.status == "loose":
            self._confirm_reading(line, "声の字幕")
        start = self.frames(line.start)
        end = self.frames(line.end) if line.end is not None else start + self.frames(cap.seconds_to_read(cap.rough_mora(line.text)))
        if end <= start:
            fixed = write_line(line.end, line.start, line.text)
            self.issue("voice", line.raw.strip(), f"{name}は、終わりの時刻が始まりより前です。",
                       [Option(f"始まりと終わりを入れ替えて「{short(fixed, 30)}」にする(おすすめ)", edit={line.no: [fixed]}), fix, drop], line.no)
            return None
        if start >= self.total:
            self.issue("voice", line.raw.strip(), f"{name}は、動画の長さ({fmt_time(self.total / self.fps, True)})を超えています。", [fix, drop], line.no)
            return None
        return {"item": line, "start": start, "end": min(end, self.total)}

    # ------------------------------------------------------------ 音

    def _sound(self) -> dict:
        sound = {"original": False, "bgm": None}
        lines = [l for l in self.parsed.sound if l.text]
        fast, has = bool(self.shape.get("material")), self.state["recording"]["audio"]
        if lines:
            line, plain = lines[-1], nfkc(lines[-1].text)
            muted = re.search(r"消|けす|けし|なし|無|いらない|残さ|のこさ", plain)
            kept = re.search(r"残|のこ|あり|使う|そのまま", plain)
            off = Option("元の音を消して作る(おすすめ)", edit={line.no: ["消す"]})
            if muted and not (kept and not re.search(r"残さ|のこさ", plain)):
                pass
            elif not kept or muted:
                self.issue("sound", line.raw, f"【元の音】の「{line.text}」が、「消す」か「残す」か分かりません。",
                           [Option("消す", edit={line.no: ["消す"]}), Option("残す", edit={line.no: ["残す"]})], line.no)
            elif not has:
                self.issue("sound", line.raw, "【元の音】が「残す」になっていますが、この録画には音が入っていません。", [off], line.no)
            elif fast:
                self.issue("sound", line.raw,
                           "【元の音】が「残す」になっていますが、録画を速くした動画では、元の音は残せません(速くすると、聞き取れない音になるため)。",
                           [off, Option("録画の速さを変えない長さに、作り直す")], line.no)
            else:
                sound["original"] = True
        elif has and not fast:
            # 【元の音】が書かれていないとき
            sound["original"] = keeps_sound(self.state, bool(self.spoken))
        if self.spoken and has and not fast and not sound["original"] and not any(i.kind == "sound" for i in self.result.issues):
            self.note("元の音を消すので、声は聞こえません(声の字幕は出ます)。")
        songs = [l for l in self.parsed.bgm
                 if l.text and nfkc(l.text).strip(" ()（）。") not in ("なし", "無し", "ない", "無", "-")]
        if len(songs) > 1:
            self.issue("bgm", songs[1].raw, "【BGM】に曲が2つ以上書かれています。使えるのは1曲です。",
                       [Option(f"「{s.text}」を使う", edit={o.no: [] for o in songs if o is not s}) for s in songs], songs[1].no)
        elif songs:
            name = songs[0].text.strip("\"'「」")
            path = self._find_song(name)
            if path is None:
                self.issue("bgm", songs[0].raw, f"【BGM】の曲「{name}」が見つかりません。",
                           [Option(f"曲のファイルを、作品フォルダ({self.folder})に入れてもらう(おすすめ)"),
                            Option("BGMなしで作る", edit={songs[0].no: ["なし"]})], songs[0].no)
            else:
                info = media.probe_audio(path)
                volume = RULES["sound"]["bgm_volume_with_original" if sound["original"] else "bgm_volume"]
                sound["bgm"] = {**info, "volume": volume, "fade_out": min(RULES["sound"]["fade_out_seconds"], self.length / self.fps / 3)}
        return sound

    def _find_song(self, name: str) -> Path | None:
        given = Path(name).expanduser()
        if given.is_absolute():
            return given if given.is_file() else None
        for folder in (self.folder, Path(self.state["recording"]["path"]).parent):
            if (folder / name).is_file():
                return folder / name
            if not folder.is_dir():
                continue
            wanted = unicodedata.normalize("NFC", name).lower()
            for path in sorted(folder.iterdir()):
                if path.suffix.lower() not in AUDIO_FILES:
                    continue
                if wanted in (unicodedata.normalize("NFC", path.name).lower(), unicodedata.normalize("NFC", path.stem).lower()):
                    return path
        return None


def compile_plan(state: dict, parsed: Parsed, words: dict, font, folder: Path) -> Result:
    return Compiler(state, parsed, words, font, folder).run()


def excerpt(plan: dict, start: int, end: int) -> dict:
    """完成動画の start から end までのコマだけの設計図。短い見本を作るのに使う。"""
    total, first_view = end - start, plan["first_view"]
    segments, moves, panels = [], [], []
    for part in plan["segments"]:
        begin, finish = max(start, part["at"]), min(end, part["at"] + part["frames"] + part["hold"])
        if begin >= finish:
            continue
        # 最後のコマを止めて見せている所から始まるなら、その1コマだけを使う
        skip = min(begin - part["at"], part["frames"] - 1)
        moving = max(1, min(part["frames"], finish - part["at"]) - skip)
        segments.append({"at": begin - start, "src": round(part["src"] + skip / plan["fps"], 4), "frames": moving, "hold": finish - begin - moving})
    for move in plan["moves"]:
        if move["to"] <= start:
            first_view = move["view"]
        elif move["from"] < end:
            moves.append({**move, "from": move["from"] - start, "to": move["to"] - start})
    for panel in plan["panels"]:
        begin, finish = panel["from"] - start, panel["to"] - start
        if finish > 0 and begin < total:
            panels.append({"from": max(0, begin), "to": finish, "fade_in": panel["fade_in"] if begin >= 0 else 0,
                           "fade_out": min(panel["fade_out"], finish)})
    captions = [{**c, "from": max(0, c["from"] - start), "to": min(total, c["to"] - start)}
                for c in plan["captions"] if c["from"] < end and c["to"] > start]
    sound = dict(plan["sound"])
    if sound["bgm"]:
        fade = min(sound["bgm"]["fade_out"], total / plan["fps"]) if end == plan["total"] else 0
        sound["bgm"] = {**sound["bgm"], "start": start / plan["fps"], "fade_out": fade}
    shots = [{**s, "frame": max(0, s["frame"] - start)} for s, after in zip(plan["shots"], plan["shots"][1:] + [{"frame": end}])
             if s["frame"] < end and after["frame"] > start]
    return {**plan, "total": total, "segments": segments, "first_view": first_view, "moves": moves, "panels": panels,
            "captions": captions, "sound": sound, "shots": shots}

#!/usr/bin/env python3
"""声を文字にする所だけを、faster-whisper の入った Python で動かす小さなスクリプト。

editia.py から呼ばれる。通信はしない。聞き取り用のデータがパソコンになければ、終了コード 4 で知らせる。
"""
import argparse
import json
import os
import sys
import wave

# 部品が勝手にデータを取りに行かないようにする
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
sys.dont_write_bytecode = True


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", required=True)
    parser.add_argument("--sound", help="16kHz、1チャンネルの wav。省くと、使えるかだけを調べる")
    parser.add_argument("--out")
    parser.add_argument("--language", default="ja")
    parser.add_argument("--hint", default="")
    args = parser.parse_args()
    try:
        import numpy
        from faster_whisper import WhisperModel, download_model
    except ImportError:
        return 3
    try:
        folder = args.model if os.path.isdir(args.model) else download_model(args.model, local_files_only=True)
    except Exception:
        return 4
    if not args.sound:
        return 0
    with wave.open(args.sound) as sound:
        rate = sound.getframerate()
        samples = numpy.frombuffer(sound.readframes(sound.getnframes()), numpy.int16).astype(numpy.float32) / 32768
    total = len(samples) / rate
    try:
        model = WhisperModel(folder, device="auto", compute_type="default")
        segments = _read(model, samples, args, total)
    except (RuntimeError, ValueError):
        # 画像処理の部品がうまく使えないパソコンでは、ふつうの計算でやり直す
        model = WhisperModel(folder, device="cpu", compute_type="int8")
        segments = _read(model, samples, args, total)
    with open(args.out, "w", encoding="utf-8") as handle:
        json.dump(segments, handle, ensure_ascii=False)
    return 0


def _read(model, samples, args, total: float) -> list:
    found, _ = model.transcribe(
        samples, language=args.language, word_timestamps=True, vad_filter=True,
        condition_on_previous_text=False, hotwords=args.hint or None)
    out, shown = [], 0
    for part in found:
        words = [{"text": w.word, "start": round(w.start, 2), "end": round(w.end, 2), "sure": round(w.probability, 2)}
                 for w in part.words or []]
        if words:
            out.append({"words": words})
        percent = int(part.end / total * 100) if total else 100
        if percent >= shown + 10:
            shown = percent
            print(f"  聞き取り {min(100, percent)}%", flush=True)
    return out


if __name__ == "__main__":
    sys.exit(main())

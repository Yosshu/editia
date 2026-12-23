#!/usr/bin/env python3
"""全部のテストを、いくつかに分けて同時に動かす。python3 tests/run.py [名前の一部 ...]"""
import concurrent.futures
import os
import re
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main() -> int:
    wanted = sys.argv[1:]
    groups = []
    for path in sorted(HERE.glob("test_*.py")):
        if path.stem == "test_text":
            groups.append(path.stem)
            continue
        for name in re.findall(r"^class (\w+)\((?:unittest\.TestCase|\w*Case)\):", path.read_text(encoding="utf-8"), re.M):
            if not name.endswith("Case"):
                groups.append(f"{path.stem}.{name}")
    groups = [g for g in groups if not wanted or any(w in g for w in wanted)]

    def one(group: str) -> tuple:
        started = time.time()
        done = subprocess.run([sys.executable, "-B", "-W", "error::SyntaxWarning", "-m", "unittest", group], cwd=HERE,
                              capture_output=True, text=True, encoding="utf-8", errors="replace")
        return group, done.returncode, time.time() - started, done.stderr

    failed = 0
    with concurrent.futures.ThreadPoolExecutor(max(1, min(4, (os.cpu_count() or 2) - 1))) as pool:
        for future in concurrent.futures.as_completed([pool.submit(one, g) for g in groups]):
            group, code, seconds, said = future.result()
            count = re.search(r"Ran (\d+) test", said)
            print(f"{'OK  ' if code == 0 else 'だめ'} {group}({count.group(1) if count else 0}個、{seconds:.0f}秒)", flush=True)
            if code or not count or count.group(1) == "0":
                failed += 1
                print(said)
    print("全部通りました。" if not failed else f"{failed}組が通りませんでした。")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

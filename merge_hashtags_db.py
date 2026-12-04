#!/usr/bin/env python3
"""ローカルで追記されたハッシュタグDBと、GitHubから取得した最新DBを統合する。

使い方: python3 merge_hashtags_db.py バックアップ.csv 反映先.csv

- 反映先（GitHubの最新版）の行を優先して残す
- バックアップ（このMacで自動追加された分）にしかないタグだけを末尾に足す
"""

import csv
import sys
from pathlib import Path

FIELDS = ["hashtag", "description", "example_genres"]


def read_rows(path: str) -> list[dict]:
    p = Path(path)
    if not p.exists():
        return []
    rows = []
    with p.open("r", encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            tag = (row.get("hashtag") or "").strip()
            if not tag:
                continue
            rows.append({
                "hashtag": tag,
                "description": (row.get("description") or "").strip(),
                "example_genres": (row.get("example_genres") or "").strip(),
            })
    return rows


def main() -> int:
    if len(sys.argv) != 3:
        print("使い方: python3 merge_hashtags_db.py バックアップ.csv 反映先.csv")
        return 1

    backup_path, target_path = sys.argv[1], sys.argv[2]
    backup = read_rows(backup_path)
    target = read_rows(target_path)

    known = {r["hashtag"].lower() for r in target}
    added = [r for r in backup if r["hashtag"].lower() not in known]
    merged = sorted(target + added, key=lambda r: r["hashtag"].lstrip("#").lower())

    with Path(target_path).open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(merged)

    if added:
        print(f"このMacで追加されたタグ {len(added)}件を hashtags_db.csv に引き継ぎました")
    return 0


if __name__ == "__main__":
    sys.exit(main())

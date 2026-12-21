#!/bin/bash
cd "$(dirname "$0")" || exit 1
echo "=== DJ Tomomy ミュージック→Serato タグ同期 ==="

# --- GitHubで配布している場合：起動時に1回だけ最新版を取り込む ---
if [ -d ".git" ]; then
  echo "最新版を確認中..."
  TAGDB_BACKUP=""
  SKIP_UPDATE=0
  if [ -f "hashtags_db.csv" ] && ! git diff --quiet -- hashtags_db.csv 2>/dev/null; then
    TAGDB_BACKUP="$(mktemp "${TMPDIR:-/tmp}/djtags.XXXXXX" 2>/dev/null)"
    if [ -n "$TAGDB_BACKUP" ] && cp "hashtags_db.csv" "$TAGDB_BACKUP" 2>/dev/null; then
      git checkout -- hashtags_db.csv 2>/dev/null
    else
      TAGDB_BACKUP=""
      SKIP_UPDATE=1
      echo "（ローカルのハッシュタグDBを退避できなかったため、最新版の確認はスキップします）"
    fi
  fi
  if [ "$SKIP_UPDATE" -eq 0 ]; then
    if ! GIT_TERMINAL_PROMPT=0 git pull --rebase --autostash --quiet; then
      git rebase --abort >/dev/null 2>&1
      echo "（最新版を取得できませんでした。オフライン・通信エラー・ローカル変更との競合のいずれかです。今あるバージョンで続行します）"
    fi
  fi
  if [ -n "$TAGDB_BACKUP" ]; then
    if ! python3 merge_hashtags_db.py "$TAGDB_BACKUP" "hashtags_db.csv"; then
      cp "$TAGDB_BACKUP" "hashtags_db.csv"
    fi
    rm -f "$TAGDB_BACKUP"
  fi
  if [ -n "$(git diff --name-only --diff-filter=U 2>/dev/null)" ]; then
    echo "（競合したファイルがあります。今回はこのまま続行します。気になる場合はフォルダを作り直してください）"
  fi
  echo ""
fi

# --- Python 3 の確認 ---
if ! command -v python3 >/dev/null 2>&1; then
  echo "python3 が見つかりません。Xcode Command Line Tools をインストールしてから、もう一度実行してください。"
  echo "Enterキーで閉じます..."
  read -r _ 2>/dev/null
  exit 1
fi

python3 music_to_serato_sync.py "$@"
EXIT_CODE=$?

echo ""
if [ "$EXIT_CODE" -ne 0 ]; then
  printf '（エラーで終了しました。終了コード: %s）\n' "$EXIT_CODE"
fi
echo "Enterキーで閉じます..."
read -r _ 2>/dev/null
exit "$EXIT_CODE"

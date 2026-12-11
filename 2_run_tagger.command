#!/bin/bash
cd "$(dirname "$0")" || exit 1
echo "=== DJ Tomomy 自動タグ付け実行 ==="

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

# --- 起動時に1回だけ：音声試聴用ツールの確認 ---
if ! command -v ffmpeg >/dev/null 2>&1 && ! python3 -c "import imageio_ffmpeg" >/dev/null 2>&1; then
  echo "音声試聴用のツール (imageio-ffmpeg) を初回のみ導入しています..."
  python3 -m pip install --user --quiet imageio-ffmpeg || true
fi

# --- このウィンドウを閉じずに、何フォルダでも続けてタグ付けできる ---
RUN_COUNT=0
while true; do
  if [ "$RUN_COUNT" -eq 0 ]; then
    echo "タグ付けしたい曲が入ったフォルダを、このウィンドウにドラッグ＆ドロップして Enter を押してください（終了する場合はそのまま Enter または q）："
  else
    echo "------------------------------------------------------------"
    echo "続けて別のフォルダをタグ付けする場合は、ドラッグ＆ドロップして Enter（終了はそのまま Enter または q）："
  fi

  # 入力が閉じられた場合（Ctrl+D など）もエラーで止まらず終了する
  if ! read -r INPUT; then
    echo ""
    echo "終了します。"
    break
  fi

  FOLDER_PATH="$INPUT"
  FOLDER_PATH="${FOLDER_PATH%\"}"
  FOLDER_PATH="${FOLDER_PATH#\"}"
  FOLDER_PATH="${FOLDER_PATH%\'}"
  FOLDER_PATH="${FOLDER_PATH#\'}"
  FOLDER_PATH=$(echo "$FOLDER_PATH" | sed 's/\\ / /g' | xargs)

  # 何も入れずに Enter、または q / Q で終了
  case "$FOLDER_PATH" in
    ""|q|Q)
      echo "終了します。"
      break
      ;;
  esac

  # フォルダとして存在しない場合は、終了せずに次の入力待ちへ戻る
  if [ ! -d "$FOLDER_PATH" ]; then
    echo "フォルダが見つかりません： $FOLDER_PATH"
    echo "パスを確認して、もう一度ドラッグ＆ドロップしてください。"
    echo ""
    RUN_COUNT=$((RUN_COUNT + 1))
    continue
  fi

  echo ""
  python3 dj_tagger.py "$FOLDER_PATH" --review
  DJ_TAGGER_STATUS=$?

  echo ""
  if [ "$DJ_TAGGER_STATUS" -ne 0 ]; then
    echo "（この回はエラーで終了しました。終了コード: $DJ_TAGGER_STATUS）"
    echo "（原因を確認したうえで、このまま次のフォルダを指定しても大丈夫です）"
  fi

  RUN_COUNT=$((RUN_COUNT + 1))
done

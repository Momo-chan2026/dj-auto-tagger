#!/bin/bash
cd "$(dirname "$0")"
echo "=== DJ Tomomy 自動タグ付けツール セットアップ ==="
if ! command -v python3 >/dev/null 2>&1; then
  echo "python3 が見つかりません。Xcode Command Line Tools をインストールしてください。"
  read -p "Enterキーで終了..."
  exit 1
fi

echo "必要なライブラリ (mutagen, imageio-ffmpeg) をインストールしています..."
python3 -m pip install --user --upgrade mutagen imageio-ffmpeg || pip3 install --upgrade mutagen imageio-ffmpeg

if [ ! -f "gemini_api_key.txt" ]; then
  touch gemini_api_key.txt
  echo ""
  echo "gemini_api_key.txt を作成しました。"
  echo "Google AI Studio で取得したAPIキーをこのファイルに1行だけ貼り付けて保存してください。"
fi

echo ""
echo "セットアップ完了！"
read -p "Enterキーで閉じます..."

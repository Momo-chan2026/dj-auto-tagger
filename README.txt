【DJ Tomomy 自動タグ付けツール 使い方】

■ 初回だけやること
1. Google AI Studio (https://aistudio.google.com/apikey) で無料のAPIキーを発行してコピーする
2. このフォルダにある「1_install_tools.command」をダブルクリックして実行する
   （※「開発元を検証できないため開けません」と出た場合は、右クリック →「開く」を押してください）
3. 自動で作られた「gemini_api_key.txt」を開き、APIキーだけを貼り付けて保存する

■ 毎回やること
1. DLした曲（MP3 / M4A / AIFF）を1つのフォルダにまとめる（※念のため最初はコピーしたフォルダでお試しください）
2. 「2_run_tagger.command」をダブルクリック（初回は右クリック→「開く」）
3. 黒い画面が出たら、曲の入ったフォルダをドラッグ＆ドロップして Enter を押す
4. 最初は「テスト実行（書き換えなし）」で結果を確認し、問題なければ本番実行！
5. 終わったフォルダをそのまま iTunes（ミュージック）にドラッグすれば、Seratoにも反映されます。
   ※全曲の変換結果は同じフォルダの「tag_log.csv」にも保存されます。

■ GitHubで自動更新する場合（初回だけ・ファイル置き換え不要になります）
1. 「ターミナル」を開き、下の2行を1行ずつコピペして Enter
     cd ~/Desktop
     git clone https://github.com/Momo-chan2026/dj-auto-tagger.git
   （「git」が無いと言われたら、お知らせください。先に入れる方法をご案内します）
2. デスクトップにできた「dj-auto-tagger」フォルダで「1_install_tools.command」を実行し、
   自動でできた「gemini_api_key.txt」にAPIキーを貼り付けて保存
3. 以降は「2_run_tagger.command」を開くたびに、最新版を自動で取り込みます
   ※オフラインのときは、今あるバージョンのまま普通に動きます
   ※このMacで自動追加されたハッシュタグは、更新時に消えずに引き継がれます
   ※APIキーと tag_log.csv はGitHubには送られません（.gitignore で除外）

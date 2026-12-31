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
   （1つのフォルダが終わっても画面は閉じません。続けて別のフォルダをドラッグ＆ドロップ→Enterで、そのまま次のタグ付けに進めます）
4. テスト解析の結果（[1] [2]... の番号付き）と「tag_log.csv」が出るので、内容を確認して：
   ・全部OK → `y` + Enter でそのまま本番反映（API再通信なし・1秒で完了）
   ・一部だけ間違いがある → スキップしたい番号（例: `3` や `3, 7`）を入力して Enter で、その曲だけ除いて残りを反映！
   ・反映せずにやめる → `n` + Enter
   ※何も入れずに Enter（空Enter）では終了しません（誤終了防止のため、メッセージを出して入力をもう一度待ちます）
   ※確認画面で30分間入力がない場合は、自動でファイルを書き換えずに終了します（`--confirm-timeout <分>` で変更、`0` でタイムアウトなし）
5. 終わったフォルダをそのまま iTunes（ミュージック）にドラッグすれば、Seratoにも反映されます。
   ※全曲の変換結果は同じフォルダの「tag_log.csv」にも保存されます。
   ※途中でタイムアウト・混雑・中断（Ctrl+C や画面を閉じた等）で止まってしまっても大丈夫。
     もう一度同じフォルダで実行すると、解析済みの曲は自動でキャッシュから読み込んでスキップし、残りの曲だけ続きから解析します。
   ※続けて次のフォルダをやるときは、もう一度ドラッグ＆ドロップして Enter するだけ。
     終わりたいときは、何も入れずに Enter（または「q」＋Enter）で画面が閉じます。
     フォルダのパスが違っていて「フォルダが見つかりません」と出たときも、画面は閉じずに待機に戻ります。
     （フォルダは1つずつ指定してください。2つ同時にドラッグすると上の表示になりやすいです）

■ すでにミュージック（iTunes）に入っている曲に #SNSTrend を付ける（3_tag_itunes_snstrend.command）
- Pickleの毎朝のDJトレンド配信で紹介された曲（pickle_trend_tracks.json）と、ミュージックのライブラリを照合して、Grouping（グループ欄）に #SNSTrend を追記するツールです。
1. 「3_tag_itunes_snstrend.command」をダブルクリック（初回は右クリック →「開く」）
   ※初めて使うときは macOS から「ターミナル」が「ミュージック」を操作してよいか聞かれます。「OK」を押してください
     （出てこない・許可されていない場合は、システム設定 → プライバシーとセキュリティ → オートメーション で「ターミナル」の「ミュージック」をオンに）
   ※「3_tag_itunes_snstrend.command」が見つからないときは、先に「2_run_tagger.command」を一度起動するか、ターミナルで `git pull` して最新版を取得してください
2. ライブラリからピクル配信曲を検索し、一致した曲の番号付きリスト（現在の Group と、一致した配信の日付・URL）が表示されます
   ※配信曲の曲名から検索キーワードを作り、ミュージック側で「曲名にキーワードを含む曲」だけを検索するので、14,000曲を超えるライブラリでも数十秒ほどで終わります
   ※照合中は `照合中... [1/8] (12曲確認)` のように進み具合が表示されます
3. 全部反映 → `y` + Enter ／ 一部スキップ → スキップしたい番号（例: `3` や `3, 7`） ／ やめる → `n` + Enter
   ※何も入れずに Enter（空Enter）では終了しません（もう一度入力を受け付けます）
   ※30分間入力がない場合は自動で終了します（`--confirm-timeout <分>` で変更、`0` でタイムアウトなし）
   ※すでに #SNSTrend が付いている曲は自動でスキップします
   ※既存のグループタグ（#Pop など）は消さず、末尾に「, #SNSTrend」を足すだけです
   ※新しくダウンロードして「2_run_tagger.command」でタグ付け → ミュージックに入れる曲にも、配信リストと一致すれば自動で #SNSTrend が付きます

■ ミュージックで変更したタグ（Grouping / Comment / Genre）を Serato に反映する（4_sync_music_to_serato.command）
- macOS の「ミュージック」で Grouping（グループ）や Comment（コメント）を変更しても、Serato DJ Pro に反映されないことがあるための同期ツールです。
  （ミュージックは MP3 に GRP1（Grouping）や言語違いの COMM・ID3v2.4 で書き込むことがあり、Serato が読む TIT1 / COMM(lang='eng', desc='') / TCON（ID3v2.3）と食い違うためです）
1. ミュージックで反映したい曲を選択する（選択しない場合は、直近24時間以内に「ミュージック」で曲情報を変更した曲が対象になります）
2. 「4_sync_music_to_serato.command」をダブルクリック（初回は右クリック →「開く」）
   ※初めて使うときは macOS から「ターミナル」が「ミュージック」を操作してよいか聞かれます。「OK」を押してください
     （出てこない・許可されていない場合は、システム設定 → プライバシーとセキュリティ → オートメーション で「ターミナル」の「ミュージック」をオンに）
   ※「4_sync_music_to_serato.command」が見つからないときは、先に「2_run_tagger.command」を一度起動するか、ターミナルで `git pull` して最新版を取得してください
3. 書き込みが必要な曲の番号付きリスト（Genre / Group / Comment の書き込む値と、変更がある場合は現在の値）が表示されます
   ※すでに Serato 向けタグと一致している曲は自動でスキップします
   ※WAV など対応していない形式、クラウドのみの曲、見つからないファイルはスキップして件数を表示します
4. 全部反映 → `y` + Enter ／ 一部スキップ → スキップしたい番号（例: `3` や `3, 7`） ／ やめる → `n` + Enter
   ※何も入れずに Enter（空Enter）では終了しません（もう一度入力を受け付けます）
   ※30分間入力がない場合は自動で終了します（`--confirm-timeout <分>` で変更、`0` でタイムアウトなし）
5. 完了後、Serato DJ Pro で対象の曲を選んで 右クリック → 「Re-scan File Information」（または Serato を再起動）を押すと反映されます
- 仕組み:
  ・MP3 / AIFF: Grouping を `TIT1`（ミュージック用に `GRP1` も同じ値に）、Comment を `COMM(lang='eng', desc='')`、Genre を `TCON` に、ID3v2.3 で書き込みます
    （言語違い・説明違いの COMM は整理し、すでに入っている他のタグは保持します）
  ・M4A / AAC: `©grp` / `©cmt` / `©gen` を書き込みます
  ・ミュージック側で空にした項目は、ファイル側の該当タグも削除します
  ・内容の確認だけしたい場合は `--dry-run`、対象期間を変えたい場合は `--hours <時間>`（既定 24）を付けて実行できます

■ リンク切れの曲（!マークの曲・ファイルが見つからない曲）を探してまとめる（5_find_missing_tracks.command）
- ミュージックのライブラリ全曲（14,000曲以上）を軽くスキャンして、リンク切れの曲を専用プレイリスト「⚠️ リンク切れチェック」にまとめるツールです。
  （曲の削除はしません。プレイリストの中身を見ながら、消してよい曲を自分で選んで削除できます）
1. 「5_find_missing_tracks.command」をダブルクリック（初回は右クリック →「開く」）
   ※初めて使うときは macOS から「ターミナル」が「ミュージック」を操作してよいか聞かれます。「OK」を押してください
     （出てこない・許可されていない場合は、システム設定 → プライバシーとセキュリティ → オートメーション で「ターミナル」の「ミュージック」をオンに）
   ※「5_find_missing_tracks.command」が見つからないときは、先に「2_run_tagger.command」を一度起動するか、ターミナルで `git pull` して最新版を取得してください
   ※外付けドライブに入っている曲は、ドライブを接続した状態で実行してください
2. ライブラリの曲数を確認して、500曲ずつ読み出します（`スキャン中... [500/14326]` のように進み具合が表示されます）
   ※1チャンク（500曲）が失敗・タイムアウトしたときは、50曲ずつ → だめなら1曲ずつ（try付き）に自動で小分けにして読み直します
3. スキャン結果が表示されます:
   ・[場所なし/クラウド]: Musicに保存先の場所情報がない曲（Apple Musicのストリーミング曲など、もともとファイルがない曲も含まれます）
   ・[ファイル実体なし]: 保存先に指定されたファイルが見つからない曲（Musicで「!」が付く前の隠れリンク切れも含みます）
   ※先頭30曲までを `Artist - Title [状態]` の形で表示します（ファイル実体なしの曲は保存先パスも表示）
4. プレイリストを作ってよければ `y` + Enter ／ 何もしないなら `n` + Enter
   ※何も入れずに Enter（空Enter）では終了しません（もう一度入力を受け付けます）
   ※30分間入力がない場合は自動で終了します（`--confirm-timeout <分>` で変更、`0` でタイムアウトなし）
   ※確認すると、ミュージックのプレイリスト「⚠️ リンク切れチェック」を毎回作り直して（同じ名前のプレイリストを削除→新しく作成。曲のファイルやライブラリの曲は削除されません）、リンク切れの曲を persistent ID でまとめて入れます
5. 完了後、ミュージックのプレイリスト「⚠️ リンク切れチェック」を開いて中身を確認し、消してよい曲は全選択（Command + A）→ Option + Delete で削除できます
- 結果の確認だけしたい場合は `--dry-run`、プレイリスト名を変えたい場合は `--playlist "<名前>"` を付けて実行できます

■ GitHubで自動更新する場合（初回だけ・ファイル置き換え不要になります）
1. GitHubから「dj-auto-tagger」フォルダを取得する（初回だけ）
   「ターミナル」を開いて、下の5行を1行ずつコピペして Enter
       cd ~/Desktop
       mv dj-auto-tagger dj-auto-tagger-OLD
       git clone https://github.com/Momo-chan2026/dj-auto-tagger.git
       cp dj-auto-tagger-OLD/gemini_api_key.txt dj-auto-tagger/ 2>/dev/null
       cp dj-auto-tagger-OLD/hashtags_db.csv dj-auto-tagger/ 2>/dev/null
   （①今のフォルダをOLDに退避 ②GitHubから新しく取得 ③APIキーとハッシュタグDBを引き継ぐ）
   ※もしユーザー名／パスワードを聞かれた場合（リポジトリを非公開にした場合）は、
     「GitHub Desktop」（https://desktop.github.com）を入れて、
     サインイン → File → Clone repository → Momo-chan2026/dj-auto-tagger を選ぶのがラクです
2. 新しい「dj-auto-tagger」フォルダで「2_run_tagger.command」をダブルクリックして実行
   （「1_install_tools.command」はもう不要。前のフォルダで自動追加したハッシュタグも、
     上のコピーで引き継がれ、初回実行時に最新版と安全に統合されます）
3. 以降は「2_run_tagger.command」を開くたびに、最新版を自動で取り込みます
   ※オフラインのときは、今あるバージョンのまま普通に動きます
   ※このMacで自動追加されたハッシュタグは、更新時に消えずに引き継がれます
   ※APIキーと tag_log.csv はGitHubには送られません（.gitignore で除外）
   ※フォルダはそのままの場所で使ってください（名前を変えたり中身を別フォルダに移すと自動更新が止まります）
   ※動作確認して問題なければ、OLDのフォルダは削除してもOKです

============================================================
■ 現在の仕様書（2026-12-22 更新）
============================================================

1. 対象ファイル・モデル
   - 対応形式: MP3 / M4A (AAC) / AIFF（既存タグを保持しつつ追記・更新）
   - 使用AIモデル: gemini-3.8-flash（混雑時は gemini-3.5-flash-lite → gemini-3.5-flash へ自動フォールバック）
   - 1回の送信曲数: 8曲ずつ（バッチ間隔 6秒、実音再確認時は4曲ずつ）
   - 混雑(429/503)・タイムアウト対策と途中再開: 下の「7. 混雑・タイムアウト対策と途中再開」参照
   - 音声試聴によるリズム・雰囲気判定（2段階方式）:
     ・まず全曲をテキスト情報で高速解析し、ジャンルが `Latin Trap` と判定された曲のみ、サビ付近30秒（45秒目〜、短い曲は中盤）をモノラル64kbps MP3で切り出してGeminiに聴かせ、Dembow（Reggaeton）かトラップビート（Latin Trap）かを実音で再判定
     ・Macに `ffmpeg` / `imageio-ffmpeg` がない場合は `2_run_tagger.command` 起動時に自動導入（実音再確認をスキップしたい場合は `--no-audio`）
   - Riddim名のGoogle検索裏取り（2026-12-11〜）:
     ・`Dancehall` / `Reggae` と判定された曲のみ、2段階目で Gemini の Google検索（Search Grounding）を使い、その曲の使用Riddimを検索で確認
     ・検索結果に明確な記載があり、実際に検索が行われた（groundingMetadata あり）場合だけコメント欄へ `〇〇 Riddim` を追記（`NONE`・未確認・検索失敗時は追記しない／記憶任せの判定には戻さない）
     ・通常解析AIにはRiddim名を書かせない（記憶だけの誤ったRiddim名の大量発生を防ぐため）
     ・1曲ごとに1.5秒待機（`--riddim-sleep` で変更）。429/503はリトライし、検索に対応しないモデル（400等）は警告のみでその曲のRiddimを空にする（バッチは止まらない）。検索自体をスキップしたい場合は `--no-riddim-search`

2. アーティスト名・曲名・リリース年
   - アーティスト名:
     ・日本のアーティストは元の日本語表記のまま保持
     ・海外アーティストのカタカナ表記は英語・アルファベット表記に統一
     （`artist_dict.csv` に登録した表記変換ルールを優先適用。例: `ファルッコ` → `Farruko`）
   - アルバムアーティスト（Album Artist）:
     ・海外アーティストの曲で、アルバムアーティスト欄が日本語のまま残っている場合は、Artist と同じように英語表記へ更新（MP3/AIFF は `TPE2`、M4A は `aART`。ID3 は `TPE1` と同じ ID3v2.3 UTF-16）
     ・英語表記は「`artist_dict.csv` の完全一致 → 曲の元の Artist と同じアーティストなら英語化後の Artist → 別のカタカナアーティスト名なら AI が返す `album_artist_en`」の順で決定
     ・日本のアーティストの曲（`J-Pop` / `J Rap`、英語化後も名前が日本語の邦楽 `Kids` など）は変更しない
     ・`Various Artists` / `V.A.` / `オムニバス` などのコンピレーション表記、すでに英語のアルバムアーティスト、空欄（空欄は埋めない）はそのまま
     ・確認画面に `Album Artist : ファルッコ -> Farruko` のように表示され、`tag_log.csv` の末尾の `OldAlbumArtist` / `NewAlbumArtist` 列にも記録
   - 曲名（Titleタグ）:
     ・通常曲は既存のタイトルを書き換えずそのまま保持（レコードプール特有の `Intro` / `Dirty` / `Clean` / `xx Edit` 等は AI 解析時のみ除外して原曲を特定）
     ・`Transition` ジャンルのみ、曲名内のBPM変化（例: `120-90`）を抽出し、曲名の一番最初へ移動（例: `120-90 曲名 (Transition)`）
   - 文字化け対策（スペイン語などのアクセント記号・ID3統一）:
     ・全タグのアクセント記号（`ñ`, `á`, `é`, `í`, `ó`, `ú`, `ü`, `ç` 等）を通常の英字（`n`, `a`, `e`, `i`, `o`, `u`, `c` 等）へ自動変換（日本語の濁点・半濁点や絵文字はそのまま保持）
     ・MP3/AIFFは全テキストフレームを「ID3v2.3 ＋ UTF-16（Unicode）」で統一保存し、古いID3v1タグを削除してiTunesでの文字化けを防止
   - リリース年: 未入力の曲のみ西暦4桁を自動補完（すでに入っている曲は上書きしない）
     ・元ファイルの年タグが `0` / `0000` など無効な値の場合は「年が入っていない曲」として扱い、AIの推定年で上書き
     ・すでに有効な西暦（例: `2019`）が入っている曲は、これまでどおり上書きしない
   - リリース年の iTunes 自動補完（2026-12-29〜）:
     ・元ファイルの年タグも AI の推定年も空欄だった曲だけ、iTunes Search API（無料・APIキー不要）で曲を検索し、一致した候補の一番古いリリース年を採用（ベスト盤・再発盤より元のリリース年を優先）
     ・曲名・アーティスト名が十分一致する候補だけを採用（カラオケ・トリビュート・ララバイ等のカバーは除外）
     ・検索語・一致判定は DJcity 等のレコードプール特有の表記に対応（2026-12-29 強化）:
       ・曲名の括弧ノイズ `(DJcity Intro)` / `(DJcity Intro - Dirty)` / `(Dirty)` / `(Clean)` / `(Intro - Dirty)` 等を除去
       ・「曲名 - DJ xxx Acap Intro」「曲名 - xxx Remix」「曲名 - xxx Club Edit」「曲名 - xxx Bootleg」「曲名 - Transition / Mashup / Flip / Rework / Cut / VIP / Extended / Intro」など、ダッシュ以降が DJ エディット語で終わる末尾を除去（`CHAMPION - DJ Bizzon Champion Acap Intro (Dirty)` → `CHAMPION`、`Las Solteras - DJ Tek One & DJ-X Remix` → `Las Solteras`、`Punto G - DJ Blayox Club Edit (Dirty)` → `Punto G`、`La Colegiala - Lincoln Baio Estoy De Tu Parte Bootleg` → `La Colegiala`）
       ・末尾の単語 `Remix` を除去（`Monalisa Remix - GUALTIERO Remix` → `Monalisa`）
       ・全検索語で、返ってきた候補のアーティストを（共演者を含む）入力アーティスト名と照合し、カバー・カラオケ・悩らわしい別アーティストは拒否
       ・1回目の検索語（feat. 以降を除いたアーティスト + 素の曲名）で見つからないときは、共演者を先頭の1人に絞った検索語（`HAVEN. & Kaitlin Aragon` → `HAVEN`、`Ovy On The Drums, Myke Towers & Saiko` → `Ovy On The Drums`）も試す（末尾のピリオドは除く）
       ・共演者が複数いる入力は、アーティスト欄に全員の名前が入っている候補を優先（`Lojay, Sarz & Chris Brown` の `Monalisa Remix` → 2021年の Lojay & Sarz だけのオリジナルではなく、3人全員が入る 2022年のリミックス盤を採用）。全員一致の候補が無ければ、一部一致の候補の一番古い年を使う
       ・USストアで見つからなければ JP ストアも確認。検索 API の索引に無い曲（Apple Music には存在しても search 結果が 0 件の曲）は空欄のまま
     ・見つからない・通信エラー・タイムアウト時は空欄のまま続行（処理は止まらない）
     ・補完できた曲は確認画面に `Year補完(iTunes): 2024` のように表示し、`tag_log.csv` の `Year` 列にも記録
     ・iTunes検索での補完をスキップしたい場合は `--no-year-search`

3. ジャンル振り分けルール
   - `Holiday` ジャンルは廃止（使用しない）
   - クリスマスソングも `Holiday` は使わず、曲調どおりの通常ジャンル（`Main Stream` / `R & B` / `Salsa` / `Bachata` / `Merengue` / `Cumbia` / `Reggaeton` など。`Latin Pop` は廃止。スペイン語のクリスマス曲も `World` には入れない）を選び、グループ欄にクリスマスタグを付与（下の4参照）
   - `Latin Pop` ジャンルは廃止（2026-12-21〜・使用しない）
     ・これまで `Latin Pop` に分類していた曲（スペイン語・ラテン圏のポップス／歌モノ／バラード／ラテン・クロスオーバーのポップス等）は、曲調に合わせて既存のラテンジャンル／許可ジャンルへ振り分け（例: ダンス・ポップ調 → `Main Stream` / `Dance`、R&B寄り → `R & B`、レゲエトン／デンボウ調 → `Reggaeton` / `Dembow`、ラテン・トラップ → `Latin Trap`、ラテン・アフロ → `Latin Afro`、ラテン・ハウス → `Latin House`、グアラチャ → `Guaracha`、ムーンバートン → `Moombahton`、チャチャ → `Chacha`、バチャータ → `Bachata`、サルサ → `Salsa`、メレンゲ → `Merengue`、クンビア → `Cumbia`、スペイン語ラップ → `Spanish Rap`、スペイン語レゲエ → `Spanish Reggae`、その他のラテン歌モノ・伝統系 → `Main Stream` / `Dance` / `R & B` など。**`World` には絶対に入れない**）
     ・そのうえで、グループ欄に `#LatinPop` を必ず付与する
     ・AIが誤って `genre` に `Latin Pop` を返した場合も、プログラム側で `Main Stream` に振り替えてグループ欄に `#LatinPop` を自動追記する（元ファイルの genre が `Latin Pop` だった場合も同様）
   - Salsa / Bachata / Merengue / Cumbia 優先ルール（2026-12-21〜・絶対）
     ・ラテン界のポップス的知名度があるアーティスト（Marc Anthony / Gilberto Santa Rosa / Victor Manuelle / Romeo Santos / Aventura / Juan Luis Guerra / Elvis Crespo 等）の楽曲でも、曲調・リズムが Salsa（クラベ・ピアノのモントゥーノ・コンガ／ティンバレス／ホーンセクションのサルサリズム。例: Marc Anthony「Palabras Del Alma」）／ Bachata（レキントギター＋ボンゴ／グイラ）／ Merengue ／ Cumbia なら、絶対に `#LatinPop` や `World` / `Main Stream` に逃げず、必ず `genre` を `Salsa` / `Bachata` / `Merengue` / `Cumbia` にする
     ・`#LatinPop` は純粋なラテン・ポップス／バラード／クロスオーバー曲のみに使い、Salsa / Bachata / Merengue / Cumbia の曲には付けない
     ・AIが上記ジャンルに `#LatinPop` を付けてしまった場合や、既存のグループ欄に `#LatinPop` が残っている場合も、プログラム側（`strip_latinpop_tag()`）で自動的に除去する
     ・Salsa の国タグ（`[PR🇵🇷]` 等）＋サブジャンル（`Dura` / `Romantica`）の付与ルールは従来どおり
   - World ジャンルのルール（2026-12-21〜）
     ・ラテン・スペイン語の曲は基本的に `World` には絶対に入れない。必ず既存のラテンジャンル（`Salsa` / `Bachata` / `Merengue` / `Cumbia` / `Chacha` / `Reggaeton` / `Dembow` / `Latin Trap` / `Spanish Rap` / `Spanish Reggae` / `Latin House` / `Latin Afro` / `Guaracha` / `Moombahton` 等）か、ポップ／ダンス調なら `Main Stream` / `Dance` / `R & B` のいずれかに分類する
     ・`World` は、スペイン語・英語・日本語以外の言語・地域の楽曲で、かつ他の許可ジャンル（`K-Pop` / `French` / `Afrobeats` / `Funki` / `Reggae` / `Dancehall` / `Soca` 等）に明確な受け皿がない場合のみ使用する
   - 洋楽ポップス・Top40系: 「Pop」は使わず「Main Stream」に統一（ただし Hip Hop / R&B ベースのクロスオーバー曲は土台のジャンルを選び、ポップ要素があればグループ欄に `#Pop` を付与）
   - K-Pop ジャンルのルール（2026-12-31〜・必須）: 韓国のポップグループ・ソロアーティストの曲（BTS, BLACKPINK, NewJeans, Stray Kids, TWICE, aespa, SEVENTEEN, LE SSERAFIM, IVE, (G)I-DLE, NCT, Red Velvet, ITZY, ATEEZ, ENHYPEN, TXT, Jungkook, Jennie, Lisa, Rosé 等）は、英語歌詞・英語版リリース・世界的ヒット曲でも必ず `genre` を `K-Pop` にする（`Main Stream` / `World` / `Hip Hop` / `R & B` / `Dance` 等には分類しない）。`KPop` / `Kpop` / `KPOP` / `K-POP` / `k-pop` / `Korean Pop` 等の表記ゆれも `K-Pop` に正規化する。`Transition` の曲は従来どおり `genre` を `Transition` にし、`transition_genre` に `K-Pop` を入れる
   - タイトル／ファイル名に `(House Edit)` や `Transition` 等のジャンル・用途表記がある場合はそのジャンルを優先
   - `EDM` の厳格ルール（必須・2026-12-22〜）
     ・`EDM` は本物のエレクトロニック・ダンス・ミュージック（Big Room / Festival EDM / Dubstep / Future Bass / Progressive House 等の明確な EDM サウンド）か、曲名・ファイル名に `(EDM Remix)` と明記されている曲にのみ使用
     ・Hip Hop / R & B 曲の DJ リミックス・エディット（例: Kanye West「Father Stretch My Hands, Pt. 1 - Lincoln Baio Remix」、元のグルーヴが Hip Hop / R & B の DJ Intro / Club Remix 等）は、ダンス向けのリミックスであっても `EDM` にせず、土台のジャンル（`Hip Hop` / `R & B`）を選ぶ
     ・プログラム側の安全策として `apply_edm_genre_guard()` を追加：アーティストが Kanye West（`Ye` 含む）で曲名・ファイル名に `Father Stretch My Hands` を含み、`(EDM Remix)` / `Dubstep` / `Future Bass` 等の明示表記がなく `EDM` と判定された場合は `Hip Hop` に上書きし、グループ欄に Hip Hop の地域タグが無ければ `#Midwest` を追記（AI出力・元ファイルの genre・キャッシュ済み結果のいずれでも補正）
   - `Transition` ジャンルの元ジャンル（2026-12-22 仕様変更）
     ・`genre` が `Transition` の曲は、元ジャンル（`Hip Hop` / `Main Stream` / `R & B` / `Reggaeton` / `Latin` / `House` / `Dancehall` 等）を `comment` 欄ではなく **グループ欄に `#` タグとして付与**（例: `Hip Hop` -> `#HipHop`, `R & B` -> `#R&B`, `Main Stream` -> `#Pop`, `Reggaeton` -> `#Reggaeton`）
     ・**元ジャンルが `Main Stream` のときは `#MainStream` ではなく `#Pop` を付与**（2026-12-22 ユーザー指定。`Main Stream` / `MainStream` / `#MainStream` の表記ゆれや大文字小文字を問わず `#Pop` にする）
     ・プログラム側の `format_transition_genre_tag()` がジャンル名内の空白を詰めて `#` を1つに整形し（AIが `#Dancehall` のように `#` を付けていても二重にしない）、既存のグループタグは残して重複なく追記する。`comment` には元ジャンルを追加しない
     ・**Transition の元ジャンル補完（2026-12-29〜）**: Gemini が `transition_genre` を空（または `Transition`・ゴミ値）で返したとき／旧キャッシュに `transition_genre` が無いときでも、`infer_transition_genre()` が次の優先順で元ジャンルを決めてグループ欄に `#` タグを付ける（どの結果も最後は `format_transition_genre_tag()` で整形。`#Transition` は絶対に付けない）
       ① Gemini の `transition_genre`（大文字小文字・`#` 付き等の表記ゆれは正式名に寄せる）
       ② 元ファイルの genre タグ（`Hip Hop` / `Reggaeton` / `Dancehall` 等の許可ジャンル、`Pop` は `Main Stream` = `#Pop`、`Hip-Hop/Rap` → `#HipHop`、`R&B/Soul` → `#R&B` 等の別名も吸収）
       ③ 曲名・ファイル名のジャンル語（例: `100-126 Dembow - Luis R Transition　Brian Matrix` → `#Dembow`。`Latin House` は `House` / `Latin` より優先。単語の一部・紛らわしい短い語では反応しない）
       ④ 旧仕様（2026-12-21まで）で `comment` に入っていた元ジャンル（カンマ区切りの要素がジャンル名と完全に一致したときだけ）
       ⑤ 既存 grouping のタグ（`#EastCoast` / `#WestCoast` / `#South` / `#Midwest` → `#HipHop` 等）
       ⑥ アーティスト名のヒント `TRANSITION_ARTIST_GENRE_HINTS`（例: `Drake` → `Hip Hop` = `#HipHop`、`Dua Lipa` → `Main Stream` = `#Pop`。曲名にジャンル語が無い Transition の最後の補助。必要に応じて追記可）
       ・補完したときは解析ログに `Transition補完: #Dembow` のように表示する
       ・`resolve_genre()` も `transition` / `hip hop` のような大文字小文字・空白ゆれを許可ジャンルとして認識するようになった
   - 日本のアーティスト特別ルール（タイトルにジャンル指定がない場合）:
     ・子供向け（Kids）以外はすべて「J Rap」または「J-Pop」に分類
     ・日本語ヒップホップ／R&B／レゲエ →「J Rap」
       （日本語R&Bはグループ欄に `#Jap-R&B`、日本語レゲエは `#Jap-Reggae` を付与）
     ・上記以外の邦楽 →「J-Pop」（シティポップはグループ欄に `#CityPop` を付与）

4. グループ欄・ハッシュタグDB（hashtags_db.csv）
   - `hashtags_db.csv` を A〜Z 順で管理し、実行時に毎回参照して表記ゆれを防止
   - 新しいハッシュタグが生成された場合は、A〜Z 順を保ったまま `hashtags_db.csv` へ自動追記
   - GitHub 自動更新時も、Mac側で自動追加されたタグを消さずに統合（`merge_hashtags_db.py`）
   - 個別制約:
     ・`Hip Hop` ジャンル（2026-12-23〜 4大エリア化）: 必ず地域タグを1つ付与。米国は4大エリアの `#EastCoast`, `#WestCoast`, `#South`, `#Midwest` のみ、米国以外は `#Canada` / `#UK`（その他の国は明確に分かる場合のみ国名タグ1つ）。`#Philadelphia` / `#Philly` / `#Atlanta` / `#Chicago` などの都市名・州名タグは `grouping` にも `new_hashtags` にも作らない
       （割り当て例: NY / NJ / Philadelphia / Boston / DC / Baltimore / DMV / Virginia / Pennsylvania → `#EastCoast`、Atlanta / Houston / Miami / Memphis / New Orleans / Texas / Florida / Georgia / Louisiana / North Carolina → `#South`、Chicago / Detroit / St. Louis / Cleveland / Minneapolis / Ohio / Illinois / Michigan → `#Midwest`、LA / Compton / Long Beach / Bay Area / Oakland / San Francisco / San Diego / Seattle / California → `#WestCoast`）
       （プログラム側の安全策 `normalize_hiphop_region_tags()` が AI出力・既存タグ・キャッシュ済み結果の都市・州タグを4大エリアへ置換して重複を除去。`is_blocked_city_region_hashtag()` と `append_new_hashtags()` で都市・州タグの新規追加も防止）
     ・`Transition`: 元ジャンルをグループ欄に `#HipHop` のような `#` タグとして必ず付与（コメント欄には入れない・2026-12-22 仕様変更。`Main Stream` のときは `#Pop`）
     ・K-Pop の曲調（スタイル）タグ（2026-12-31〜）: `genre` が `K-Pop` の曲（および `Transition` で元ジャンルが `K-Pop` の曲）には、曲の音楽的な曲調・スタイルを表す #タグ を `grouping` に1つ入れる（例: `#HipHop`, `#Pop`, `#R&B`, `#EDM`, `#House`, `#Dance`, `#Trap`, `#Ballad`, `#Funk`, `#Afrobeats`, `#JerseyClub`, `#UKGarage`）。ポップ系は `#Pop`。`genre` が `K-Pop` のときは冗長な `#K-Pop` / `#KPop` タグを入れず、`Transition` で元ジャンルが `K-Pop` のときは元ジャンルタグ `#K-Pop` に加えて曲調タグを入れる（例: `#K-Pop, #HipHop`）。Hip Hop の地域タグ（`#EastCoast` 等）は K-Pop 曲には付けない。曲調が判断できない場合は無理に付けず空のまま（`#SNSTrend` / `#Christmas` などは併用可）。プログラム側の安全策 `normalize_kpop_style_tags()` が表記ゆれ（`#Hip-Hop` → `#HipHop`、`#MainStream` → `#Pop`、`#Rnb` → `#R&B` 等）の統一・重複除去・冗長な `#K-Pop` の除去・K-Pop 曲からの Hip Hop 地域タグ除去を行い、`#SNSTrend` / `#Christmas` 等の他のタグはそのまま残す
     ・ラテン6ジャンル `Dembow` / `Reggaeton` / `Salsa` / `Bachata` / `Merengue` / `Cumbia`（2026-12-29〜・同日「Transition 限定」に訂正）: **`Transition` ジャンルの曲限定**で、元ジャンルがこの6ジャンルのいずれかのときだけ、グループ欄の**先頭に `#Latin`** を入れる（ユーザー指定「Dembowは#Latin を最初に入れて」→「Reggaeton salsa bachata merengue cumbia も同じ仕様にしてね」→ ユーザー訂正「Transitionジャンルの曲限定で、原曲がこの６つのラテンジャンルに入るものは、#Latin をグループ欄に入れる、ということです」）。例: `100-126 Dembow - Luis R Transition　Brian Matrix` → `#Latin, #Dembow`、Reggaeton の Transition → `#Latin, #Reggaeton`。大文字小文字・空白・`#` 付き・アクセントの表記ゆれ（`reggaeton` / `reggaetón` 等）も同じ扱い。`#Latin` が無ければ先頭に追加、すでに後ろにある場合は先頭へ移動して重複を1つにまとめる（例: `#Party, #Latin` → `#Latin, #Party`、空 → `#Latin`）。Transition の Salsa では国タグやサブジャンルは `#Latin` の後ろに残す（例: `[COL🇨🇴], Romantica` → `#Latin, [COL🇨🇴], Romantica`）。`#LatinPop` / `#LatinHouse` / `#LatinTrap` は `#Latin` とみなさない。プログラム側の後処理 `ensure_latin_first()` が AI出力・既存タグ・キャッシュ済み結果のすべてに適用。**通常曲（`Transition` ではない `Dembow` / `Reggaeton` / `Salsa` / `Bachata` / `Merengue` / `Cumbia`）には `#Latin` を付けない・動かさない**（例: 通常の Salsa `[COL🇨🇴], Romantica` はそのまま）。6ジャンル以外の曲（`Latin House` / `Latin Trap` / `Guaracha` / `Hip Hop` / `House` 等）にも影響しない
     ・`#Sensual`: `Bachata` ジャンル専用（他ジャンルには付けない）
     ・`#Nu-Funk` / `#Soul`: ブラジルのバイレファンキ（`Funki` ジャンル）には適用しない
     ・`#Christmas`: 英語のクリスマスソング（英語で歌われる洋楽のクリスマス・ホリデー曲）には必ず付与
     ・`#LatinPop`（2026-12-21〜）: ラテンポップス・スペイン語圏のポップス／歌モノには必ず付与（`genre` には `Latin Pop` を使わず、`Main Stream` / `Dance` / `R & B` / `Reggaeton` 等の既存ラテンジャンルへ振り分けたうえで付ける。`World` には入れない）。ただし Salsa / Bachata / Merengue / Cumbia の曲には絶対に付けない（付いていたらプログラム側で除去）
     ・`#Navidad`: スペイン語のクリスマスソング（`Navidad` / `Villancico` などラテン・スペイン語圏のクリスマス曲）には必ず付与（`Latin Pop` は廃止したので使わない）
       （クリスマスタグは上の1〜3個の枠内で、Hip Hopの地域タグや `#Pop` などと併用可。例: `#Christmas, #Pop`。英語・スペイン語以外のクリスマス曲は通常ルールどおり）
     ・`#SNSTrend`（2026-12-21〜）: ピクルが毎朝配信するDJ向けトレンド曲専用。AIの判断では付けず、`pickle_trend_tracks.json`（配信曲リスト）との照合でプログラムが自動付与
       （新規タグ付けの `dj_tagger.py` と、既存ライブラリ用の `itunes_snstrend_tagger.py` の両方。既存のグループタグは残し、#SNSTrend を重複させない）
       （照合は `snstrend_match.py` に共通化。小文字・アクセント・feat./ft.・Remix/Edit/Radio Edit/Intro/Dirty/Clean の括弧・記号・スペースの表記ゆれを吸収した「曲名＋主アーティスト」で一致判定）

5. コメント欄（雰囲気絵文字・Riddim）
   - 既存のコメントを残したまま、厳格に精査して明確に当てはまる場合のみ雰囲気絵文字（🌱 🍑 ✂️ ☀️ ⛅️）を追記（無理に全曲へ付けない）
   - `Transition` ジャンルの元ジャンルは 2026-12-22 の仕様変更でコメント欄には入れなくなりました（グループ欄に `#HipHop` のような #タグとして付与。上の3・4参照）
   - `Dancehall` / `Reggae` の曲の Riddim 名は、AIの記憶では書かず、2段階目の Google 検索で確認できた場合のみ `Diwali Riddim` のように「〇〇 Riddim」で追記（確認できなければ書かない、`Riddim` の二重表記は自動整形）。検索で確定した Riddim は、既存コメント内の Riddim 表記と入れ替え（二重記載は残さない）

6. GitHub 自動アップデート
   - `2_run_tagger.command` / `3_tag_itunes_snstrend.command` / `4_sync_music_to_serato.command` / `5_find_missing_tracks.command` 起動時に `git pull --rebase --autostash` で最新版を自動取得（配信曲リスト `pickle_trend_tracks.json` もここで更新される）
   - 新規タグ付けは `dj_tagger.py`、既存ライブラリは `3_tag_itunes_snstrend.command`（`itunes_snstrend_tagger.py`）が担当。照合ロジックは `snstrend_match.py` に共通化
   - `gemini_api_key.txt` / `tag_log.csv` / `.dj_tagger_cache.json` 等は `.gitignore` で除外し、GitHub へは送信しない

7. 混雑(429/503)・タイムアウト対策と途中再開（2026-12-19〜）
   - レート制限(HTTP 429)を踏んだモデルは、実行中は「冷却中」として覚えておき、以降のバッチでは最初から別のモデルを使う
     ・以前は毎バッチ「5秒+10秒+15秒=30秒」待ってから別モデルへ切り替えていたため、300曲で約15分を無駄にしていた
     ・冷却は既定120秒（`--model-cooldown` で変更可）。冷却が明けると、また元のモデル（gemini-3.8-flash）から試す
   - 503/タイムアウト時は同じモデルで短い間隔(5秒→10秒)で再試行し、だめなら次のモデルへ切り替え
     ・1回のAPI読み取りタイムアウトは120秒（`--api-timeout` で変更可）
     ・全モデルが混雑/タイムアウトでだめだったときは、25秒待ってから全モデルをもう一度だけ試す（2パス目）
     ・それでも応答が返らない状態が続くときは、1回の解析で約4分、1バッチ（分割再試行込み）で約6分を上限に打ち切り、次のバッチへ進む
   - 8曲のバッチがそれでも失敗したときは、自動で半分に分けて再試行（8曲 → 4曲+4曲 → 2曲+2曲）
     ・2曲でもだめだった曲は「解析できなかった曲」としてスキップし、次のバッチへ進む（次回の実行で再挑戦）
     ・バッチが丸ごと解析できない状態が2回続いたときは、API全体が混雑しているとみなして残りは次回に回す
     ・実音再確認（Latin Trap）のバッチも同じように半分ずつ分割して再試行
   - 途中再開用の解析キャッシュ（`.dj_tagger_cache.json`・ツールと同じフォルダに自動保存）:
     ・1バッチ終わるごとに、曲ファイル名・サイズ・更新日時と解析結果を保存
     ・同じフォルダをもう一度実行すると、解析済みの曲は Gemini を呼ばずにキャッシュから再利用し、`[キャッシュから読込: 280曲]` のように表示して残りの曲だけ解析する
     ・曲ファイルの中身が変わったとき、解析ルール（プロンプト）・ハッシュタグDBの定義・アーティスト辞書・使用モデルが変わったときは、キャッシュを使わず最初から解析し直す
        （ハッシュタグDBは、実行中に新しいタグが自動追加されるだけなら今までのキャッシュをそのまま使える）
     ・タグの本番反映後も、解析済みの曲はキャッシュから再利用できる（途中まで反映したあと、残りの曲だけ再実行できる）
     ・キャッシュを使わず解析し直したい場合は `--no-cache` を付けて実行するか、`.dj_tagger_cache.json` を削除する
     ・キャッシュは `.gitignore` で除外しており、GitHubには送信されない
   - Ctrl+C などで中断したときも、ここまでの解析結果はキャッシュに保存済み。もう一度実行すれば続きから再開する

7-3. ミュージック（iTunes）ライブラリ照合の高速化とタイムアウト修正（2026-12-21〜・itunes_snstrend_tagger.py / 3_tag_itunes_snstrend.command）
   - これまでは全曲（14,000曲以上）をまとめて読み出そうとして、ミュージックのAppleScriptタイムアウト（既定120秒）や1曲ずつの読み出しタイムアウトで失敗していた
   - 配信曲リスト（pickle_trend_tracks.json）の曲名から検索キーワードを作り（括弧書き・feat./Remix等を除外、アクセントやアポストロフィの表記違いも併用）、`whose name contains ...` でミュージック側に候補曲だけを検索させる方式に変更（10キーワードずつバッチ実行・曲は persistent ID で重複除去）
   - バッチ検索が失敗・タイムアウトしたときは1キーワードずつ検索し直し、1つの変なキーワードで全体が止まらないようにした（オートメーション許可エラー -1743 はすぐに案内を表示）
   - AppleScript内のタイムアウトを指定（検索 300秒・読み書き/全曲フォールバック 600秒）
   - `3_tag_itunes_snstrend.command` の終了コード表示を修正（変数名を `EXIT_CODE` にして `printf` で表示、実際の終了コードがそのまま出る）

7-4. Latin Pop ジャンル廃止 → #LatinPop タグ化（2026-12-21〜）
   - `ALLOWED_GENRES` から `Latin Pop` を削除し、`genre` には使わないようにした
   - これまで `Latin Pop` に分類していた曲は、曲調に合わせて他の許可ジャンル（`Main Stream` / `Dance` / `R & B` / `Reggaeton` / `Latin Afro` / `Latin House` / `Bachata` / `Salsa` 等）へ振り分け、グループ欄に `#LatinPop` を必ず付与するよう AI へのプロンプト（genre と grouping のルール、クリスマス曲の例）を更新（当初は `World` も含んでいたが、7-6 で `World` は対象外に変更）
   - AIが誤って `genre` に `Latin Pop` を返したときの安全策として、`resolve_genre()` で `Main Stream` に振り替え（7-6 で `World` から変更）、`ensure_latinpop_tag()` でグループ欄に `#LatinPop` を自動追記（`#latinpop` 等の表記ゆれは `#LatinPop` に統一・重複追記なし。元ファイルの genre が `Latin Pop` だった場合も同じ）
   - `hashtags_db.csv` に `#LatinPop` を追加し、`#Navidad` / `#SNSTrend` の例ジャンルから `Latin Pop` を除去
   - プロンプト変更により解析キャッシュ（`.dj_tagger_cache.json`）は自動で無効になり、初回実行時は全曲解析し直しになる

7-5. Salsa / Bachata / Merengue / Cumbia 判定の優先ルール強化（2026-12-21〜）
   - Marc Anthony「Palabras Del Alma」が Latin Pop（#LatinPop）に分類されたとのユーザー指摘を受け、プロンプトの `2. genre` と `#LatinPop` ルールに「Salsa / Bachata / Merengue / Cumbia 優先ルール（絶対）」を追加
   - ラテン界のポップス的知名度があるアーティスト（Marc Anthony, Gilberto Santa Rosa, Victor Manuelle, Romeo Santos, Aventura, Juan Luis Guerra, Elvis Crespo 等）でも、曲調が Salsa（クラベ・ピアノのモントゥーノ・コンガ／ティンバレス／ホーンセクション）／ Bachata（レキントギター＋ボンゴ／グイラ）／ Merengue ／ Cumbia なら、`#LatinPop` や `World` / `Main Stream` に逃げず必ず `Salsa` / `Bachata` / `Merengue` / `Cumbia` を選ぶよう明記
   - `#LatinPop` は純粋なラテン・ポップス／バラード／クロスオーバー曲のみに使い、Salsa / Bachata / Merengue / Cumbia には付けないよう明記（Salsa の国タグ＋サブジャンルのルールは従来どおり）
   - プログラム側の安全策として `is_latin_pop_excluded_genre()` / `strip_latinpop_tag()` を追加：`genre` が Salsa / Bachata / Merengue / Cumbia の場合は、AIが付けた `#LatinPop` や既存グループ欄に残っていた `#LatinPop` を自動的に除去（実音再確認でジャンルが変わった場合も同様）
   - `hashtags_db.csv` の `#LatinPop` 説明に「Salsa / Bachata / Merengue / Cumbia には付けない」を追記
   - プロンプト変更により解析キャッシュ（`.dj_tagger_cache.json`）は自動で無効になり、初回実行時は全曲解析し直しになる

7-6. World ジャンル条件の厳格化（2026-12-21〜）
   - ユーザー要望「ラテンの曲は World には基本的に入れないで。必ずどれか既存のラテンジャンルに入れて。スペイン語・英語・日本語以外の決まったジャンルがない曲は World を使うことも可能にして」に基づきルールを変更
   - プロンプトの `2. genre` に「World ジャンルのルール」を追加：ラテン・スペイン語の曲は基本的に `World` には絶対に入れず、必ず既存のラテンジャンル（`Salsa` / `Bachata` / `Merengue` / `Cumbia` / `Chacha` / `Reggaeton` / `Dembow` / `Latin Trap` / `Spanish Rap` / `Spanish Reggae` / `Latin House` / `Latin Afro` / `Guaracha` / `Moombahton` 等）またはポップ／ダンス調なら `Main Stream` / `Dance` / `R & B` に分類。`World` はスペイン語・英語・日本語以外の言語・地域の楽曲で、他の許可ジャンル（`K-Pop` / `French` / `Afrobeats` / `Funki` / `Reggae` / `Dancehall` / `Soca` 等）に明確な受け皿がない場合のみ使用
   - Latin Pop 廃止ルール・`#LatinPop` 必須ルール・クリスマス曲の例から `World` を除去（`Latin Pop` のポップス、スペイン語のクリスマス曲も `World` を使わない）
   - `LATIN_POP_FALLBACK_GENRE` を `World` → `Main Stream` に変更（AIが誤って `Latin Pop` を返した場合や元ファイルの genre が `Latin Pop` だった場合の振り替え先）
   - `hashtags_db.csv` の `#LatinPop` / `#Navidad` の例ジャンルから `World` を除去
   - プロンプト変更により解析キャッシュ（`.dj_tagger_cache.json`）は自動で無効になり、初回実行時は全曲解析し直しになる

7-7. ミュージック→Serato タグ同期（2026-12-21〜・music_to_serato_sync.py / 4_sync_music_to_serato.command）
   - ミュージック(iTunes)で Grouping / Comment を変更しても Serato DJ Pro に反映されない問題（MP3 の GRP1・言語違いの COMM・ID3v2.4 と、Serato が読む TIT1 / COMM(lang='eng', desc='') / TCON（ID3v2.3）の不一致）を解消する同期ツールを追加
   - 対象曲: ミュージックで選択中の曲（`selection`）。未選択なら直近 `--hours` 時間（既定24）以内に更新された曲（`modification date` が新しい曲）を AppleScript（タイムアウト300秒）で読み出す
   - 読み出す項目: persistent ID / 曲名 / アーティスト / Genre / Grouping / Comment / POSIX path（1曲ずつ try で安全に読み出し、ローカルファイルがないクラウド曲はスキップして件数を表示）
   - ファイル側（mutagen）:
     ・MP3 / AIFF: `TIT1`（Grouping・UTF-16）と `GRP1`（同じ値に揃える）・`COMM(lang='eng', desc='')`・`TCON` を ID3v2.3 で書き込み。言語違い・説明違いの COMM は整理して消す。空にした項目は該当タグを削除
     ・M4A / AAC: `©grp` / `©cmt` / `©gen` を更新（空なら削除）
     ・すでに Serato 向けタグと一致している曲は書き込み不要としてスキップ（ID3v2.4 や不要な COMM が残っている曲は書き換えて整える）
     ・WAV など対応していない形式・見つからないファイル・読み込めないファイルは理由を表示してスキップ
   - 書き込み前に番号付き一覧（Artist - Title、Genre / Group / Comment の書き込む値と現在の値）を表示し、`y` / スキップ番号 / `n` の確認（confirm_prompt 共通・30分タイムアウト・`--confirm-timeout`・`--dry-run` 対応）を経てから書き込む
   - 完了後に「Seratoで対象の曲を選んで 右クリック → Re-scan File Information（またはSeratoを再起動）」の案内を表示
   - `4_sync_music_to_serato.command` を追加（最新版の自動取得・hashtags_db.csv の引き継ぎ・python3 確認・Enterキーで閉じる）。ユニットテスト30件追加（計159件）

7-8. リンク切れ曲の自動ピックアップ（2026-12-21〜・find_missing_tracks.py / 5_find_missing_tracks.command）
   - ミュージック(iTunes)のライブラリ全曲からリンク切れの曲（!マークの曲・ファイルが見つからない曲）を探して、専用プレイリスト「⚠️ リンク切れチェック」にまとめるツールを追加（曲の削除はしない）
   - タイムアウト対策として、全曲を1曲ずつ繰り返さず、`count of tracks of library playlist 1`（タイムアウト120秒）で曲数を取り、500曲ずつのチャンク（`tracks i thru j of library playlist 1`・タイムアウト300秒）で persistent ID / 曲名 / アーティスト / location を一括取得し、`スキャン中... [500/14326]` のように進捗を表示
   - チャンクが失敗・タイムアウトしたときは50曲ずつ → だめなら1曲ずつ（try ... end try 付きの安全な読み出し）に自動でフォールバックし、1曲の変な曲・クラウド曲で全体が止まらないようにした（オートメーション許可エラー -1743 はすぐに案内を表示）
   - リンク切れの判定:
     ・[場所なし/クラウド]: location が missing value（Musicに保存先の場所情報がない曲。Apple Musicのストリーミング曲など、もともとファイルがない曲も含む）
     ・[ファイル実体なし]: location はあるが `os.path.exists` でファイルが見つからない曲（Musicで「!」が付く前の隠れリンク切れも検出）
     ・状態ごとの曲数と先頭30曲のプレビュー（`Artist - Title [状態]`・ファイル実体なしは保存先パスも表示）を表示
   - `y` + Enter の確認後（confirm_prompt 共通・30分タイムアウト・`--confirm-timeout`・`--dry-run` 対応）に、ミュージックのプレイリスト「⚠️ リンク切れチェック」を毎回作り直して（同じ名前のプレイリストを削除→新規作成。曲のファイルやライブラリの曲は削除しない）から、persistent ID でバッチ（50曲ずつ）に分けて曲を追加
   - 完了後に「ミュージックアプリのプレイリスト「⚠️ リンク切れチェック」にまとめました！中身を確認して、消してよい曲は全選択（Command + A）→ Option + Delete で削除できます。」と案内
   - `5_find_missing_tracks.command` を追加（最新版の自動取得・hashtags_db.csv の引き継ぎ・python3 確認・終了コード表示・Enterキーで閉じる）。ユニットテスト62件追加（計221件）

7-9. Salsa アーティストの国タグ補正（Orquesta Salas → [COL🇨🇴]）（2026-12-22〜）
   - ユーザー報告「Orquesta Salas はペルーじゃなくてコロンビア」を受け、Salsa の国タグ誤判定（`[PER🇵🇪]` → `[COL🇨🇴]`）を修正
   - プロンプトの Salsa 国タグ説明に「Orquesta Salas はペルー [PER🇵🇪] ではなくコロンビア [COL🇨🇴] 出身です」の注意書きを追加
   - プログラム側の安全策として `SALSA_ARTIST_COUNTRY_OVERRIDES`（正規化アーティスト名 → 国タグ）と `find_salsa_country_override()` / `apply_salsa_country_override()` を追加。Orquesta Salas を含む曲（`Orquesta Salas & Super Dengue` や `Orquesta Salas feat. ...` の共演表記も語単位で一致）は、AIの出力・元ファイルの既存タグ・キャッシュ済みの誤結果のいずれでも、誤った国タグを除去して `[COL🇨🇴]` 1つに統一（`Dura` / `Romantica` / `#SNSTrend` などのサブジャンル・タグや `#LatinPop` の処理はそのまま保持・重複なし）
   - 登録外のアーティスト（実際のペルー人 Salsa アーティスト等）は従来どおり `[PER🇵🇪]` のまま
   - プロンプト変更により解析キャッシュ（`.dj_tagger_cache.json`）は自動で無効になり、初回実行時は全曲解析し直しになる
   - ユニットテスト10件追加（計231件）

7-10. House 判定の厳格化（JYT「Which One」を House にしない）（2026-12-22〜）
   - ユーザー報告「JYTもHouseじゃない。これはどう考えてもR&BかMain Streamだね」を受け、House の過剰判定を修正
   - プロンプトの genre ルールに「House / Latin House の厳格ルール（必須）」を追加：`House` / `Latin House` は明確な four-on-the-floor のハウスビート（目安 BPM 118〜132）がある曲、または曲名・ファイル名に `(House Edit)` / `(House Remix)` が明記されている曲にのみ使用。R&B グルーヴのポップス・ボーイバンド系ポップ（目安 BPM 90〜110、例: JYT「Which One」）は `House` にしない（`R & B`（ポップ寄りなら `#Pop`）または `Main Stream`）
   - プログラム側の安全策として `is_house_genre()` / `is_jyt_which_one()` / `has_house_remix_marker()` / `apply_house_genre_guard()` を追加。アーティストが `JYT`（正規化一致、`J.Y.T.` や `feat.` 付きも可）で曲名・ファイル名に `Which One` を含み、かつ House Remix / House Edit / Club Mix / Tech House / Afro House などの明示的な表記がない場合は、AI出力・元ファイルの genre・キャッシュ済み結果のいずれでも `House` / `Latin House` → `R & B` に上書きする（実際の `(House Remix)` や他アーティストの House 曲はそのまま）
   - プロンプト変更により解析キャッシュ（`.dj_tagger_cache.json`）は自動で無効になり、初回実行時は全曲解析し直しになる
   - ユニットテスト9件追加（計240件）

7-11. EDM 判定の厳格化と Transition 仕様変更（2026-12-22〜）
   - フィードバック①「Kanye West『Father Stretch My Hands, Pt. 1 - Lincoln Baio Remix (Dirty)』が EDM と判断されているけど、これは絶対 Hip Hop」を受けて、EDM の過剰判定を修正
     ・プロンプトの genre ルールに「`EDM` の厳格ルール（必須）」を追加：`EDM` は本物のエレクトロニック・ダンス・ミュージック（Big Room / Festival EDM / Dubstep / Future Bass / Progressive House 等）か、曲名・ファイル名に `(EDM Remix)` と明記されている曲にのみ使用。Hip Hop / R & B 曲の DJ リミックス・エディット（例: Kanye West「Father Stretch My Hands, Pt. 1 - Lincoln Baio Remix」や、元のグルーヴが Hip Hop / R & B の DJ Intro / Club Remix 等）は、ダンス向けのリミックスであっても `EDM` に分類せず、土台のジャンル（`Hip Hop` / `R & B`）を選ぶ
     ・プログラム側の安全策として `is_edm_genre()` / `is_kanye_father_stretch()` / `has_edm_remix_marker()` / `apply_edm_genre_guard()` / `has_hiphop_region_tag()` / `ensure_kanye_midwest_tag()` を追加：アーティストが `Kanye West`（`Ye` 含む、feat./& 付きも可）で曲名・ファイル名に `Father Stretch My Hands` を含み、`(EDM Remix)` / `Dubstep` / `Future Bass` 等の明示表記がなく `EDM` と判定された場合は `Hip Hop` に上書きし、`grouping` に Hip Hop 地域タグが無ければ `#Midwest` を追記（AI出力・元ファイルの genre・キャッシュ済み結果のいずれでも補正。明示表記がある曲や他アーティストの EDM 曲はそのまま）
   - フィードバック②「Transition のトラックについて、申し訳ないけど仕様変更です。コメントにジャンルを入れるのではなく、グループにジャンル（#HipHop etc）を入れるように変更してください」を受けて、Transition の元ジャンルの出力先を変更
     ・プロンプト（Transition ジャンルの特別ルール・grouping の必須ルール・comment ルール）を更新：`Transition` の元ジャンル（`transition_genre`）は `comment` に入れず、`grouping` に `#` タグとして入れる（例: `Hip Hop` -> `#HipHop`, `R & B` -> `#R&B`, `Reggaeton` -> `#Reggaeton`, `Latin` -> `#Latin`, `House` -> `#House`, `Dancehall` -> `#Dancehall`。`Main Stream` は 7-12 の変更で `#Pop`）
     ・`format_transition_genre_tag()` を追加（Python 3.9 互換）：前後の空白を除去し、空なら `""`、ジャンル名内の空白を詰めて `#` を1つだけ付ける（`Hip Hop` -> `#HipHop`, `R & B` -> `#R&B`, `J Rap` -> `#JRap`, `Latin House` -> `#LatinHouse`, `J-Pop` -> `#J-Pop`, `K-Pop` -> `#K-Pop`, `Reggaeton` -> `#Reggaeton`。AIがすでに `#` を付けていても二重にしない）
     ・`main()` の post-processing で、`new_genre == "Transition"` かつ `trans_genre` が空でないときは `ai_comment` / `merged_comment` に追加せず、`format_transition_genre_tag()` で整形したタグを `merge_comma_tags(merged_group, trans_tag)` で `grouping` に追記（既存タグを残し、重複なし）
   - ユニットテスト15件追加（`tests/test_edm_and_transition_grouping.py`・計255件）。プロンプト変更により解析キャッシュ（`.dj_tagger_cache.json`）は自動で無効になり、初回実行時は全曲解析し直しになる

7-12. Transition で Main Stream のときは `#Pop` を付ける（2026-12-22〜）
   - ユーザー要望「TransitionでMain Streamの時は #Pop を使う様にして欲しい」に基づき、Transition の元ジャンルが `Main Stream` の場合のタグを `#MainStream` から `#Pop` に変更
   - `format_transition_genre_tag()` を更新：`Main Stream` / `MainStream` / `#MainStream`（大文字小文字・空白の違いを問わない）のときは `#Pop` を返す（`Hip Hop` -> `#HipHop` など他の元ジャンルは従来どおり）
   - プログラム側の安全策として `is_mainstream_name()` / `strip_mainstream_tag()` を追加：Transition で元ジャンルが Main Stream のとき、既存のグループ欄に `#MainStream`（表記ゆれ含む）が残っていても取り除いてから `#Pop` を追記する（`#Pop` がすでに付いていれば重複させない）
   - プロンプト（Transition ジャンルの特別ルール・grouping の必須ルール・comment ルール）の例を `Main Stream` -> `#Pop` に更新し、「`#MainStream` ではなく `#Pop` を付ける」旨を明記
   - `README` の Transition ルールを更新、`tests/test_edm_and_transition_grouping.py` の期待値を `#Pop` に更新し、ユニットテスト4件追加（計259件）
   - プロンプト変更により解析キャッシュ（`.dj_tagger_cache.json`）は自動で無効になり、初回実行時は全曲解析し直しになる

7-13. Hip Hop 地域タグの4大エリア化（2026-12-23〜）
   - ユーザー要望「Auto Taggerなんだけど、#Philadelphia までは細かく書かなくていいかな。。４大エリアくらいでいいよ！」に基づき、米国 Hip Hop の地域タグを `#EastCoast` / `#WestCoast` / `#South` / `#Midwest` の4大エリアに統一
   - プロンプトの `Hip Hop ジャンルの必須ルール` を更新：米国は4大エリアのみ（米国以外は `#Canada` / `#UK`）、`#Atlanta` を選択肢から削除し、都市名・州名レベルのタグ（`#Philadelphia`, `#Philly`, `#Atlanta`, `#Chicago`, `#Detroit`, `#Houston`, `#Miami`, `#Memphis`, `#NewOrleans`, `#NewYork`, `#NYC`, `#LA`, `#BayArea`, `#DMV`, `#Texas`, `#California` 等）を `grouping` にも `new_hashtags` にも作らないよう明記。4大エリアの割り当て例も追加
   - プログラム側の安全策として `HIPHOP_US_REGION_TAG_MAP` / `normalize_hiphop_region_tags()` / `is_blocked_city_region_hashtag()` を追加：AI出力・元ファイルの既存タグ・キャッシュ済み結果の都市・州タグを対応する4大エリアへ置き換え、重複をまとめる（`#Philadelphia, #EastCoast, #Pop` → `#EastCoast, #Pop`。`#Canada` / `#UK` / `#Pop` / `#Drill` / `#SNSTrend` / `#Christmas` / `#Navidad` などはそのまま残す）
   - `HIPHOP_REGION_TAGS` から `#atlanta` を削除。`hashtags_db.csv` から `#Atlanta` の行を削除し、`#EastCoast` / `#WestCoast` / `#South` / `#Midwest` の説明に統合する主要都市を追記
   - `new_hashtags` に含まれる都市・州タグは `append_new_hashtags()` でも除外し、`hashtags_db.csv` に追加されないようにした
   - `tests/test_hiphop_region_normalization.py` を追加。プロンプト変更により解析キャッシュ（`.dj_tagger_cache.json`）は自動で無効になり、初回実行時は全曲解析し直しになる

7-14. Transition の元ジャンル補完（grouping に必ずグループが入るように）（2026-12-29〜）
   - ユーザー報告「ありがとう！あと、Transitionにグループが入ってない」を受けて修正。例: `100-126 Dembow - Luis R Transition　Brian Matrix` / `100-130 Hoe Phase - Tall Boys Transition (Dirty)　Drake` / `85-105 2 Hard 4 The Radio - DJcity Transition (Dirty)　Drake` / `100-124 Don't Start Now - Tall Boys Transition　Dua Lipa`
   - 原因: `new_genre == "Transition"` のとき、Gemini の `transition_genre` が空（出力漏れ・旧キャッシュにキーが無い等）だと `grouping` に何も入らなかった（`format_transition_genre_tag` / `strip_mainstream_tag` / `merge_comma_tags` / `write_audio_meta` にグループを消すバグは無し）。プロンプトは変更していないので解析キャッシュは無効にならない
   - `infer_transition_genre()` を追加（Python 3.9 互換）：① `transition_genre` → ② 元ファイルの genre → ③ 曲名・ファイル名のジャンル語 → ④ 旧 comment → ⑤ 既存 grouping のタグ → ⑥ アーティスト名のヒント、の優先順で元ジャンル名を決める
   - `TRANSITION_GENRE_KEYWORDS`（`Dembow`, `Reggaeton`, `Hip Hop`, `R & B`, `Latin House`, `Latin Trap`, `Latin Afro`, `House`, `Dancehall`, `Reggae`, `Afrobeats`, `Guaracha`, `Moombahton`, `Salsa`, `Bachata`, `Merengue`, `Cumbia`, `Soca`, `EDM`, `Main Stream` 等。一致した文字列が一番長いものを優先し、単語境界つき）。`TRANSITION_GENRE_ALIASES`（`Pop` → `Main Stream`、`Hip-Hop/Rap` → `Hip Hop`、`R&B/Soul` → `R & B` 等）、`TRANSITION_GROUPING_TAG_GENRES`（`#EastCoast` 等 → `Hip Hop`）、`TRANSITION_ARTIST_GENRE_HINTS`（`Drake` → `Hip Hop`、`Dua Lipa` → `Main Stream` 等の有名アーティストのヒント）を追加
   - `main()` で Transition のときは常に `infer_transition_genre()` を通し、補完できたときは `Transition補完: #Dembow` のようにログ表示。`Main Stream` のときは `#MainStream` を残さず `#Pop`。`#Transition` は絶対に付けない。Transition 以外の曲には影響しない
   - `resolve_genre()` は `transition` / `hip hop` のような大文字小文字・空白・ハイフン・全角ゆれも許可ジャンルとして認識するように（`Pop` 等の別名は従来どおり許可リストにないものとして扱う）
   - `tests/test_transition_grouping.py` を追加（39件・計339件）

7-15. Dembow は `#Latin` を最初に入れる（2026-12-29〜）
   - ユーザー指定「Dembowは#Latin を最初に入れて」に基づき、Dembow の曲のグループ欄の先頭に `#Latin` を必ず置くようにした
   - 対象: `genre` が `Dembow` の曲、および `genre` が `Transition` で元ジャンル（`infer_transition_genre()` の結果、またはすでに grouping にある `#Dembow` タグ）が `Dembow` の曲。Transition の例: `100-126 Dembow - Luis R Transition　Brian Matrix` → `#Latin, #Dembow`
   - `ensure_latin_first_for_dembow(grouping, genre, trans_genre="")` を追加（Python 3.9 互換・`ensure_latin_first_for_dembow` は `is_dembow_track()` / `is_dembow_genre()` / `is_latin_tag()` / `has_dembow_tag()` を使用）: `#Latin` が無ければ先頭に追加、すでに後ろにある（`#latin` などの表記ゆれも含む）なら先頭へ移動して1つにまとめる。`#Latin` 以外のタグの順序は変えず、重複はまとめる。`#LatinPop` / `#LatinHouse` / `#LatinTrap` は `#Latin` とはみなさない
   - 例: 通常の Dembow で grouping が空 → `#Latin`、`#Party, #Latin` → `#Latin, #Party`、`#Club` → `#Latin, #Club`。Transition の元ジャンルが Hip Hop / Main Stream / Latin の曲や、Dembow 以外のジャンルには影響しない（この時点では Dembow のみ対象。2026-12-29 の 7-16 で Reggaeton / Salsa / Bachata / Merengue / Cumbia にも同じ仕様を拡張）
   - `main()` の grouping 後処理（`normalize_hiphop_region_tags()` の直後）で呼び出し、実音再確認・`#SNSTrend` 自動追記のあとの最終確認ループでも再度適用して先頭を保つ。プロンプトは変更していないため `prompt_rules_hash` は変わらず、解析キャッシュは無効にならない（キャッシュ済みの旧結果も即座に直る）
   - `tests/test_transition_grouping.py` に `DembowLatinFirstTests` を追加（12件・計351件）

7-16. ラテン6ジャンル（Dembow / Reggaeton / Salsa / Bachata / Merengue / Cumbia）に `#Latin` 先頭ルールを拡張（2026-12-29〜）
   - ユーザー指定「Reggaeton salsa bachata merengue cumbia も同じ仕様にしてね」を受けて、7-15 の Dembow 専用ルールを6ジャンル共通に一般化
   - 対象: `genre` が `Dembow` / `Reggaeton` / `Salsa` / `Bachata` / `Merengue` / `Cumbia` の曲、および `genre` が `Transition` で元ジャンル（`infer_transition_genre()` の結果、またはすでに grouping にある `#Dembow` / `#Reggaeton` / `#Salsa` / `#Bachata` / `#Merengue` / `#Cumbia` タグ）がそのいずれかの曲。大文字小文字・空白・`#` 付き・アクセント（`reggaetón` 等）の表記ゆれを吸収
   - `ensure_latin_first(grouping, genre, trans_genre="")` を追加（Python 3.9 互換）。`LATIN_FIRST_GENRES` / `is_latin_first_genre()` / `has_latin_first_genre_tag()` / `is_latin_first_track()` を使用。旧名 `ensure_latin_first_for_dembow()` は互換ラッパーとして残した
   - 動作: `#Latin` が無ければ先頭に追加、後ろにあれば先頭へ移動して1つにまとめる。`#Latin` 以外のタグ（Salsa の国タグ `[COL🇨🇴]` / `[PR🇵🇷]` やサブジャンル `Dura` / `Romantica` 等）は順序を変えず `#Latin` の後ろに残す（例: Salsa の `[COL🇨🇴], Romantica` → `#Latin, [COL🇨🇴], Romantica`、Orquesta Salas の国タグ補正後も `#Latin, [COL🇨🇴], Romantica`）。`#LatinPop` / `#LatinHouse` / `#LatinTrap` は `#Latin` とみなさない
   - 既存ルールはそのまま: Salsa / Bachata / Merengue / Cumbia の `#LatinPop` 除去、Salsa アーティストの国タグ補正（`apply_salsa_country_override()`）、`#SNSTrend` 自動追記、Latin Trap の実音再確認。`ensure_latin_first()` はそれらの後（`normalize_hiphop_region_tags()` の直後）と実音再確認後、さらに最終確認ループ（`#SNSTrend` 追記後）でも再適用して先頭を保つ
   - 対象外のジャンル（`Hip Hop` / `House` / `R & B` / `EDM` / `Main Stream` / `Latin House` / `Latin Trap` / `Latin Afro` / `Guaracha` / `Moombahton` / `Chacha` / `Soca` / `World` / `Reggae` / `Dancehall` 等、および元ジャンルが `Latin` の Transition）には一切影響しない
   - プロンプトは変更していないため `prompt_rules_hash` は変わらず、解析キャッシュは無効にならない（キャッシュ済みの旧結果も即座に直る）
   - `tests/test_transition_grouping.py` に `LatinSixGenresFirstTests` を追加し、既存テストのうち Reggaeton / Salsa の旧期待値（`#Latin` なし）を新仕様に更新（17件追加・計368件、Python 3.9 構文チェック含む）

7-17. `#Latin` 先頭ルールを Transition 限定に訂正（2026-12-29〜）
   - ユーザー訂正「あとこれ、ちょっと違います。Transitionジャンルの曲限定で、原曲がこの６つのラテンジャンルに入るものは、#Latin をグループ欄に入れる、ということです」を受けて、7-15 / 7-16 のルールを修正
   - `is_latin_first_track(genre, trans_genre="", grouping="")` は `genre` が `Transition` のときだけ判定するように変更（`Transition` で、元ジャンル `trans_genre` または grouping の `#Dembow` / `#Reggaeton` / `#Salsa` / `#Bachata` / `#Merengue` / `#Cumbia` タグが6ジャンルのいずれかなら対象）。`ensure_latin_first()` も同じ判定を使う
   - 通常曲（`genre` が `Dembow` / `Reggaeton` / `Salsa` / `Bachata` / `Merengue` / `Cumbia` そのもの）は `#Latin` を先頭に追加・移動しない（通常の Salsa の国タグ補正は従来どおり `[COL🇨🇴], Romantica` のままで `#Latin` は付かない）
   - `Transition` で元ジャンルが6ジャンルの曲（例: `100-126 Dembow - Luis R Transition　Brian Matrix` → `#Latin, #Dembow`、`#Latin, #Reggaeton`）は従来どおり `#Latin` が先頭
   - プロンプトは未変更のため `prompt_rules_hash` は変わらず、解析キャッシュは無効にならない
   - `tests/test_transition_grouping.py`（`DembowLatinFirstTests` / `LatinSixGenresFirstTests`）・`tests/test_salsa_country_override.py`・`tests/test_dj_tagger.py` の期待値を通常曲用に更新（計365件、Python 3.9 構文チェック含む）

7-18. iTunes 年補完のノイズ除去・アーティスト検索強化（2026-12-29〜）
   - ユーザーのスクリーンショットで年が空欄になっていた実曲11曲（`I Run (DJcity Intro)` / `CHAMPION - DJ Bizzon Champion Acap Intro (Dirty)` / `Back And Forth (Dirty)` / `Vagabundo, Borracho y Loco` / `Las Solteras - DJ Tek One & DJ-X Remix` / `Monalisa Remix - GUALTIERO Remix` / `Nobody Can Know Me Like You Do (DJcity Intro)` / `jaana (DJcity Intro - Dirty)` / `DESATAAA (Dirty)` / `Punto G - DJ Blayox Club Edit (Dirty)` / `La Colegiala - Lincoln Baio Estoy De Tu Parte Bootleg`）をライブの iTunes Search API で確認し、取れない原因を修正
   - 主な修正: `_strip_itunes_title_noise()` を追加し、DJcity特有の括弧ノイズ（`(DJcity Intro)` / `(DJcity Intro - Dirty)` / `(Dirty)` など）と、ダッシュ以降が DJ エディット語で終わる末尾（Acap Intro / Remix / Club Edit / Bootleg / Transition / Mashup / Flip / Rework / Cut / VIP / Extended / Intro）と、末尾の単語 `Remix` を曲名の検索語・一致判定から除去。`Monalisa Remix - GUALTIERO Remix` → `Monalisa`
   - `_itunes_query_variants()` を追加（Python 3.9 互換）: 1回目は feat. 以降を除いたアーティスト + 素の曲名、見つからなければ共演者を先頭1人に絞った検索語（`_ITUNES_ARTIST_PRIMARY_RE`・末尾のピリオド除去 `_strip_trailing_artist_punct()`）も試す。共演者・DJ表記がない曲は従来どおり US・JP の2回だけ（追加検索しない）
   - `_find_itunes_year_in_results()` は共演者全員が候補のアーティスト欄に含まれる候補（`_itunes_input_artist_pieces()` で全員一致を判定）を優先し、そういう候補があればそちらから一番古い年を採用。無ければ一部一致の候補の一番古い年（従来どおり）。カラオケ・トリビュート・カバー・別アーティストの拒否は従来どおり
   - ライブ検証（2026-12-29・US/JPストア）: 11曲中8曲が取得（2025 / 2026 / 1996 / 2012 / 2022 / 2026 / 2026 / 2022）。残る3曲は iTunes Search API の検索結果自体が 0 件だった（`CHAMPION` Jumbee と `DESATAAA` Ovy On The Drums 等は Apple Music には存在するが search の索引に入っておらず、`La Colegiala` Salsaloca De Cuba は US・JP の search で0件。正式表記 `Salsaloco de Cuba La Colegiala` でも0件）。誤一致を増やさないため、これらは空欄のままとする
   - `tests/test_year_lookup.py` に `ItunesYearLookupScreenshotTests`（モックHTTP）を追加（18件追加・計383件、Python 3.9 構文チェック含む）

7-19. K-Pop ジャンル対応と曲調（スタイル）タグ（2026-12-31〜）
   - ユーザー依頼「Auto Tagger について、KPopの歌は、K-Popのジャンルになるようにして。可能であれば、曲調（#HipHop #Pop など）をグループにつけて」に基づき対応
   - プロンプトの genre ルールに「K-Pop ジャンルのルール（必須）」を追加：韓国のポップグループ・ソロアーティストの曲（例: BTS, BLACKPINK, NewJeans, Stray Kids, TWICE, aespa, SEVENTEEN, LE SSERAFIM, IVE, (G)I-DLE, NCT, Red Velvet, ITZY, ATEEZ, ENHYPEN, TXT, Jungkook, Jennie, Lisa, Rosé 等）は、英語歌詞・英語版リリース・世界的ヒット曲でも必ず `genre` を `K-Pop` にし、`Main Stream` / `World` / `Hip Hop` / `R & B` / `Dance` 等には分類しない。`Transition` の曲は `genre: Transition` のまま `transition_genre` に `K-Pop` を入れる
   - プロンプトの grouping ルールに「K-Pop の曲調（スタイル）タグ」を追加：`genre` が `K-Pop` の曲（および Transition で元ジャンルが `K-Pop` の曲）は、曲調タグ（`#HipHop`, `#Pop`, `#R&B`, `#EDM`, `#House`, `#Dance`, `#Trap`, `#Ballad`, `#Funk`, `#Afrobeats`, `#JerseyClub`, `#UKGarage` 等）を `grouping` に1つ入れる。`genre` が `K-Pop` のときは `#K-Pop` / `#KPop` タグを入れず、Transition で元ジャンルが `K-Pop` のときは `#K-Pop` に加えて曲調タグを入れる（例: `#K-Pop, #HipHop`）。Hip Hop の地域タグ（`#EastCoast` 等）は K-Pop 曲には付けない。判断できないときは無理に付けず空のまま（`#SNSTrend` / `#Christmas` 等とは併用可）
   - genre 正規化: `is_kpop_genre()` を追加し、`KPop` / `Kpop` / `KPOP` / `K-POP` / `k-pop` / `Korean Pop` / `Korean` / 全角表記などの表記ゆれを `_canonical_allowed_genre()` 経由で `K-Pop` に統一。`TRANSITION_GENRE_ALIASES`（`koreanpop` / `korean` → `K-Pop`）、`TRANSITION_GENRE_KEYWORDS`（`(?:k|korean)[\s\-_]*pop`。`Korean Pop Transition` 等も拾う）、`TRANSITION_GROUPING_TAG_GENRES`（`#K-Pop` / `#KPop` → `K-Pop`）にも対応
   - プログラム側の安全策 `normalize_kpop_style_tags(grouping, genre, trans_genre="")` / `is_kpop_track()` / `has_kpop_tag()` を追加（Python 3.9 互換）：対象は `genre` が `K-Pop` の曲と、Transition で元ジャンルが `K-Pop` の曲だけ。曲調タグの表記ゆれを統一（`#Hip-Hop` / `#Hip Hop` → `#HipHop`、`#MainStream` / `Main Stream` → `#Pop`、`#Rnb` / `#R & B` → `#R&B`、`#edm` → `#EDM`、`#Dance Pop` → `#DancePop`、`#UK Garage` → `#UKGarage`、`#Jersey Club` → `#JerseyClub` 等）、重複を除去、`genre` が `K-Pop` のときは冗長な `#K-Pop` / `#KPop` を外す、Transition で元ジャンルが `K-Pop` のときは `#K-Pop` を1つ残す（無ければ末尾に補う）、K-Pop 曲から Hip Hop の地域タグ（`#EastCoast` / `#WestCoast` / `#South` / `#Midwest` / `#Canada` / `#UK` と都市・州タグ）を外す。`#SNSTrend` / `#Christmas` など他のタグはそのまま残す。曲調タグが空のときは推測で付けず空のまま（誤判定より空欄を優先）
   - `main()` の grouping 後処理（`normalize_hiphop_region_tags()` の直後）、Latin Trap の実音再確認後、`#SNSTrend` 自動追記後の最終確認ループで `normalize_kpop_style_tags()` を適用
   - プロンプト変更により `prompt_rules_hash` が変わる（旧 `9aa12b369a3cce2697717fe99673ced7db8f0bb1` → 新 `7a3805b3e0d96566f6f89924097a777c96c48a0f`）。解析キャッシュ（`.dj_tagger_cache.json`）は自動で無効になり、次回実行時は全曲解析し直しになる（`--no-cache` と同じ扱い）
   - `tests/test_kpop.py` を新規追加（24件・計407件、Python 3.9 構文チェック含む）

7-2. 確認画面（--review）の誤終了防止とタイムアウト（2026-12-21〜・dj_tagger.py / itunes_snstrend_tagger.py 共通）
   - 確認を待つ前に、端末の標準入力に残っている未読の改行（前の操作で押した Enter など）を捨てる（`termios.tcflush`）
   - 空のまま Enter（空Enter）を押しても終了せず、「空Enterでは終了しません。反映する場合は y、終了する場合は n を入力してください:」と表示してもう一度入力を受け付ける
   - 確認画面で30分（1800秒）入力がない場合は、自動で終了する（ファイルは書き換えず、`tag_log.csv` は残る）
     ・待ち時間は `--confirm-timeout <分>` で変更可（既定 30、`0` でタイムアウトなし、負の値はエラー）
     ・タイムアウト時は `⏱️ 30分間入力がなかったため、今回はファイルを書き換えずに終了しました（tag_log.csv は残っています）。` のように表示
     ・入力待ちは `select.select` で行い、select できない環境（パイプ・リダイレクト・テストなど）では通常の `input()` にフォールバックする

============================================================
■ 実現を見送った機能と理由
============================================================

1. サンプリング元ネタの自動検索・自動記載（WhoSampled 等）
   - 理由①（精度面）:
     Gemini 単体（検索なし）の記憶ベースでは、曲名が同じだけの別曲を誤って元ネタと記載するケースが発生したため（例: 清水翔太「My Boo」を Ghost Town DJ's「My Boo」と誤判定）。
   - 理由②（制限・コスト面）:
     精度担保のために Gemini の Google Search Grounding（リアルタイムWeb検索）を有効にしたところ、無料枠のレート制限（HTTP 429）に頻繁に引っかかり待機が長時間化。また有料枠（従量課金）で検索を使うと1リクエストあたり数円の検索コストがかかるため、コストと安定性を優先して Google検索連携およびサンプリング元ネタの自動記載を見送った。
   - ※例外（2026-12-11〜）: `Dancehall` / `Reggae` の Riddim 名だけは、記憶ベースの誤判定が多発したため Google検索（Search Grounding）による裏取りを採用（検索で確認できなければ記載しない・1曲ごとに1.5秒待機でレート制限を回避）。この曲数は Dancehall/Reggae に限られるためコスト・待機は限定的。

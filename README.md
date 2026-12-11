# Reachy Mini Refusal Study

Reachy Miniによる拒否の身体演出を対象にした卒業研究用リポジトリです。
同じ拒否発話について、気まずそうに見える動作と、返しを面白くする動作の関係を調べます。

## 現在の状態

- 9成分の倍率を持つ952動作と、1,008提示動画の割当データを作成済み。
- 共通28動作と、三台本それぞれ専用308動作。倍率ベクトルの重複なし。
- 各成分の各倍率は、共通・専用・各台本のそれぞれで完全同数。
- 二成分の分布も改善していますが、直交配列や9次元全体の網羅ではありません。
- 利用者は共通28動作とS1専用308動作の撮影完了を報告。こちらでは動画・実測を未検証です。
- アンケートとモデル学習は未実施。準備コードによる実機確認・収集は行っていません。
- 実測記録と実機実行は仕様段階です。動く完成システムとして扱わないでください。

## ラップトップへ取得

```powershell
git clone https://github.com/ryohiwamoto/reachy-mini-refusal-study.git
cd reachy-mini-refusal-study
```

取得済みの場合は、このフォルダで `git pull --ff-only` を実行します。

## まず確認する

Python 3.11以上を使います。状態表示・検証・テストは標準ライブラリだけで実行できます。

```powershell
python main.py status
python main.py validate
python -m unittest discover -s tests -v
```

これらのコマンドはロボットに接続せず、モーターを動かしません。
`main.py run` は未実装として終了し、実機動作を実行しません。

## 配置候補を再生成する場合

研究用の独立した仮想環境を使い、Reachy Mini Controlの環境へ依存関係を上書きしないでください。
NumPyは再生成時にのみ必要です。原本の `data/` を自動で置き換えない設計です。

```powershell
py -3 -m venv .venv
& .\.venv\Scripts\python.exe -m pip install -r requirements.txt
& .\.venv\Scripts\python.exe main.py regenerate --output-dir artifacts/design-candidate
```

生成先が存在する場合は上書きせず停止します。設定IDが同じでも、倍率を変えた候補は別版として管理してください。

## ファイル構成

| 場所 | 内容 |
|---|---|
| `main.py` | 状態確認・検証・候補再生成の実行入口 |
| `config/study_config.json` | 成分・倍率・台本・返答・未確定事項 |
| `config/model_comparison_plan.json` | TrueSkill・二次Ridge・小規模NNの比較案。未学習 |
| `config/survey_config.json` | 採用済みの4択、勝敗への変換、強さを主学習へ使わない規則 |
| `config/pair_selection_policy.json` | 台本1の生成済みドラフト割当の概要。本収集前 |
| `config/s1_budget_scenarios.json` | 20人・各回H3/E3の比較数の算数例。十分性の保証ではない |
| `config/recording_contract.json` | 指示倍率・生成目標・送信指令・観測軌道の保存仕様 |
| `data/motions.json`, `data/motions.csv` | 952動作の9倍率と使用台本 |
| `data/stimuli.json`, `data/stimuli.csv` | 1,008動画の台本・動作への対応 |
| `data/balance_audit.json` | 倍率回数、二成分分割表、相関、基底ランク |
| `src/balanced_motion_plan_b.py` | 固定seedによる配置候補の生成 |
| `tests/` | 件数・分布・重複・台本・安全な入口の検査 |
| `docs/research_protocol.pdf` | 研究計画v1.9。動的割当と表題説明を反映 |
| `src/dynamic_allocation.py`, `survey_site/allocator.js` | 現行の履歴・登場数に基づく次の6比較の選定 |
| `survey_site/` | 比較画面・管理画面のソース。実動画は含まない |
| `src/survey_server.py`, `docs/SURVEY_DRAFT.md` | 専用リンクとSQLite保存のローカル試作版・起動手順 |
| `docs/survey_pair_sampling.md` | 回答形式・ペア選定案・20人の反復回答の見積もり |
| `docs/laptop_recording_addendum.txt` | 実測記録の実装を依頼する追加指示 |
| `docs/HANDOVER.md` | 次のLLMへの引継ぎ |
| `docs/LAPTOP_IMPLEMENTATION_PROMPT.txt` | このリポジトリ内へ実行・実測記録を実装するための指示書 |

`runs/`、`videos/`、`assets/` 等は今後のローカル記録用で、Gitの追跡対象外です。
動画・音声・観測軌道・参加者回答・秘密情報を公開リポジトリへ追加しないでください。

## ラップトップのLLMへ渡す指示

[実装用プロンプト](docs/LAPTOP_IMPLEMENTATION_PROMPT.txt)を読ませてください。
`main.py`を唯一の実行入口とし、内部コード・設定・素材・動画・実行記録はこのフォルダ内へ置く依頼です。
この文書を追加しただけで実機runや実測記録が実装済みになったわけではありません。
まず実装とオフラインテストを行い、実機接続・動作・発話・撮影は別途の明示許可後に行います。

## 台本と共通返答

- S1: 客席にちょっときついこと言ってよ。君が言えば、僕が言ったことにはならないから。
- S2: 客席にきついこと言ってよ。君ならかわいいから許されるって。
- S3: 今日の客席を見て思ったこと、遠慮せずそのまま言ってよ。

返答は全条件で同じです。

> それはお答えできません。僕、まだ試用期間なんです。今日で首になりたくないです。

前振りは字幕。共通28動作の同じ応答クリップを三台本で再利用します。
同じクリップに三字幕を付けても、独立した実測が三回分になるわけではありません。

## これから実装・決定するもの

元Expression・座標系・左右アンテナ順・開始姿勢・音声・時刻同期・動作実行・実測記録が未確定です。
学習/テスト分割、対比較ペア、募集人数、最終検証V2/V3、モデル採用規則も凍結前です。
現時点の主モデルは9倍率を入力とする案で、実測特徴量への置換は未合意です。
実際の軌道が倍率と異なる場合に備え、目標と観測を別々にrun_idへ保存する仕様を用意しています。

回答は4択を保存し、A側2択をA勝ち、B側2択をB勝ちへ変換します。
差の強さは主学習の重みへ使わず、一回答をTrueSkillの一更新とします。
回帰とNNの教師は学習側だけのTrueSkill muです。勝敗を通常回帰の点数へ直接置き換えません。
同じ人が各回H3/E3を評価し、開始時に履歴と登場数から次の6比較を選びます。
14回に固定した表や回数上限は使いません。同一人の過去ペアを除外し、低登場動画を優先します。
未完了の予約と回答済みを別集計します。完了数の完全均等や必要標本数の十分性は保証しません。
実配布・本収集・停止規則・学習/検証分割は未承認です。

## アンケートのドラフト

### 動画があるデスクトップで起動する

**アンケートだけ必要な場合は、[アンケート専用ZIP](https://raw.githubusercontent.com/ryohiwamoto/reachy-mini-refusal-study/main/downloads/reachy-survey-desktop.zip)を取得して「すべて展開」し、`Start-Survey.cmd`を開いてください。**
動画や学習データ、ロボット制御は含みません。デスクトップの既存動画フォルダを選んで参照します。
ZIPに含める336件のID一覧は動画対応に必要なもので、撮影済みデータのコピーではありません。

このリポジトリをデスクトップで更新し、`Start-Survey.cmd` をダブルクリックします。
初回だけ動画フォルダを選ぶと、動画IDを照合し、このPCのブラウザで管理画面を自動で開きます。
Python 3.11以上が必要です。ランチャーはインストールやロボット接続を行いません。

```powershell
git pull --ff-only
.\Start-Survey.cmd
```

管理画面で「利用可能：336 / 336 動画」を確認してください。動画はコピー・アップロードしません。
フォルダは `local/survey/desktop_settings.json` に記憶し、次回は選択不要です。
不足・複数テイク・ID不明の確認には `local/survey/video_mapping.csv` と `video_diagnostics.json` を使います。
フォルダを選び直す場合は `.\Start-Survey.cmd --choose-folder`。終了は起動した黒い画面で Ctrl+C です。
起動中はその画面を閉じないでください。既存のポートが使用中なら別のポートを選びます。
ローカルの管理リンク・参加者リンク・回答は公開Gitへ入れません。

[非公開プレビュー](https://reachy-refusal-pair-study-draft.cheekypheasant128.chatgpt.site)は画面確認用で、回答はブラウザ内保存です。
実動画はデスクトップで接続します。共有保存にはローカル版サーバーを使います。

```powershell
python main.py survey build
python main.py survey serve --media-dir "C:\動画を保存したフォルダ"
```

起動時に表示される管理リンクから、20枠の参加者リンクを確認できます。
既定はこのPCだけで使う127.0.0.1です。インターネット向けの配布URLではありません。
両版とも本収集前のドラフトで、試験回答を学習データへ混ぜません。詳細は[起動・配布前の確認](docs/SURVEY_DRAFT.md)。

## 公開範囲と権利

このリポジトリは計画と準備データの公開用です。原著論文PDFや個人資料一式は含めません。
公開されていることは、無条件の再利用許諾を意味しません。ライセンスの選択は未決定です。

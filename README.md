# NotesWebサイト スクレイパー

Lotus Notes（NSF）のページをフォーム認証経由で巡回し、HTML・テキスト・スクリーンショット・画像・添付ファイルをオフライン保存する Python スクリプト。

ログイン: NotesWebサイトにアクセスできる ID / パスワード

---

## セットアップ

```bash
pip install -r requirements.txt
playwright install chromium
```

## 認証情報の設定

`.env.example` をコピーして `.env` を作成し、自分の ID とパスワードに書き換える。

```bash
cp .env.example .env
```

```ini
NOTES_USER=ユーザーID
NOTES_PASS=パスワード
```

環境変数 `NOTES_USER` / `NOTES_PASS` を直接設定しても動作する。

---

## URL リストの準備

`urls.txt` はセキュリティ上の理由でリポジトリに含まれていない（`.gitignore` で除外）。  
`urls.txt.example` をコピーして `urls.txt` を作成し、取得したい URL に書き換える。

```bash
cp urls.txt.example urls.txt
```

---

## 使い方

```bash
# urls.txt を編集してから実行
python scraper.py

# URL リストファイルを指定する場合
python scraper.py path/to/list.txt
```

---

## 出力ディレクトリ構成

実行後、`output/<UNID>/` 以下に保存される。`<UNID>` は URL に含まれる 32 桁の Notes 文書 ID。

```
output/
└── 0123456789ABCDEF0123456789ABCDEF/
    ├── page.html         # ページ全体の HTML
    ├── page.txt          # 抽出テキスト
    ├── screenshot.png    # 全画面スクリーンショット
    ├── images/           # インライン画像
    │   ├── 000_aad7d10d.gif
    │   └── ...
    ├── files/            # 添付ファイル（PDF / Excel / Office / zip など）
    │   └── 資料.pdf
    └── meta.json         # URL・タイトル・取得日時・ファイルリスト
```

---

## 動作の概要

- **1 ブラウザセッションでシリアル処理** — ログインクッキーを全 URL で使い回す
- **ログインは遅延実行** — セッション切れを検知したときだけ再ログイン
- **バイナリダウンロードはセッションクッキー付き** — Playwright のコンテキスト経由でリクエストするため、画像・添付ファイルの 401 エラーが発生しない
- **添付ファイル名の復元** — `Content-Disposition` → URL の `$FILE/` 末尾 → マジックバイトの順で拡張子を決定

---

## 依存ライブラリ

| ライブラリ | 用途 |
|-----------|------|
| playwright | ヘッドレス Chromium 操作 |
| python-dotenv | `.env` ファイルの読み込み |

---

## 注意事項

- 社内ネットワーク（またはVPN）接続が必要
- Windows のパス長制限対応のため、ファイル名は最大 180 文字に切り詰め
- アイコン画像（`/icons/*.gif`）は保存対象から除外
- 新しい添付ファイル拡張子を認識させるには `scraper.py` 内の `ATTACHMENT_EXTS` に追加する

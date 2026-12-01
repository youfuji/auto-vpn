# auto-vpn

同志社大学 VPN (`ssl-vpn.doshisha.ac.jp`) への接続を **ターミナルで `./vpn` と打つだけ** にするツールです(macOS 用)。

いつもの手順(Cisco Secure Client を開く → ユーザー名・パスワード入力 → シャッフルされる絵柄を 3 つ選ぶ)を自動化します。

- Cisco Secure Client の代わりに **openconnect**(オープンソースの VPN クライアント)で接続します
- ログイン画面の入力と **イメージングマトリクス認証(絵柄の選択)** を、裏で動くブラウザ (Playwright) が自動で行います
- パスワードは macOS の **キーチェーン** に、自分の絵柄の情報は **自分の Mac の中だけ** に保存されます(このリポジトリには一切含まれません)

> [!WARNING]
> - 大学公式のツールではありません。**自己責任** で使ってください。
> - 絵柄の情報とパスワードを Mac に保存するため、二段階認証の強さは「その Mac を持っている人」レベルに下がります。Mac にはログインパスワードを必ず設定してください。
> - Cisco Secure Client で接続中のときは、先に切断してから使ってください(二重接続になります)。

---

## 目次

1. [必要なもの](#1-必要なもの)
2. [準備:ツールのインストール](#2-準備ツールのインストール)
3. [ダウンロード](#3-ダウンロード)
4. [セットアップ(最初の 1 回だけ)](#4-セットアップ最初の-1-回だけ)
5. [使い方](#5-使い方)
6. [困ったとき](#6-困ったとき)
7. [アンインストール](#7-アンインストール)
8. [仕組み(開発者向け)](#8-仕組み開発者向け)

---

## 1. 必要なもの

- macOS(Apple シリコン / Intel どちらでも可)
- 同志社の ID(ユーザー名)とパスワード、自分の絵柄 3 つ
- インターネット接続

## 2. 準備:ツールのインストール

### 2-1. ターミナルを開く

`Command + Space` で Spotlight を開き、「ターミナル」と入力して Enter。
以降の `コマンド` は、このターミナルに **1 行ずつコピー&ペーストして Enter** してください。

### 2-2. Homebrew を入れる(すでに入っていればスキップ)

Homebrew は Mac 用のソフトをコマンドで入れるための道具です。入っているかは次で確認できます:

```sh
brew --version
```

`command not found` と出たら、次を実行してインストールします(途中で Mac のログインパスワードを聞かれます。入力しても画面には何も表示されませんが、そのまま打って Enter で大丈夫です):

```sh
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
```

最後に「Next steps」として `echo ... >> ~/.zprofile` のようなコマンドが表示されたら、**表示されたコマンドをそのまま実行** してください(`brew` が使えるようになります)。
その後ターミナルを一度閉じて開き直し、`brew --version` でバージョンが出れば OK です。

### 2-3. 必要なツールを入れる

```sh
brew install openconnect uv git
```

| ツール | 役割 |
| --- | --- |
| `openconnect` | VPN に接続する本体 |
| `uv` | Python と必要なライブラリを自動で用意してくれる道具 |
| `git` | このリポジトリをダウンロードする道具 |

## 3. ダウンロード

どちらか好きな方法で。

### 方法 A: git でダウンロード(おすすめ・更新が楽)

```sh
cd ~
git clone https://github.com/youfuji/auto-vpn.git
cd auto-vpn
```

後で最新版に更新したいときは、`auto-vpn` フォルダで `git pull` するだけです。

### 方法 B: ZIP でダウンロード

1. このページ上部の緑色の **「Code」** ボタン → **「Download ZIP」** をクリック
2. ダウンロードした ZIP をダブルクリックして展開(`auto-vpn-main` というフォルダができます)
3. ターミナルでそのフォルダに移動:

   ```sh
   cd ~/Downloads/auto-vpn-main
   chmod +x vpn
   ```

> 以降のコマンドは、すべて **この `auto-vpn`(または `auto-vpn-main`)フォルダの中で** 実行します。
> ターミナルを開き直したときは、もう一度 `cd ~/auto-vpn` などで移動してください。

## 4. セットアップ(最初の 1 回だけ)

### 4-1. ライブラリと専用ブラウザを入れる

```sh
uv sync
uv run playwright install chromium
```

数分かかることがあります。

### 4-2. パスワード登録と絵柄の学習

```sh
./vpn setup
```

1. **ユーザー名** を聞かれたら、同志社の ID を入力して Enter
   (Cisco Secure Client を使ったことがある Mac では自動で入ることがあります)
2. **パスワード** を聞かれたら入力して Enter(画面には表示されません)
   → macOS のキーチェーンに `auto-vpn-doshisha` という名前で保存されます
   (「キーチェーンへのアクセスを許可しますか?」と出たら「常に許可」を選ぶと次回から聞かれません)
3. ブラウザの画面が自動で開き、絵柄(マトリクス)の画面まで勝手に進みます
4. **いつも通り、自分の絵柄を順番にクリックして「ログイン」を押してください**
   - 間違えたら「クリア」やり直しで OK。ログインに **成功した入力だけ** が記録されます
5. ブラウザが閉じて `次回から ./vpn で接続できます` と出たら完了です

> そのまま接続もしたいときは `./vpn setup --connect` を使います。

### 4-3. どこからでも `vpn`、パスワード入力なしにする(おすすめ)

```sh
./vpn install
```

- `Password:` と聞かれたら **Mac のログインパスワード** を入力(この 1 回だけです)
- これで次のようになります:
  - どのフォルダからでも `vpn` と打つだけで接続できる(`~/.local/bin/vpn` にリンクを作ります)
  - 接続・切断のたびに Mac のパスワードを聞かれなくなる
- 仕組み: VPN の接続・切断だけを行う専用スクリプト `/usr/local/libexec/auto-vpn-openconnect` を置き、
  それだけをパスワードなしで `sudo` できるように `/etc/sudoers.d/auto-vpn` に登録します
  (openconnect そのものを許可すると、何でも管理者権限で実行できてしまうためです)
- リポジトリのフォルダを移動したら、移動先で `./vpn install` をやり直してください

## 5. 使い方

```sh
vpn            # 接続する(このターミナルは開いたままにする。Ctrl+C で切断)
vpn -b         # バックグラウンドで接続(ターミナルを閉じても切れない)
vpn down       # バックグラウンド接続を切断
vpn --manual   # 絵柄だけ自分で選ぶ
vpn --debug    # ブラウザを表示しながら実行し、画面のスクリーンショットを保存(不具合調査用)
```

(`./vpn install` をしていない場合は、リポジトリのフォルダで `./vpn` のように打ってください)

- `./vpn install` 済みならパスワードは聞かれません。
  未インストールだと接続時に `Password:` と聞かれるので、**Mac のログインパスワード** を入力してください
  (VPN 用の仮想ネットワークを作るのに管理者権限 `sudo` が必要なためです)
- `Connected as ...` や `Established DTLS connection` のような表示が出たら接続できています

### どこに何が保存されるか

| もの | 場所 |
| --- | --- |
| パスワード | macOS キーチェーン(項目名 `auto-vpn-doshisha`) |
| ユーザー名・絵柄の情報 | `~/.config/auto-vpn/config.json`(自分だけが読める権限) |
| デバッグ用スクリーンショット | `~/.config/auto-vpn/debug/`(`--debug` 時のみ) |

いずれもこのリポジトリのフォルダの外なので、誤って GitHub などに上げてしまう心配はありません。

## 6. 困ったとき

| 症状 | 対処 |
| --- | --- |
| `brew: command not found` | 2-2 の「Next steps」のコマンドを実行してから、ターミナルを開き直す |
| `uv: command not found` / `openconnect: command not found` | `brew install openconnect uv git` をもう一度実行 |
| `./vpn: Permission denied` | `chmod +x vpn` を実行 |
| `vpn: command not found` | リポジトリのフォルダで `./vpn install` を実行し、ターミナルを開き直す |
| 接続のたびに Mac のパスワードを聞かれる | `./vpn install` を実行(openconnect を入れ直した場合もやり直す) |
| `先に vpn setup を実行してください` | 4-2 の `./vpn setup` を実行 |
| 絵柄の照合に自信がない / 認証に失敗した | **自動では再挑戦しません**(アカウントロック防止)。ブラウザが開くので自分で絵柄を選んでください。成功した入力で自動的に学習し直します |
| 大学のパスワードや絵柄を変更した | `./vpn setup` をやり直す |
| 接続できたのに大学のサイトが開けない | Cisco Secure Client が接続中でないか確認。`./vpn down` してから再接続 |
| 原因がわからない | `./vpn --debug` で実行し、`~/.config/auto-vpn/debug/` の画像を確認 |

## 7. アンインストール

```sh
vpn uninstall                                        # vpn コマンドと sudo 設定(install した場合)
rm -rf ~/auto-vpn                                    # ダウンロードしたフォルダ(場所は自分の環境に合わせる)
rm -rf ~/.config/auto-vpn                            # 絵柄・設定
security delete-generic-password -s auto-vpn-doshisha   # キーチェーンのパスワード
```

openconnect などのツールも消す場合は `brew uninstall openconnect uv` を実行します。

---

## 8. 仕組み(開発者向け)

1. ASA に AnyConnect プロトコルで認証開始 → SAML ログイン URL を取得
2. ヘッドレス Chromium でユーザー名・パスワード(Keychain から取得)を入力
3. マトリクスの各セル(背景画像の div)の画像 ID(`aNN.gif` の形式)と画像ハッシュ (16x16 dHash) で、事前に学習した自分の絵柄を探して順番にクリック
4. 取得した `acSamlv2Token` を ASA に渡してセッション cookie を取得し、`sudo openconnect --cookie-on-stdin` で接続
   (`vpn install` 済みなら、引数を固定した root 所有のラッパー `/usr/local/libexec/auto-vpn-openconnect` 経由。sudoers ではこのラッパーだけを NOPASSWD にしています)

絵柄の照合に自信が持てない場合や認証に失敗した場合は、自動で再試行せず、ブラウザを表示して手動入力に切り替わります。
手動で成功した入力はそのまま学習し直されます。

### テスト

マトリクス照合ロジックのオフラインテスト(実際のマトリクス画面のスクリーンショットから絵柄を切り出して使う):

```sh
uv run python tests/test_matrix.py path/to/matrix_screenshot.png
```

## ライセンス

[MIT](LICENSE)

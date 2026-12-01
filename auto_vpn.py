"""Doshisha VPN auto login: ex-tic SSO + image matrix auth -> openconnect."""

from __future__ import annotations

import argparse
import getpass
import html
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import keyring
import requests
from PIL import Image
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page, sync_playwright

SERVER = "ssl-vpn.doshisha.ac.jp"
AC_VERSION = "5.1.2.42"
USER_AGENT = f"AnyConnect Darwin_i386 {AC_VERSION}"
KEYRING_SERVICE = "auto-vpn-doshisha"
CONFIG_DIR = Path.home() / ".config" / "auto-vpn"
CONFIG_PATH = CONFIG_DIR / "config.json"
DEBUG_DIR = CONFIG_DIR / "debug"
REPO_DIR = Path(__file__).resolve().parent
BIN_LINK = Path.home() / ".local" / "bin" / "vpn"
# Root-owned fixed-argument wrapper; only this (not openconnect itself) is allowed NOPASSWD in sudoers,
# because passwordless openconnect would allow arbitrary root commands via --script.
WRAPPER = Path("/usr/local/libexec/auto-vpn-openconnect")
SUDOERS = Path("/etc/sudoers.d/auto-vpn")

HASH_SIZE = 16  # 16x16 dHash -> 256 bits
MAX_DISTANCE = 20  # bits (measured: same image <=4, different >=32); beyond this a cell is "not my image"
MIN_MARGIN = 15  # best match must beat 2nd best by this many bits

DEBUG = False


def log(msg: str) -> None:
    print(f"[auto-vpn] {msg}", file=sys.stderr, flush=True)


# --------------------------------------------------------------------------- config


def load_config() -> dict:
    if CONFIG_PATH.exists():
        return json.loads(CONFIG_PATH.read_text())
    return {}


def save_config(cfg: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2, ensure_ascii=False))
    CONFIG_PATH.chmod(0o600)


def default_username() -> str | None:
    p = Path.home() / ".vpn" / ".anyconnect"
    if p.exists():
        m = re.search(r"<DefaultUser>(.*?)</DefaultUser>", p.read_text())
        if m and m.group(1):
            return m.group(1)
    return None


# --------------------------------------------------------------------------- image hash


def dhash(png: bytes) -> int:
    img = Image.open(io.BytesIO(png)).convert("L").resize((HASH_SIZE + 1, HASH_SIZE), Image.LANCZOS)
    px = list(img.tobytes())
    bits = 0
    for y in range(HASH_SIZE):
        row = px[y * (HASH_SIZE + 1) : (y + 1) * (HASH_SIZE + 1)]
        for x in range(HASH_SIZE):
            bits = (bits << 1) | (1 if row[x] > row[x + 1] else 0)
    return bits


def hamming(a: int, b: int) -> int:
    return (a ^ b).bit_count()


# --------------------------------------------------------------------------- ASA XML protocol


def _headers() -> dict:
    return {
        "User-Agent": USER_AGENT,
        "X-Transcend-Version": "1",
        "X-Aggregate-Auth": "1",
        "X-Support-HTTP-Auth": "true",
        "Content-Type": "application/x-www-form-urlencoded",
    }


def asa_init(sess: requests.Session) -> dict:
    body = f"""<?xml version="1.0" encoding="UTF-8"?>
<config-auth client="vpn" type="init" aggregate-auth-version="2">
<version who="vpn">{AC_VERSION}</version>
<device-id>mac-intel</device-id>
<group-access>https://{SERVER}</group-access>
<capabilities><auth-method>single-sign-on-v2</auth-method></capabilities>
</config-auth>"""
    r = sess.post(f"https://{SERVER}/", data=body, headers=_headers(), timeout=30)
    r.raise_for_status()
    t = r.text

    def tag(name: str) -> str:
        m = re.search(rf"<{name}>(.*?)</{name}>", t, re.S)
        if not m:
            raise RuntimeError(f"ASA init response has no <{name}>:\n{t}")
        return html.unescape(m.group(1).strip())

    opaque = re.search(r"<opaque is-for=\"sg\">.*?</opaque>", t, re.S)
    return {
        "login_url": tag("sso-v2-login"),
        "final_url": tag("sso-v2-login-final"),
        "cookie_name": tag("sso-v2-token-cookie-name"),
        "opaque": opaque.group(0) if opaque else "",
    }


def asa_reply(sess: requests.Session, opaque: str, token: str) -> str:
    body = f"""<?xml version="1.0" encoding="UTF-8"?>
<config-auth client="vpn" type="auth-reply" aggregate-auth-version="2">
<version who="vpn">{AC_VERSION}</version>
<device-id>mac-intel</device-id>
<session-token/>
<session-id/>
{opaque}
<auth><sso-token>{html.escape(token)}</sso-token></auth>
</config-auth>"""
    r = sess.post(f"https://{SERVER}/", data=body, headers=_headers(), timeout=30)
    r.raise_for_status()
    m = re.search(r"<session-token>(.*?)</session-token>", r.text, re.S)
    if not m or not m.group(1).strip():
        raise RuntimeError(f"No session-token in ASA reply:\n{r.text}")
    return m.group(1).strip()


# --------------------------------------------------------------------------- browser: matrix page

# Tags every image cell with data-av-idx and returns metadata.
# ex-tic imgmtx: cells are
#   <div class="input_imgdiv_class" style="background-image:url('/imgmtx/imgdisp?...&id=a1.gif')"
#        onclick="image_button_click_div('button0', '7331');">
# Clicking a cell writes its row+col label ('7331') into the first empty of DIGIT_FIELD_SIZE
# password boxes (the last box is overwritten when all are full).
# Fallback: <img> elements of the biggest image table.
JS_TAG_CELLS = """
() => {
  let els = [...document.querySelectorAll('.input_imgdiv_class')];
  if (els.length < 4) {
    let best = null, bestN = 0;
    for (const t of document.querySelectorAll('table')) {
      const n = t.querySelectorAll('img').length;
      if (n > bestN) { best = t; bestN = n; }
    }
    els = best ? [...best.querySelectorAll('img')] : [];
  }
  const out = [];
  els.forEach((el, i) => {
    const r = el.getBoundingClientRect();
    if (r.width < 8 || r.height < 8) return;
    const src = el.getAttribute('src') || getComputedStyle(el).backgroundImage || '';
    const img = (src.match(/[?&]id=([^"')&]+)/) || [])[1] || null;
    const label = ((el.getAttribute('onclick') || '').match(/,\\s*'(\\d+)'\\s*\\)/) || [])[1] || null;
    el.setAttribute('data-av-idx', String(i));
    if (label) el.setAttribute('data-av-label', label);
    out.push({idx: i, src, img, label});
  });
  return out;
}
"""

# Records what the user actually submits (setup / manual mode). On login it reports the cell
# indices: from the password boxes' labels if available, else from an emulation of the slot logic.
JS_INSTALL_RECORDER = """
() => {
  if (window.__avInstalled) return;
  window.__avInstalled = true;
  const N = window.DIGIT_FIELD_SIZE || 3;
  let slots = [];
  const report = () => {
    const byLabel = {};
    document.querySelectorAll('[data-av-label]').forEach(el => byLabel[el.dataset.avLabel] = Number(el.dataset.avIdx));
    const vals = [...document.querySelectorAll('.input_digit_class')].map(i => i.value).filter(v => v);
    let idxs = vals.length && vals.every(v => v in byLabel) ? vals.map(v => byLabel[v]) : slots.slice();
    window.__avLast = idxs;
    if (window.__avRecord) window.__avRecord(idxs);
  };
  document.addEventListener('click', (e) => {
    const el = e.target;
    const btn = el.closest('button, input[type=button], input[type=submit]');
    const txt = btn ? (btn.value || btn.innerText || '') : '';
    if ((btn && btn.id === 'btnClear') || /クリア/.test(txt)) { slots = []; return; }
    if ((btn && btn.id === 'btnLogin') || /ログイン/.test(txt)) { report(); return; }
    let hit = el.closest('[data-av-idx]');
    if (!hit) { const cell = el.closest('td, th'); hit = cell && cell.querySelector('[data-av-idx]'); }
    if (!hit) return;
    const i = Number(hit.dataset.avIdx);
    if (slots.length < N) slots.push(i); else slots[N - 1] = i;
  }, true);
  document.addEventListener('keydown', (e) => { if (e.key === 'Enter') report(); }, true);
}
"""


class AuthFailed(Exception):
    pass


def _tag_cells(page: Page) -> list[dict]:
    try:
        return page.evaluate(JS_TAG_CELLS)
    except PlaywrightError:
        return []  # page is navigating; retry later


def dump_debug(page: Page, name: str) -> None:
    DEBUG_DIR.mkdir(parents=True, exist_ok=True)
    try:
        page.screenshot(path=str(DEBUG_DIR / f"{name}.png"), full_page=True)
        (DEBUG_DIR / f"{name}.html").write_text(page.content())
        log(f"画面を {DEBUG_DIR}/{name}.png / .html に保存しました (url={page.url})")
    except PlaywrightError as e:
        log(f"debug dump failed: {e}")


def wait_for_matrix(page: Page, timeout_s: float = 30) -> list[dict]:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if len(_tag_cells(page)) >= 9:
            try:
                page.wait_for_load_state("networkidle", timeout=10000)
            except PlaywrightError:
                pass
            page.wait_for_timeout(500)
            # re-tag after images finish loading/layout
            cells = _tag_cells(page)
            if len(cells) >= 9:
                return cells
        page.wait_for_timeout(300)
    dump_debug(page, "no_matrix")
    raise RuntimeError("Image matrix did not appear")


def hash_cells(page: Page, cells: list[dict]) -> dict[int, int]:
    page.mouse.move(0, 0)  # avoid hover effects
    hashes = {}
    for c in cells:
        loc = page.locator(f'[data-av-idx="{c["idx"]}"]')
        png = loc.screenshot()
        hashes[c["idx"]] = dhash(png)
        if DEBUG:
            DEBUG_DIR.mkdir(parents=True, exist_ok=True)
            (DEBUG_DIR / f"cell_{c['idx']:02d}.png").write_bytes(png)
    return hashes


def fill_credentials(page: Page, username: str, password: str | None) -> None:
    page.wait_for_selector("#identifier", state="visible", timeout=30000)
    page.fill("#identifier", username)
    page.locator("#login button[type=submit]").first.click()
    page.wait_for_selector("#password", state="visible", timeout=30000)
    if password is None:
        log("ブラウザでパスワードを入力してください")
        return
    page.fill("#password", password)
    page.locator("#login button[type=submit]").first.click()


def click_login(page: Page) -> None:
    for sel in ["#btnLogin", "button:has-text('ログイン')", "input[type=submit][value*='ログイン']", "input[type=button][value*='ログイン']"]:
        loc = page.locator(sel)
        if loc.count():
            loc.first.click()
            return
    raise RuntimeError("ログイン button not found on matrix page")


def match_secret(cells: list[dict], hashes: dict[int, int], secret: list[dict]) -> list[int]:
    by_img = {c["img"]: c["idx"] for c in cells if c.get("img")}
    picks = []
    for k, item in enumerate(secret):
        if item.get("id") and item["id"] in by_img:
            idx = by_img[item["id"]]
            log(f"secret#{k + 1}: cell {idx} ({item['id']}, id match)")
            picks.append(idx)
            continue
        want = int(item["hash"], 16)
        ranked = sorted(hashes.items(), key=lambda kv: hamming(kv[1], want))
        (idx1, h1), (_, h2) = ranked[0], ranked[1]
        d1, d2 = hamming(h1, want), hamming(h2, want)
        log(f"secret#{k + 1}: cell {idx1} dist={d1} (2nd={d2})")
        if d1 > MAX_DISTANCE or d2 - d1 < MIN_MARGIN:
            raise LookupError(f"secret#{k + 1} not confidently matched (dist={d1}, 2nd={d2})")
        picks.append(idx1)
    return picks


def solve_matrix(page: Page, secret: list[dict]) -> list[dict]:
    cells = wait_for_matrix(page)
    hashes = hash_cells(page, cells)
    picks = match_secret(cells, hashes, secret)
    for idx in picks:
        page.locator(f'[data-av-idx="{idx}"]').click()
        page.wait_for_timeout(200)
    click_login(page)
    meta = {c["idx"]: c for c in cells}
    return [{"id": meta[i].get("img"), "hash": format(hashes[i], "x")} for i in picks]


def page_failed(page: Page) -> bool:
    try:
        return page.locator("text=認証に失敗").count() > 0
    except PlaywrightError:
        return False


def get_token(page: Page, info: dict, timeout_s: float = 120, fail_fast: bool = False) -> str:
    final = info["final_url"]
    deadline = time.time() + timeout_s
    while not page.url.startswith(final):
        if time.time() > deadline:
            raise TimeoutError(f"login did not finish (url={page.url})")
        if fail_fast and page_failed(page):
            raise AuthFailed("マトリクス認証に失敗しました")
        page.wait_for_timeout(300)
    for c in page.context.cookies():
        if c["name"] == info["cookie_name"]:
            return c["value"]
    raise RuntimeError(f"cookie {info['cookie_name']} not found after login")


def learn_until_login(page: Page, info: dict, timeout_s: float = 600) -> list[dict]:
    """User enters the matrix by hand; record what was submitted on the attempt that succeeded."""
    state: dict = {"cells": {}, "hashes": {}, "rec": None}

    def on_record(_source, idxs):
        state["rec"] = [
            {"id": state["cells"][i].get("img"), "hash": format(state["hashes"][i], "x")}
            for i in idxs
            if i in state["hashes"]
        ]

    page.expose_binding("__avRecord", on_record)
    log("自分の絵柄を順番にクリックして「ログイン」を押してください(失敗してもやり直せば最後に成功した入力を記録します)")
    deadline = time.time() + timeout_s
    while not page.url.startswith(info["final_url"]):
        if time.time() > deadline:
            raise TimeoutError("login timed out")
        try:
            installed = page.evaluate("() => !!window.__avInstalled")
        except PlaywrightError:
            installed = True  # navigating
        if not installed and len(_tag_cells(page)) >= 9:
            try:
                page.wait_for_timeout(500)
                cells = _tag_cells(page)
                hashes = hash_cells(page, cells)
                state["cells"] = {c["idx"]: c for c in cells}
                state["hashes"] = hashes
                page.evaluate(JS_INSTALL_RECORDER)
            except PlaywrightError:
                pass
        page.wait_for_timeout(200)
    if not state["rec"]:
        raise RuntimeError("入力した絵柄を記録できませんでした")
    return state["rec"]


def browser_login(info: dict, username: str, password: str | None, mode: str) -> tuple[str, list[dict]]:
    """mode: 'auto' (headless, solve matrix) or 'learn' (headful, user enters matrix, we record it).

    Returns (sso token, secret actually used)."""
    cfg = load_config()
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=(mode == "auto" and not DEBUG))
        page = browser.new_page(viewport={"width": 1100, "height": 900}, device_scale_factor=1)
        try:
            page.goto(info["login_url"])
            fill_credentials(page, username, password)
            if mode == "auto":
                used = solve_matrix(page, cfg["secret"])
                token = get_token(page, info, timeout_s=60, fail_fast=True)
            else:
                used = learn_until_login(page, info)
                token = get_token(page, info)
            return token, used
        except Exception:
            if DEBUG:
                dump_debug(page, "fail")
            raise
        finally:
            browser.close()


# --------------------------------------------------------------------------- commands


def get_password(username: str) -> str | None:
    return keyring.get_password(KEYRING_SERVICE, username)


def save_secret(username: str, secret: list[dict]) -> None:
    cfg = load_config()
    cfg["username"] = username
    cfg["secret"] = secret
    save_config(cfg)
    log(f"絵柄 {[x.get('id') for x in secret]} を {CONFIG_PATH} に保存しました")


def valid_secret(cfg: dict) -> bool:
    sec = cfg.get("secret")
    return bool(sec) and all(isinstance(x, dict) and x.get("hash") for x in sec)


def cmd_setup(args) -> None:
    cfg = load_config()
    username = args.user or cfg.get("username") or default_username() or input("ユーザー名: ").strip()
    saved = get_password(username)
    hint = " (空 Enter で保存済みを使用)" if saved else ""
    pw = getpass.getpass(f"{username} のパスワード (Keychain に保存){hint}: ") or saved
    if not pw:
        sys.exit("パスワードが空です")
    keyring.set_password(KEYRING_SERVICE, username, pw)

    sess = requests.Session()
    info = asa_init(sess)
    token, secret = browser_login(info, username, pw, "learn")
    save_secret(username, secret)
    log("次回から `vpn` で接続できます")
    if args.connect:
        run_openconnect(asa_reply(sess, info["opaque"], token), args.background)


def cmd_connect(args) -> None:
    cfg = load_config()
    username = args.user or cfg.get("username")
    if not username or not valid_secret(cfg):
        sys.exit("先に `vpn setup` を実行してください")
    pw = get_password(username)
    sess = requests.Session()
    info = asa_init(sess)
    mode = "learn" if args.manual or pw is None else "auto"
    try:
        token, used = browser_login(info, username, pw, mode)
    except (LookupError, AuthFailed) as e:
        # Never auto-retry a failed matrix (account lockout); let the user enter it and re-learn.
        log(f"{e} -> ブラウザを開くので手動で入力してください")
        sess = requests.Session()
        info = asa_init(sess)
        token, used = browser_login(info, username, pw, "learn")
    save_secret(username, used)  # refresh hashes / ids with what just worked
    cookie = asa_reply(sess, info["opaque"], token)
    log("SSO 完了。openconnect を起動します (sudo)")
    run_openconnect(cookie, args.background)


def openconnect_args(background: bool) -> list[str]:
    args = ["--protocol=anyconnect", f"--useragent={USER_AGENT}", "--cookie-on-stdin"]
    if background:
        args.append("--background")
    return args + [f"https://{SERVER}"]


def run_openconnect(cookie: str, background: bool) -> None:
    if WRAPPER.exists():
        cmd = ["sudo", str(WRAPPER), "up"] + (["--background"] if background else [])
    else:
        log("接続には Mac のパスワードが必要です(`vpn install` で不要にできます)")
        cmd = ["sudo", "openconnect"] + openconnect_args(background)
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, text=True)
    proc.stdin.write(cookie + "\n")
    proc.stdin.close()
    try:
        sys.exit(proc.wait())
    except KeyboardInterrupt:
        sys.exit(proc.wait())


def cmd_down(_args) -> None:
    cmd = [str(WRAPPER), "down"] if WRAPPER.exists() else ["pkill", "-INT", "-x", "openconnect"]
    sys.exit(subprocess.call(["sudo"] + cmd))


# --------------------------------------------------------------------------- install


def wrapper_script(openconnect: str) -> str:
    oc = shlex.quote(openconnect)
    fg = " ".join(shlex.quote(a) for a in openconnect_args(False))
    bg = " ".join(shlex.quote(a) for a in openconnect_args(True))
    return f"""#!/bin/sh
# Generated by auto-vpn (`vpn install`). Allowed via {SUDOERS} without password.
# Accepts only fixed commands so it cannot be used to run anything else as root.
case "$*" in
  "up") exec {oc} {fg} ;;
  "up --background") exec {oc} {bg} ;;
  "down") exec /usr/bin/pkill -INT -x openconnect ;;
esac
echo "usage: $0 up [--background] | down" >&2
exit 2
"""


def install_link() -> None:
    target = REPO_DIR / "vpn"
    BIN_LINK.parent.mkdir(parents=True, exist_ok=True)
    if BIN_LINK.is_symlink():
        if BIN_LINK.resolve() == target:
            log(f"{BIN_LINK} は設定済みです")
            return
        BIN_LINK.unlink()  # stale link (e.g. repo moved)
    elif BIN_LINK.exists():
        sys.exit(f"{BIN_LINK} に別のファイルがあります。退避してから再実行してください")
    BIN_LINK.symlink_to(target)
    log(f"{BIN_LINK} -> {target} を作成しました")
    path_dirs = [Path(d).expanduser() for d in os.environ.get("PATH", "").split(":") if d]
    if BIN_LINK.parent not in path_dirs:
        rc = Path.home() / ".zprofile"
        line = 'export PATH="$HOME/.local/bin:$PATH"'
        if line not in (rc.read_text() if rc.exists() else ""):
            with rc.open("a") as f:
                f.write(f"\n# auto-vpn\n{line}\n")
            log(f"{rc} に PATH を追加しました。ターミナルを開き直してください")


def install_sudo() -> None:
    openconnect = shutil.which("openconnect")
    if not openconnect:
        sys.exit("openconnect が見つかりません (brew install openconnect)")
    if os.stat("/usr/local").st_uid != 0:
        sys.exit("/usr/local が root 所有ではないため、安全にインストールできません")
    user = getpass.getuser()
    log("sudo の設定をします。Mac のパスワードを聞かれたら入力してください(この 1 回だけです)")
    with tempfile.TemporaryDirectory() as td:
        wrapper = Path(td) / "wrapper"
        wrapper.write_text(wrapper_script(openconnect))
        sudoers = Path(td) / "sudoers"
        sudoers.write_text(f"{user} ALL=(root) NOPASSWD: {WRAPPER}\n")
        steps = [
            ["visudo", "-cqf", str(sudoers)],  # never install a broken sudoers file
            ["install", "-d", "-o", "root", "-g", "wheel", "-m", "755", str(WRAPPER.parent)],
            ["install", "-o", "root", "-g", "wheel", "-m", "755", str(wrapper), str(WRAPPER)],
            ["install", "-o", "root", "-g", "wheel", "-m", "440", str(sudoers), str(SUDOERS)],
        ]
        for step in steps:
            if subprocess.call(["sudo"] + step) != 0:
                sys.exit(f"失敗しました: sudo {' '.join(step)}")
    log(f"{WRAPPER} と {SUDOERS} を設置しました。接続時にパスワードは聞かれません")


def cmd_install(_args) -> None:
    install_link()
    install_sudo()
    log("どこからでも `vpn` で接続できます")


def cmd_uninstall(_args) -> None:
    if BIN_LINK.is_symlink() and BIN_LINK.resolve() == REPO_DIR / "vpn":
        BIN_LINK.unlink()
        log(f"{BIN_LINK} を削除しました")
    if SUDOERS.exists() or WRAPPER.exists():
        sys.exit(subprocess.call(["sudo", "rm", "-f", str(SUDOERS), str(WRAPPER)]))


def main() -> None:
    global DEBUG
    ap = argparse.ArgumentParser(prog="vpn", description="Doshisha VPN auto login")
    ap.add_argument("--debug", action="store_true", help="headful browser + save screenshots to ~/.config/auto-vpn/debug")
    sub = ap.add_subparsers(dest="cmd")

    s = sub.add_parser("setup", help="パスワードを Keychain に保存し、絵柄を学習する")
    s.add_argument("--user")
    s.add_argument("--connect", action="store_true", help="学習後そのまま接続する")
    s.add_argument("-b", "--background", action="store_true")
    s.set_defaults(func=cmd_setup)

    c = sub.add_parser("connect", help="接続 (デフォルト)")
    c.add_argument("--user")
    c.add_argument("--manual", action="store_true", help="絵柄は手動で選ぶ")
    c.add_argument("-b", "--background", action="store_true", help="openconnect をバックグラウンドで動かす")
    c.set_defaults(func=cmd_connect)

    d = sub.add_parser("down", help="バックグラウンド接続を切断")
    d.set_defaults(func=cmd_down)

    i = sub.add_parser("install", help="どこからでも `vpn` で起動 & 接続時の sudo パスワードを不要にする")
    i.set_defaults(func=cmd_install)

    u = sub.add_parser("uninstall", help="install で入れたもの (コマンド・sudo 設定) を削除")
    u.set_defaults(func=cmd_uninstall)

    argv = sys.argv[1:]
    if not any(a in ("setup", "connect", "down", "install", "uninstall", "-h", "--help") for a in argv):
        argv = [a for a in argv if a == "--debug"] + ["connect"] + [a for a in argv if a != "--debug"]
    args = ap.parse_args(argv)
    DEBUG = args.debug
    args.func(args)


if __name__ == "__main__":
    main()

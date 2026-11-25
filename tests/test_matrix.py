"""Offline test of matrix learning/solving against a fake page that mimics ex-tic imgmtx.

Usage: uv run python tests/test_matrix.py <matrix_screenshot.png>
Crops the 25 icons out of a real matrix screenshot (Cisco window, 5x5 grid) and serves them as
background-image divs with `onclick="image_button_click_div(id, 'RRCC')"` like the real site.
"""
import io
import random
import sys
from pathlib import Path

from PIL import Image
from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import auto_vpn as av

XS = [805, 929, 1053, 1177, 1301]
YS = [440, 540, 640, 740, 840]


def crops(path):
    im = Image.open(path).convert("RGB")
    out = []
    for y in YS:
        for x in XS:
            c = im.crop((x - 40, y - 40, x + 40, y + 40)).resize((40, 40))
            b = io.BytesIO()
            c.save(b, "PNG")
            out.append(b.getvalue())
    return out


def page_html(order, rng):
    rows = rng.sample(range(10, 100), 5)
    cols = rng.sample(range(10, 100), 5)
    cells = ""
    for r in range(5):
        for c in range(5):
            i = r * 5 + c
            cells += (
                f'<div id="button{i}" class="input_imgdiv_class" '
                f'style="position:absolute;top:{50 + r * 50}px;left:{62 + c * 62}px;width:62px;height:50px;'
                f"background:no-repeat center;background-image:url('https://fake.test/imgmtx/imgdisp?tenantid=x&amp;id=a{order[i]}.gif')\" "
                f"onclick=\"image_button_click_div('button{i}', '{rows[r]}{cols[c]}');\"></div>"
            )
    return f"""<html><body>
<div id="imatrix_div" style="position:relative;height:330px">{cells}</div>
<input type=password id=input_digit_0 class=input_digit_class>
<input type=password id=input_digit_1 class=input_digit_class>
<input type=password id=input_digit_2 class=input_digit_class>
<input type=button id=btnLogin value="ログイン" onclick="submitLogin()">
<input type=button id=btnClear value="クリア" onclick="document.querySelectorAll('.input_digit_class').forEach(i=>i.value='')">
<script>
var DIGIT_FIELD_SIZE = 3;
function submitLogin() {{
  window.__submitted = [...document.querySelectorAll('.input_digit_class')].map(i => i.value);
  if (!location.href.startsWith('https://fake.test/')) return;
  const imgs = window.__submitted.map(v => {{
    const el = [...document.querySelectorAll('.input_imgdiv_class')].find(e => e.getAttribute('onclick').includes("'" + v + "'"));
    return el ? el.style.backgroundImage.match(/id=(a\\d+)/)[1] : 'x';
  }});
  setTimeout(() => location.href = 'https://fake.test/submit?imgs=' + imgs.join(','), 300);
}}
function image_button_click_div(id, label) {{
  for (let i = 0; i < DIGIT_FIELD_SIZE; i++) {{
    const e = document.getElementById('input_digit_' + i);
    if (e.value == '') {{ e.value = label; return; }}
  }}
  document.getElementById('input_digit_' + (DIGIT_FIELD_SIZE - 1)).value = label;
}}
</script></body></html>"""


def load(pg, rng):
    order = list(range(25))
    rng.shuffle(order)
    pg.set_content(page_html(order, rng))
    cells = av.wait_for_matrix(pg, 5)
    return cells, {c["idx"]: c["img"] for c in cells}


def submitted_imgs(pg, cells):
    lab = {c["label"]: c["img"] for c in cells}
    return [lab[v] for v in pg.evaluate("window.__submitted")]


def main():
    icons = crops(sys.argv[1])
    rng = random.Random(1)
    want = ["a5.gif", "a13.gif", "a21.gif"]
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page(device_scale_factor=1)
        pg.route("**/imgdisp*", lambda r: r.fulfill(
            body=icons[int(r.request.url.split("id=a")[1].split(".")[0])], content_type="image/png"))

        # learn: wrong pick, clear, then A B X C (C overwrites X) -> submitted A B C
        cells, img_of = load(pg, rng)
        hashes = av.hash_cells(pg, cells)
        pg.evaluate(av.JS_INSTALL_RECORDER)
        idx_of = {v: k for k, v in img_of.items()}
        click = lambda name: pg.locator(f'[data-av-idx="{idx_of[name]}"]').click()
        click("a0.gif"); pg.click("#btnClear")
        for n in [want[0], want[1], "a7.gif", want[2]]:
            click(n)
        pg.click("#btnLogin")
        rec = pg.evaluate("window.__avLast")
        assert [img_of[i] for i in rec] == want, rec
        print("record OK", [img_of[i] for i in rec])
        secret = [{"id": img_of[i], "hash": format(hashes[i], "x")} for i in rec]

        for label, sec in [("id", secret), ("hash", [{"hash": x["hash"]} for x in secret])]:
            for trial in range(3):
                cells, _ = load(pg, rng)
                av.solve_matrix(pg, sec)
                got = submitted_imgs(pg, cells)
                assert got == want, (label, trial, got)
            print(f"solve by {label} OK")
        # learn_until_login across a failed attempt (page reload) -> records only the successful one
        final = "https://fake.test/final"
        info = {"final_url": final}
        def handler(route):
            url = route.request.url
            if "/submit" in url and url.endswith("imgs=" + ",".join(w.split(".")[0] for w in want)):
                return route.fulfill(body=f"<script>location.href='{final}'</script>", content_type="text/html; charset=utf-8")
            order = list(range(25)); rng.shuffle(order)
            route.fulfill(body=page_html(order, rng), content_type="text/html; charset=utf-8")
        pg2 = b.new_page(device_scale_factor=1)
        pg2.route("**/imgdisp*", lambda r: r.fulfill(
            body=icons[int(r.request.url.split("id=a")[1].split(".")[0])], content_type="image/png"))
        pg2.route("https://fake.test/matrix", handler)
        pg2.route("https://fake.test/submit*", handler)
        pg2.route(final, lambda r: r.fulfill(body="<html>final</html>", content_type="text/html; charset=utf-8"))
        pg2.goto("https://fake.test/matrix")

        def user_enters(names):
            for _ in range(50):
                if pg2.evaluate("() => !!window.__avInstalled"):
                    break
                pg2.wait_for_timeout(100)
            for n in names:
                pg2.locator(f".input_imgdiv_class[style*='id=a{n.split('.')[0][1:]}.gif']").click()
            pg2.click("#btnLogin")

        # drive the "user" from the same thread via timers: run learn loop, entering in between
        steps = [[want[0], "a2.gif", "a3.gif"], [want[0], want[1], "a8.gif", want[2]]]
        orig_wait = pg2.wait_for_timeout
        def wait_hook(ms):
            if steps and pg2.evaluate("() => !!window.__avInstalled && !window.__avDone"):
                pg2.evaluate("() => window.__avDone = true")
                user_enters(steps.pop(0))
            return orig_wait(ms)
        pg2.wait_for_timeout = wait_hook
        rec = av.learn_until_login(pg2, info, timeout_s=30)
        assert [x["id"] for x in rec] == want, rec
        print("learn across failed attempt OK", [x["id"] for x in rec])
        b.close()
    print("ALL OK")


if __name__ == "__main__":
    main()

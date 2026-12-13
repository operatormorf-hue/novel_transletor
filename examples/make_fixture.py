"""Generate a small local ZIP of two wholly synthetic HTML pages. No downloads."""
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

HTML = {
    "01.html": """<!doctype html>
<!-- Page saved with SingleFile
url: https://ncode.syosetu.com/n0000zz/1/
-->
<html lang="ja"><head><meta charset="UTF-8"><title>風の便り - 夜明け</title>
<style>.ad { color: red; }</style></head>
<body>
<div class="contents1"><a href="/n0000zz/">風の便り</a></div>
<div class="novel_subtitle">夜明け</div><div id="novel_no">1/2</div>
<div id="novel_p"><p>旅の物語です。</p></div>
<div id="novel_honbun">
<p>二十五歳の<ruby>春<rp>（</rp><rt>はる</rt><rp>）</rp></ruby>は、風の駅に着いた。</p>
<p>「朝の列車はまだですか」</p><div class="ad">広告</div>
<p>＊　＊　＊</p><p>遠くで鐘が鳴った。</p></div>
<nav>次へ</nav></body></html>""",
    "02.html": """<!doctype html>
<html lang="ja"><head><meta charset="utf-8"><title>風の便り - 手紙</title>
<link rel="canonical" href="https://ncode.syosetu.com/n0000zz/2/"></head>
<body><div class="c-announce__box"><a href="/n0000zz/">風の便り</a></div>
<div class="p-novel__number">2/2</div><h1 class="p-novel__title">手紙</h1>
<article class="p-novel__body">
<div class="js-novel-text p-novel__text">
<p>春は風の駅で、白い封筒を見つけた。</p><p>「これは私への手紙だ」</p>
</div><div class="js-novel-text p-novel__text p-novel__text--afterword">
<p>ここまで読んでくださり、ありがとうございました。</p></div>
</article><script>void 0;</script></body></html>""",
}


def build(path):
    """Write a new fixture without replacing any file at path."""
    with ZipFile(path, mode="x") as archive:
        for name, content in HTML.items():
            info = ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            archive.writestr(info, content.encode("utf-8"), compress_type=ZIP_DEFLATED)


if __name__ == "__main__":
    output = Path(__file__).resolve().parent / "synthetic_narou.zip"
    try:
        build(output)
    except FileExistsError:
        print("Архів уже існує. Нічого не перезаписано.")
    print(output)

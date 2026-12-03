"""2つの版の PDF を比べ, 新しい版の写しに差分の印を付ける.

変わった語・増えた語は黄色のハイライト (注釈に旧文), 消えた語はその位置に赤いキャレット (注釈に消えた文).
比べる単位は和文が1字, 英数字が1語. 改行・空白・行末のソフトハイフンは比べないので,
行の折り返しが変わっただけでは差分にならない.
図表は位置が動くと読み順が入れ替わるので, 本文 (行の最大の文字が 8.5pt 以上) と
小さい文字 (表・キャプション・文献) を別々に比べる. ページ上下の欄 (ヘッダ・ページ番号) は比べない.

使い方:
    uv run --with pymupdf python diff_pdf.py 前の版.pdf 新しい版.pdf
出力は新しい版の隣に <新しい版>_diff-<前の版の名前の最後の _ より後ろ>.pdf (例: main_v1.pdf と main_v2.pdf なら main_v2_diff-v1.pdf).
"""
import difflib
import re
import sys
from pathlib import Path

import pymupdf

SPACE = {" ", " ", " ", "　", "\t", "\n"}
SOFT_HYPHEN = "­"
WORD = re.compile(r"[0-9A-Za-zÀ-ɏ]")  # 英数字 (アクセント付きを含む) は語にまとめる
TOP, BOTTOM = 40, 70  # ページの上端・下端からこの pt 以内は比べない (下はページ番号 "— 2 —" が約 50pt にある)


def tokens(doc):
    """本文と小さい文字の2つの列を返す. 各要素は [語, ページ番号, [矩形], 続き].
    続き: True なら次の英数字を同じ語に足す. "soft" なら行末のソフトハイフンで, 次の行の頭まで続く."""
    streams = {"body": [], "small": []}
    for pno, page in enumerate(doc):
        height = page.rect.height
        for block in page.get_text("rawdict")["blocks"]:
            for line in block.get("lines", []):
                if line["bbox"][1] < TOP or line["bbox"][3] > height - BOTTOM:
                    continue
                size = max(s["size"] for s in line["spans"])
                out = streams["body" if size >= 8.5 else "small"]
                for span in line["spans"]:
                    for c in span["chars"]:
                        ch, r = c["c"], pymupdf.Rect(c["bbox"])
                        last = out[-1] if out else None
                        if ch == SOFT_HYPHEN:
                            if last:
                                last[3] = "soft"
                        elif ch in SPACE:
                            if last:
                                last[3] = False
                        elif last and last[3] and WORD.match(ch) and WORD.match(last[0][-1]):
                            last[0] += ch
                            last[2].append(r)
                            last[3] = True
                        else:
                            out.append([ch, pno, [r], bool(WORD.match(ch))])
                # 改行は語の区切り. ただし行末のソフトハイフンは次の行に続く
                if out and out[-1][3] is True:
                    out[-1][3] = False
    return streams


def runs(toks):
    # 同じページ・同じ行の連続した矩形を1つにまとめる
    rects = []
    for _, pno, rs, *_ in toks:
        for r in rs:
            if rects and rects[-1][0] == pno and abs(rects[-1][1].y0 - r.y0) < 2 and r.x0 - rects[-1][1].x1 < 4:
                rects[-1][1].include_rect(r)
            else:
                rects.append([pno, pymupdf.Rect(r)])
    return rects


def mark(pages, a, b):
    sm = difflib.SequenceMatcher(None, [t[0] for t in a], [t[0] for t in b], autojunk=False)
    n_mark = n_del = 0
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        old_text = joined_text(a[i1:i2])
        if tag == "delete":
            # 消えた位置 = 新しい版で直後に来る語の左端
            _, pno, rs, *_ = b[min(j1, len(b) - 1)]
            # キャレットは点を中心に描かれるので, 点は語の左端・高さの中ほどに置く
            annot = pages[pno].add_caret_annot(pymupdf.Point(rs[0].x0, (rs[0].y0 + rs[0].y1) / 2))
            annot.set_colors(stroke=(0.85, 0.1, 0.1))
            annot.set_info(content=f"削除: {old_text}", title="diff")
            annot.update()
            n_del += 1
            continue
        by_page = {}
        for pno, rect in runs(b[j1:j2]):
            by_page.setdefault(pno, []).append(rect)
        for pno, rects in by_page.items():
            annot = pages[pno].add_highlight_annot(rects)
            annot.set_colors(stroke=(1.0, 0.85, 0.0))
            annot.set_info(content=f"旧: {old_text}" if tag == "replace" else "追加", title="diff")
            annot.update()
        n_mark += 1
    return n_mark, n_del


def joined_text(toks):
    # 英数字の語どうしの間だけ空白を入れる
    out = ""
    for t in toks:
        if out and WORD.match(out[-1]) and WORD.match(t[0][0]):
            out += " "
        out += t[0]
    return out


def main(old_path, new_path):
    old_doc, new_doc = pymupdf.open(old_path), pymupdf.open(new_path)
    pages = list(new_doc)  # 注釈を付ける間はページを保持する (一時オブジェクトだと注釈が外れる)
    old_t, new_t = tokens(old_doc), tokens(new_doc)
    n_mark = n_del = 0
    for key in ("body", "small"):
        m, d = mark(pages, old_t[key], new_t[key])
        n_mark, n_del = n_mark + m, n_del + d
    new = Path(new_path)
    old_rev = Path(old_path).stem.split("_")[-1]
    out = new.with_name(f"{new.stem}_diff-{old_rev}.pdf")
    new_doc.save(out)
    print(f"{out}: 変更・追加 {n_mark} か所, 削除 {n_del} か所")


if __name__ == "__main__":
    main(*sys.argv[1:3])

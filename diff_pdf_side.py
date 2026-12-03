"""2つの版の PDF を左右に並べ, 差分に印を付けた1本の PDF を作る .

    uv run --with pymupdf python diff_pdf_side.py 旧.pdf 新.pdf [出力.pdf] [--top=40] [--bottom=70] [--small=8.5]

左 (旧): 消えた語・変わった語に赤の取り消し線と薄い赤.
右 (新): 増えた語・変わった語に薄い青. 語が消えただけの位置には赤い ▲.
どちらも元の組版のまま. ページは同じ番号どうしを並べる (内容がずれても対応づけはしない).
比べる単位は和文が1字, 英数字が1語. 改行・空白・行末のハイフネーションは比べない.
図の中身は比べない.
--top / --bottom はページの上端・下端から比べない幅 (pt. ヘッダとページ番号を外す).
--small は本文と小さい文字 (表・キャプション・文献) を分ける文字サイズ (pt). 図表が動いても本文の差分が乱れないよう, 別々に比べる.
"""
import difflib
import re
import sys
from pathlib import Path

import pymupdf

SPACE = {" ", " ", " ", "　", "\t", "\n"}
SOFT_HYPHEN = "­"
WORD = re.compile(r"[0-9A-Za-zÀ-ɏ]")
RED, BLUE = (0.8, 0, 0), (0, 0.27, 0.8)
opt = {a.split("=")[0].lstrip("-"): float(a.split("=")[1]) for a in sys.argv[1:] if a.startswith("--")}
TOP, BOTTOM, SMALL = opt.get("top", 40), opt.get("bottom", 70), opt.get("small", 8.5)


def tokens(doc):
    """本文と小さい文字の2つの列. 各要素は [語, ページ番号, [矩形], 続き]."""
    streams = {"body": [], "small": []}
    for pno, page in enumerate(doc):
        height = page.rect.height
        for block in page.get_text("rawdict")["blocks"]:
            for line in block.get("lines", []):
                if line["bbox"][1] < TOP or line["bbox"][3] > height - BOTTOM:
                    continue
                out = streams["body" if max(s["size"] for s in line["spans"]) >= SMALL else "small"]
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
                # 行末は語の区切り. ただし語の直後の "-" で終わる行は, ハイフンを外して次の行の頭へ続ける
                # (LaTeX のハイフネーション. 行末で切れた "per-flow" のような複合語も1語になる)
                if len(out) > 1 and out[-1][0] == "-" and out[-1][1] == out[-2][1] and WORD.match(out[-2][0][-1]) and out[-2][3] is not False:
                    out.pop()
                    out[-1][3] = "soft"
                elif out and out[-1][3] is True:
                    out[-1][3] = False
    return streams


def runs(toks):
    """同じページ・同じ行で続く矩形を1つにまとめる."""
    rects = []
    for _, pno, rs, *_ in toks:
        for r in rs:
            if rects and rects[-1][0] == pno and abs(rects[-1][1].y0 - r.y0) < 2 and -1 < r.x0 - rects[-1][1].x1 < 4:
                rects[-1][1].include_rect(r)
            else:
                rects.append([pno, pymupdf.Rect(r)])
    return rects


def paint(doc, toks, color, strike):
    for pno, r in runs(toks):
        page = doc[pno]
        page.draw_rect(r, color=None, fill=color, fill_opacity=0.18, overlay=True)
        if strike:
            y = r.y0 + r.height * 0.55
            page.draw_line((r.x0, y), (r.x1, y), color=color, width=0.7)


def caret(doc, tok, color):
    _, pno, rs, *_ = tok
    x, y = rs[0].x0, rs[0].y1
    doc[pno].draw_polyline([(x - 2.2, y + 3), (x, y - 1), (x + 2.2, y + 3), (x - 2.2, y + 3)], color=color, fill=color, width=0.3)


def main(old_path, new_path, out_path=None):
    old_doc, new_doc = pymupdf.open(old_path), pymupdf.open(new_path)
    old_t, new_t = tokens(old_doc), tokens(new_doc)
    n = {"del": 0, "add": 0}
    for key in ("body", "small"):
        a, b = old_t[key], new_t[key]
        sm = difflib.SequenceMatcher(None, [t[0] for t in a], [t[0] for t in b], autojunk=False)
        for tag, i1, i2, j1, j2 in sm.get_opcodes():
            if tag == "equal":
                continue
            if i2 > i1:
                paint(old_doc, a[i1:i2], RED, strike=True)
                n["del"] += 1
            if j2 > j1:
                paint(new_doc, b[j1:j2], BLUE, strike=False)
                n["add"] += 1
            elif b:
                caret(new_doc, b[min(j1, len(b) - 1)], RED)
    out = pymupdf.open()
    head = 16
    for i in range(max(len(old_doc), len(new_doc))):
        rects = [doc[i].rect if i < len(doc) else None for doc in (old_doc, new_doc)]
        w = [r.width if r else next(x for x in rects if x).width for r in rects]
        h = max(r.height for r in rects if r)
        page = out.new_page(width=sum(w), height=h + head)
        for k, (doc, label, color) in enumerate(((old_doc, f"旧: {Path(old_path).name}  (赤の取り消し線 = 消えた・変わる前)", RED),
                                                 (new_doc, f"新: {Path(new_path).name}  (青 = 増えた・変わった後, ▲ = ここから消えた)", BLUE))):
            x0 = sum(w[:k])
            page.insert_text((x0 + 12, 11), f"{label}  {i + 1} ページ", fontsize=7, fontname="japan", color=color)
            if rects[k]:
                page.show_pdf_page(pymupdf.Rect(x0, head, x0 + w[k], head + rects[k].height), doc, i)
        page.draw_line((w[0], 0), (w[0], h + head), color=(0.6, 0.6, 0.6), width=0.5)
    out_path = out_path or str(Path(new_path).with_name(Path(new_path).stem + "_side.pdf"))
    out.save(out_path, deflate=True, garbage=3)
    print(f"{out_path}: {len(out)} ページ, 消えた・変わる前 {n['del']} か所, 増えた・変わった後 {n['add']} か所")


if __name__ == "__main__":
    main(*[a for a in sys.argv[1:] if not a.startswith("--")][:3])

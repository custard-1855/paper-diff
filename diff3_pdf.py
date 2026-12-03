"""3つの版を比べ, 今の版の写しに色分けした差分の印を付ける.

    uv run --with pymupdf python diff3_pdf.py <前回見せた版.pdf> <送った版 (手のハイライト付き).pdf> <今の版.pdf> <出力.pdf> [--hide-sent] [--no-del] [--no-comment] [--no-legend] [--legend-note] [--sentence] [--min=N] [--one-color[=yellow|orange|blue]] [--list=候補.yml] [--only=一覧.yml] [--note=文] [--exclude=別の印付き.pdf] [--drop=一覧.yml]

色: 黄 = 送った版でハイライト済みの変更, 橙 = 送った版に入っていたがハイライトが無かった変更,
    青 = 送った後の変更. キャレットは削除 (橙 = 送る前, 青 = 送った後).
各ハイライトの注釈 (コメント) に, 変わった箇所を含む文の「旧」と「新」を入れる. 橙と黄の旧は前回見せた版, 青の旧は送った版.
--hide-sent は黄を, --no-del はキャレットを, --no-comment はコメントを, --no-legend は1ページ目の凡例を出さない.
--legend-note は各色の最初のハイライトのコメントに, その色の意味を入れる (凡例の代わり).
--sentence は本文を文の単位で選び, 節 (読点か文末まで) の単位で塗る: 変わった語 (消えた語を含む) が --min=N (既定 5) 語以上ある文,
または数字が変わった文について, 変更のある節だけを節ごと塗る (続く節は1つにまとめる). それより小さい言い換えだけの文には印を付けない.
表・キャプション・文献は語の単位のまま. 節の色は 青 > 橙 > 黄 の順. 文ごと消えた箇所には印が付かない (件数だけ標準出力に出す).
--one-color は出す印をすべて同じ色 (既定は黄) で塗る. 区別 (送る前か後か) はコメントの見出しにだけ残り, --sentence では区別の違う節も続いていれば1つにまとめる.
--legend-note のコメントは1つになる.
--list は付ける印の候補を YAML に書き出す (印ごとに ページ, 塗る文字列 text, 同じ文字列の何個目か n, 新旧の文. 消えた文は標準出力に出す).
--only は一覧 (--list の出力に main: true/false と why を書き足したもの) を読み, main: true の印だけを付ける (主な変更だけの版).
--exclude は, 別の PDF (今の版と同じ組版. 例: 対応 PDF) のハイライトと面積の半分以上が重なる印を付けない (件数を標準出力に出す). 複数回書ける.
--drop は一覧で drop: true の印を付けない (--exclude が位置で拾えない, 同じ変更の印を手で外す. 例: 英文要旨).
--note は --one-color と --legend-note で入れる色の意味の文を差し替える.
印は text と n で照らし合わせるので, --list と --only は他のオプションを同じにして使う. 一覧にあって今の版に無い印は標準出力に出す.
比べ方 (語の単位, 本文と小さい文字の分け方) は diff_pdf.py と同じ. 図の中身は比べない.
"""
import difflib
import sys
from pathlib import Path

import pymupdf

sys.path.insert(0, str(Path(__file__).parent))
from diff_pdf import joined_text, runs, tokens  # noqa: E402

YELLOW, ORANGE, BLUE = (1.0, 0.85, 0.0), (1.0, 0.55, 0.2), (0.45, 0.75, 1.0)
HIDE = {YELLOW} if "--hide-sent" in sys.argv else set()
NO_DEL = "--no-del" in sys.argv
NO_COMMENT = "--no-comment" in sys.argv
NO_LEGEND = "--no-legend" in sys.argv
LEGEND_NOTE = "--legend-note" in sys.argv
SENTENCE = "--sentence" in sys.argv
ONE = next((a.partition("=")[2] or "yellow" for a in sys.argv if a.split("=")[0] == "--one-color"), None)
PAINT = {"yellow": YELLOW, "orange": ORANGE, "blue": BLUE}[ONE] if ONE else None  # 統一する色. None なら区別ごとの色
LIST_PATH = next((a.partition("=")[2] for a in sys.argv if a.startswith("--list=")), None)
ONLY_PATH = next((a.partition("=")[2] for a in sys.argv if a.startswith("--only=")), None)
ONLY = None  # 付ける印の (text, n). None ならすべて付ける
if ONLY_PATH:
    import yaml
    ONLY = {(e["text"], e["n"]) for e in yaml.safe_load(Path(ONLY_PATH).read_text()) if e.get("main")}
NOTE = next((a.partition("=")[2] for a in sys.argv if a.startswith("--note=")), None)
EXCLUDE_PATH = ", ".join(a.partition("=")[2] for a in sys.argv if a.startswith("--exclude="))
EXCLUDE = {}  # ページ番号 -> 付けない範囲の矩形
for _path in filter(None, EXCLUDE_PATH.split(", ")):
    for _pno, _page in enumerate(pymupdf.open(_path)):
        for _a in _page.annots() or []:
            if _a.type[1] == "Highlight":
                _v = _a.vertices
                EXCLUDE.setdefault(_pno, []).extend(pymupdf.Quad(_v[i:i + 4]).rect for i in range(0, len(_v), 4))
EXCLUDED = [0]
DROP_PATH = next((a.partition("=")[2] for a in sys.argv if a.startswith("--drop=")), None)
DROP = set()  # 付けない印の (text, n)
if DROP_PATH:
    import yaml
    DROP = {(e["text"], e["n"]) for e in yaml.safe_load(Path(DROP_PATH).read_text()) if e.get("drop")}
CANDS, SEEN, KIND = [], {}, ["body"]  # 印の候補, 同じ文字列を数える, 今比べている列
MIN = next((int(a.split("=")[1]) for a in sys.argv if a.startswith("--min=")), 5)
MEANING = {
    YELLOW: "黄色のハイライト: お送りした版でハイライトを付けていた変更です.",
    ORANGE: "オレンジのハイライト: お送りした版に入っていたのに, ハイライトを付けていなかった変更です.",
    BLUE: "青のハイライト: お送りした後に変更した箇所です.",
}
LABEL = {YELLOW: "送付版でハイライト済み", ORANGE: "送付版でハイライトなし", BLUE: "送付後の変更"}
OLD_NAME = {YELLOW: "前回の版", ORANGE: "前回の版", BLUE: "送付版"}
ONE_MEANING = ("ハイライト: お送りした版でハイライトを付けていなかった変更と, お送りした後に変更した箇所です." if HIDE
               else "ハイライト: 前回の版から変更した箇所です.")
if ONLY is not None:
    ONE_MEANING = ("ハイライト: お送りした版でハイライトを付けていなかった変更と, お送りした後に変更した箇所のうち, 主な変更です"
                   if HIDE else "ハイライト: 前回の版からの主な変更です") + " (細かい言い換えと語の統一は除いています)."
if NOTE:
    ONE_MEANING = NOTE
SPAN, LIMIT = 90, 260  # 文の端を探す語数の上限, コメントに入れる字数の上限


def highlighted(doc, toks):
    """送った版の各語が手のハイライトに覆われているか (字の矩形の中心が注釈の四辺形に入る字が半分以上)."""
    quads = {}
    for pno, page in enumerate(doc):
        for a in page.annots() or []:
            if a.type[1] == "Highlight":
                v = a.vertices
                quads.setdefault(pno, []).extend(pymupdf.Quad(v[i:i + 4]).rect for i in range(0, len(v), 4))
    out = []
    for _, pno, rs, *_ in toks:
        hit = sum(any(q.contains((r.tl + r.br) / 2) for q in quads.get(pno, [])) for r in rs)
        out.append(hit * 2 >= len(rs))
    return out


def is_end(toks, i):
    """i 番目の語が文末か. 和文の句点, または小数点・頭文字のピリオドでない "."."""
    w = toks[i][0]
    if w == "．":
        return True
    if w != ".":
        return False
    nxt = toks[i + 1][0] if i + 1 < len(toks) else ""
    prev = toks[i - 1][0] if i else ""
    return not nxt[:1].isdigit() and len(prev) > 1


def sentence(toks, a, b):
    """toks[a:b] を含む文 (前後の文末まで広げる. 表や文献では SPAN 語で打ち切る)."""
    if not toks:
        return ""
    lo, hi = min(a, len(toks) - 1), max(b, a)
    for _ in range(SPAN):
        if lo == 0 or is_end(toks, lo - 1):
            break
        lo -= 1
    for _ in range(SPAN):
        if hi >= len(toks) or (hi > a and is_end(toks, hi - 1)):
            break
        hi += 1
    text = joined_text(toks[lo:hi])
    return text if len(text) <= LIMIT else text[:LIMIT] + "…"


def comment(color, tag, old, i1, i2, cur, j1, j2):
    new_s, old_s = sentence(cur, j1, j2), sentence(old, i1, i2)
    part = joined_text(cur[j1:j2])
    if tag == "insert":
        head = f"追加: 「{part}」"
    else:
        head = f"変更: 「{joined_text(old[i1:i2])}」→「{part}」"
    return f"[{LABEL[color]}] {head}\n旧 ({OLD_NAME[color]}): {old_s}\n新: {new_s}"


def caret(pages, tok, color, text):
    if NO_DEL:
        return False
    _, pno, rs, *_ = tok
    a = pages[pno].add_caret_annot(pymupdf.Point(rs[0].x0, (rs[0].y0 + rs[0].y1) / 2))
    a.set_colors(stroke=tuple(c * 0.85 for c in PAINT or color))
    a.set_info(content=text, title="diff")
    a.update()
    return True


def highlight(pages, toks, color, text, count, info=None):
    if color in HIDE:
        return
    key = joined_text(toks)
    SEEN[key] = SEEN.get(key, 0) + 1
    CANDS.append({"page": toks[0][1] + 1, "kind": KIND[0], "label": LABEL[color], "text": key, "n": SEEN[key],
                  **(info or {"note": text})})
    if (ONLY is not None and (key, SEEN[key]) not in ONLY) or (key, SEEN[key]) in DROP:
        return
    by_page = {}
    for pno, rect in runs(toks):
        by_page.setdefault(pno, []).append(rect)
    if EXCLUDE:
        area = lambda r: max(r.width, 0) * max(r.height, 0)
        total = sum(area(r) for rects in by_page.values() for r in rects)
        over = sum(area(r & x) for pno, rects in by_page.items() for r in rects for x in EXCLUDE.get(pno, []) if r.intersects(x))
        if over * 2 >= total:
            EXCLUDED[0] += 1
            return
    for pno, rects in by_page.items():
        a = pages[pno].add_highlight_annot(rects)
        a.set_colors(stroke=PAINT or color)
        a.set_info(content="" if NO_COMMENT else text, title="diff")
        a.update()
    count["mark", color] += 1


def mark(pages, prev, sent, cur, sent_hl, count):
    words = lambda ts: [t[0] for t in ts]
    # 送った版 → 今の版
    after, to_sent, after_del = set(), {}, set()
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, words(sent), words(cur), autojunk=False).get_opcodes():
        if tag == "equal":
            to_sent.update({j1 + k: i1 + k for k in range(j2 - j1)})
        elif tag == "delete":
            after_del.add(j1)
            count["del", BLUE] += caret(pages, cur[min(j1, len(cur) - 1)], BLUE, f"[{LABEL[BLUE]}] 削除: {joined_text(sent[i1:i2])}")
        else:
            after.update(range(j1, j2))
            highlight(pages, cur[j1:j2], BLUE, comment(BLUE, tag, sent, i1, i2, cur, j1, j2), count)
    # 前回の版 → 今の版 (送る前の変更だけを残す)
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, words(prev), words(cur), autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        if tag == "delete":
            if j1 not in after_del and j1 not in after:
                count["del", ORANGE] += caret(pages, cur[min(j1, len(cur) - 1)], ORANGE, f"[{LABEL[ORANGE]}] 削除: {joined_text(prev[i1:i2])}")
            continue
        group, color = [], None
        for j in list(range(j1, j2)) + [None]:
            c = None if j is None or j in after else (YELLOW if sent_hl[to_sent[j]] else ORANGE)
            if c != color and group:
                highlight(pages, group, color, comment(color, tag, prev, i1, i2, cur, j1, j2), count)
                group = []
            color = c
            if c:
                group.append(cur[j])


def has_digit(toks):
    return any(ch.isdigit() for t in toks for ch in t[0])


def is_cut(toks, i):
    """i 番目の語で節が切れるか (文末か読点)."""
    if is_end(toks, i):
        return True
    w = toks[i][0]
    nxt = toks[i + 1][0] if i + 1 < len(toks) else ""
    return w == "，" or (w == "," and not nxt[:1].isdigit())


def mark_sentence(pages, prev, sent, cur, sent_hl, count):
    """文の単位で選び, 節の単位で塗る (--sentence). 色ごとに, 変わった語の数と, 数字が変わったかを数える."""
    words = lambda ts: [t[0] for t in ts]
    n = len(cur)
    sstart, cstart, s, c = [], [], 0, 0  # 各語が属する文・節の先頭
    for j in range(n):
        sstart.append(s)
        cstart.append(c)
        if is_cut(cur, j):
            c = j + 1
        if is_end(cur, j):
            s = j + 1
    num, digit = {}, set()  # (節の先頭, 色) -> 語数, 数字が変わった (節の先頭, 色)
    gone = 0
    to_prev = {}

    def old_of(old, mapping, lo, hi):
        """今の版の文 cur[lo:hi] にあたる旧い版の文 (変わっていない語の対応から探す)."""
        idx = [mapping[j] for j in range(lo, hi) if j in mapping]
        return sentence(old, idx[0], idx[-1] + 1) if idx else ""

    def add(j, color, k, toks):
        key = (cstart[min(j, n - 1)], color)
        num[key] = num.get(key, 0) + k
        if has_digit(toks):
            digit.add(key)

    def deleted(j1, color, old):
        nonlocal gone
        # 文の先頭で文末まで消えたものは, 消えた文. 今の版に塗る場所が無い
        if (j1 >= n or sstart[j1] == j1) and is_end(old, len(old) - 1):
            gone += 1
            if LIST_PATH:
                print(f"消えた文 ({LABEL[color]}, {cur[min(j1, n - 1)][1] + 1}ページ): {joined_text(old)}")
        else:
            add(j1, color, len(old), old)

    after, to_sent, after_del = set(), {}, set()
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, words(sent), words(cur), autojunk=False).get_opcodes():
        if tag == "equal":
            to_sent.update({j1 + k: i1 + k for k in range(j2 - j1)})
        elif tag == "delete":
            after_del.add(j1)
            deleted(j1, BLUE, sent[i1:i2])
        else:
            after.update(range(j1, j2))
            for j in range(j1, j2):
                add(j, BLUE, 1, [cur[j]])
            add(j1, BLUE, 0, sent[i1:i2])
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, words(prev), words(cur), autojunk=False).get_opcodes():
        if tag == "equal":
            to_prev.update({j1 + k: i1 + k for k in range(j2 - j1)})
            continue
        if tag == "delete":
            if j1 not in after_del and j1 not in after:
                deleted(j1, ORANGE, prev[i1:i2])
            continue
        for j in range(j1, j2):
            if j not in after:
                col = YELLOW if sent_hl[to_sent[j]] else ORANGE
                add(j, col, 1, [cur[j]])
                add(j, col, 0, prev[i1:i2])
    clauses = {}  # 文の先頭 -> [(節の先頭, 節の終わり)]
    for j in range(n):
        cs = clauses.setdefault(sstart[j], [])
        if cs and cs[-1][0] == cstart[j]:
            cs[-1][1] = j + 1
        else:
            cs.append([cstart[j], j + 1])
    order = (BLUE, ORANGE, YELLOW)
    changed = lambda c0, color: num.get((c0, color), 0) > 0 or (c0, color) in digit
    skipped = 0
    for s0 in sorted(clauses):
        cs = clauses[s0]
        # 文として印を付ける色: 変わった語が MIN 語以上, または数字が変わった
        ok = [color for color in order
              if sum(num.get((c0, color), 0) for c0, _ in cs) >= MIN or any((c0, color) in digit for c0, _ in cs)]
        if not ok:
            skipped += any(changed(c0, color) for c0, _ in cs for color in order)
            continue
        # 変わった節だけを塗る. 同じ色で続く節は1つにまとめる
        # 色を統一するときは, 出す区別どうしを同じ色とみてまとめる (件数と見出しは先頭の節の区別)
        same = lambda a, b: a == b or bool(PAINT and a and b)
        run, run_color = None, None
        for c0, c1 in cs + [[None, None]]:
            color = next((x for x in ok if c0 is not None and changed(c0, x) and not (PAINT and x in HIDE)), None)
            if run and not same(color, run_color):
                info = {"new": joined_text(cur[s0:cs[-1][1]]), "old_prev": old_of(prev, to_prev, s0, cs[-1][1]),
                        "old_sent": old_of(sent, to_sent, s0, cs[-1][1])}
                highlight(pages, cur[run[0]:run[1]], run_color, f"[{LABEL[run_color]}] この節に変更", count, info)
                run = None
            if run:
                run[1] = c1
            elif color:
                run, run_color = [c0, c1], color
            else:
                run_color = None
    return skipped, gone


def legend_note(pages):
    """各色で最初 (ページ, 段, 上から) のハイライトのコメントの先頭に, 色の意味を入れる."""
    first = {}
    meaning = {PAINT: ONE_MEANING} if PAINT else MEANING
    for pno, page in enumerate(pages):
        for a in page.annots() or []:
            if a.type[1] != "Highlight" or a.info["title"] != "diff":
                continue
            color = min(meaning, key=lambda c: sum(abs(x - y) for x, y in zip(c, a.colors["stroke"])))
            pos = (pno, a.rect.x0 >= 297, a.rect.y0, a.rect.x0)
            if color not in first or pos < first[color][0]:
                first[color] = (pos, pno, a.xref)
    for color, (_, pno, xref) in first.items():
        a = pages[pno].load_annot(xref)
        rest = a.info["content"]
        a.set_info(content=meaning[color] + ("\n" + rest if rest else ""), title="diff")
        a.update()


def main(prev_path, sent_path, cur_path, out_path):
    prev_doc, sent_doc, cur_doc = (pymupdf.open(p) for p in (prev_path, sent_path, cur_path))
    pages = list(cur_doc)
    prev_t, sent_t, cur_t = tokens(prev_doc), tokens(sent_doc), tokens(cur_doc)
    count = {(k, c): 0 for k in ("mark", "del") for c in LABEL}
    for key in ("body", "small"):
        KIND[0] = key
        args = (pages, prev_t[key], sent_t[key], cur_t[key], highlighted(sent_doc, sent_t[key]), count)
        if SENTENCE and key == "body":
            skipped, gone = mark_sentence(*args)
            print(f"文の単位: 小さい変更だけで印を付けなかった文 {skipped}, 文ごと消えた箇所 {gone} (--min={MIN})")
        else:
            mark(*args)
    if not NO_LEGEND:
        # 凡例 (1ページ目の上の余白)
        x = 40
        for color, text in ({PAINT: "変更"} if PAINT else LABEL).items():
            if color in HIDE and not PAINT:
                continue
            pages[0].draw_rect(pymupdf.Rect(x, 14, x + 14, 22), color=None, fill=color)
            pages[0].insert_text((x + 18, 21.5), text, fontsize=7, fontname="japan")
            x += 18 + 7 * len(text) + 14
        note = ("" if NO_COMMENT else "各ハイライトのコメントに旧と新の文. ") + "図の中身は比べていない" + ("" if NO_DEL else ". ^ は削除")
        pages[0].insert_text((x, 21.5), note, fontsize=7, fontname="japan")
    if LEGEND_NOTE:
        legend_note(pages)
    cur_doc.save(out_path)
    if LIST_PATH:
        import yaml
        Path(LIST_PATH).write_text(yaml.safe_dump(CANDS, allow_unicode=True, sort_keys=False, width=10000))
        print(f"{LIST_PATH}: 候補 {len(CANDS)} 件")
    if EXCLUDE_PATH:
        print(f"{EXCLUDE_PATH} の印と重なり, 付けなかった印: {EXCLUDED[0]} か所")
    if ONLY is not None:
        for text, k in sorted(ONLY - {(c["text"], c["n"]) for c in CANDS}):
            print(f"一覧にあるが今の版に無い印: {text} (n={k})")
    for color, text in LABEL.items():
        print(f"{text}: 変更・追加 {count['mark', color]} か所, 削除 {count['del', color]} か所")
    print(out_path)


if __name__ == "__main__":
    main(*[a for a in sys.argv[1:] if not a.startswith("--")][:4])

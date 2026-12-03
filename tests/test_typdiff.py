"""papers/typdiff.py: 印を付けたソースが期待どおりで, Typst として組めること."""
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import typdiff  # noqa: E402
from typdiff import HEADER, Ctx, diff_source, parse  # noqa: E402


def run(old, new, **kw):
    ctx = Ctx(labels=kw.pop("labels", set()), **kw)
    out = diff_source(old, new, ctx)
    assert out.startswith(HEADER)
    return out[len(HEADER):], ctx


def test_same_source_has_no_marks():
    src = "= 序論 <sec>\n\n本文 @key である. $x_f$ と `raw` と #footnote[注 [1]].\n"
    out, ctx = run(src, src)
    assert out == src and (ctx.n_add, ctx.n_del) == (0, 0)


def test_rewrapped_lines_are_not_a_change():
    out, ctx = run("alpha beta\ngamma\n", "alpha\nbeta gamma\n")
    assert "diff-" not in out


def test_word_and_number_are_whole_units():
    out, _ = run("Score is 12.34% on the first box here.\n", "Score is 12.50% on the first box there.\n")
    assert "#diff-del[12.34%];#diff-add[12.50%];" in out
    assert "#diff-del[here];#diff-add[there];" in out


def test_japanese_small_matches_are_absorbed():
    out, ctx = run("明日は雨になる可能性がある.\n", "明日は晴れうることを示す.\n")
    assert (ctx.n_add, ctx.n_del) == (1, 1)  # 細切れにしない


def test_change_inside_footnote_and_table_cell():
    old = "#figure(table(columns: 2, [条件], [値]), caption: [旧い説明.]) <tab>\n\n文#footnote[古い注.].\n"
    new = "#figure(table(columns: 2, [条件], [値]), caption: [新しい説明.]) <tab>\n\n文#footnote[新しい注.].\n"
    out, _ = run(old, new)
    assert "caption: [#diff-del[旧];#diff-add[新し];い説明.]) <tab>" in out
    assert "#footnote[#diff-del[古];#diff-add[新し];い注.]" in out


def test_added_table_cells_are_marked_and_removed_ones_noted():
    out, ctx = run("#table([a], [b], [c])\n", "#table([a], [x], [y], [c])\n")
    assert "#table([a], [#diff-del[b];#diff-add[x];], [#diff-add[y];], [c])" in out
    out, ctx = run("#table([a], [b], [c])\n", "#table([a], [c])\n")
    assert "diff-" not in out and any("消えたセル" in n for n in ctx.notes)


def test_removed_figure_heading_and_dangling_ref():
    old = "= 旧見出し <sec-old>\n\n#figure(image(\"a.svg\"), caption: [図.]) <fig-old>\n\n@fig-old と @kept を見よ.\n"
    out, _ = run(old, "残る文.\n", labels={"kept"})
    assert "<fig-old>" not in out and "<sec-old>" not in out
    assert "(図表を削除)" in out and "\\@fig-old" in out and " @kept" in out
    assert "\n= " not in out and not out.startswith("=")  # 消えた見出しは見出しにしない


def test_removed_display_math_becomes_inline():
    out, _ = run("式は\n\n$ a = b $ <eq>\n\nである.\n", "式はである.\n")
    assert "$a = b$" in out and "<eq>" not in out


def test_heading_stays_at_line_start_after_a_deletion():
    out, _ = run("前の文. 消える文.\n== 節\n", "前の文.\n== 節\n")
    assert "\n== 節" in out


def test_guard_escapes_list_marker_at_block_start():
    assert typdiff.guard("- 5 個") == "\\- 5 個"
    assert typdiff.guard("3. 節") == "3\\. 節"
    assert typdiff.guard("-5 と a - b") == "-5 と a - b"


def test_parser_keeps_brackets_strings_and_comments_apart():
    toks = parse('#link("https://example.com/a]b")[文 [入れ子] // 注\n] 後 // コメント\n次')
    assert toks[0].name == "#link" and len(toks[0].bodies) == 1
    assert "コメント" not in "".join(t.src for t in toks[1:])


@pytest.mark.skipif(not shutil.which("typst"), reason="typst が無い")
def test_marked_source_compiles(tmp_path):
    old = (
        "= 旧い章 <sec-a>\n\n本文は *強い* 語と $x^2$ を含む. @sec-a を見よ#footnote[注 1.].\n\n"
        "$ y = a x $ <eq-a>\n\n- 項目 1\n- 項目 2\n\n"
        "#figure(table(columns: 2, [a], [b], [c], [d]), caption: [表の説明.]) <tab-a>\n\n== 消える節 <sec-gone>\n\n@sec-gone と @eq-a.\n"
    )
    new = (
        "= 新しい章 <sec-a>\n\n本文は *とても強い* 語と $x^3$ を含む. @sec-a を見よ#footnote[注 2 [改].].\n\n"
        "$ y = a x + b $ <eq-b>\n\n- 項目 1\n- 項目 3\n+ 番号付き\n\n"
        "#figure(table(columns: 2, [a], [b], [c], [e], [f], [g]), caption: [表の新しい説明.]) <tab-a>\n\n@eq-b と @tab-a.\n"
    )
    for del_code in (True, False):
        ctx = Ctx(labels=typdiff.labels_of(parse(new), set()), del_code=del_code)
        (tmp_path / "_diff.typ").write_text(typdiff.DEFS)
        (tmp_path / "main.typ").write_text("#set heading(numbering: \"1.\")\n#set math.equation(numbering: \"(1)\")\n" + diff_source(old, new, ctx))
        done = subprocess.run(["typst", "compile", "main.typ"], cwd=tmp_path, capture_output=True, text=True)
        assert done.returncode == 0, done.stderr
        assert ctx.n_add and ctx.n_del

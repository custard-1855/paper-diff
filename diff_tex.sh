#!/bin/sh
# LaTeX の原稿 2 本 (前の版と新しい版) から, 変更箇所に印を付けた差分 PDF を作る.
# 追加した文は青, 削除した文は赤の取り消し線で, 新しい版の本文中に出る.
#
# 使い方 (macOS / Linux のターミナルで):
#     sh diff_tex.sh 前の版.tex 新しい版.tex
#   → 新しい版と同じフォルダに <新しい版>_diff.pdf ができる.
#   前の版は git のコミット (タグ, ブランチでもよい) でも渡せる. 新しい版と同じ名前のファイルを, そのコミットから取り出して比べる:
#     sh diff_tex.sh HEAD~1 新しい版.tex
#
# 用意するもの (最初に 1 回):
#   - LaTeX (TeX Live / MacTeX / TinyTeX のどれか). 新しい版がふつうに PDF にできる状態であること.
#   - latexdiff と ulem.  TeX Live / MacTeX の全部入りなら入っている.
#     TinyTeX なら:  tlmgr install latexdiff ulem latexmk
#   - 和文の原稿は LuaLaTeX (LuaTeX-ja) のものに対応する. 自動で lualatex で組む. lua-ul も入れておく:  tlmgr install lua-ul
#     (pLaTeX / upLaTeX の原稿には対応していない.)
#   Overleaf の中では動かない. Overleaf の原稿は Menu → Source で落として展開し, その中の .tex を渡す.
#
# 置き場所の決まり:
#   - 新しい版は, いつも組んでいるフォルダに置いたまま渡す (クラスファイル, 図, .bib をそこから読むため).
#   - 前の版は .tex が 1 本あればよい. どこに置いてあってもよい.
#   - 本文を \input / \include で分けている原稿は, 前の版もフォルダごと残しておき, 先頭に FLATTEN=1 を付ける:
#         FLATTEN=1 sh diff_tex.sh old/main.tex new/main.tex
#
# 知っておくこと:
#   - 削除した文が紙面に入るので, 行やページの割り付けは提出する PDF とずれる.
#   - 表の行を増減すると, 印を付けたままでは組めないことがある. そのときは表の中だけ印を付けずに組み直す (その旨を表示する).
#   - 文献リストの中身は比べない. 本文の \cite が変われば, その場所に印が付く.
#   - 図の中身は比べない.
set -eu

[ $# -eq 2 ] || { sed -n '2,8p' "$0" | sed 's/^# \{0,1\}//' >&2; exit 2; }
old=$1
new=$2
[ -f "$new" ] || { echo "新しい版が見つからない: $new" >&2; exit 1; }
tmp=
trap '[ -z "$tmp" ] || rm -rf "$tmp"' EXIT
if [ ! -f "$old" ]; then
  # 前の版がファイルでなければ, 新しい版のあるリポジトリのコミットとして読む.
  newdir=$(cd "$(dirname "$new")" && pwd)
  git -C "$newdir" rev-parse --verify --quiet "$old^{commit}" >/dev/null 2>&1 \
    || { echo "前の版がファイルでもコミットでもない: $old" >&2; exit 1; }
  # そのコミットで場所が違うときは, パスの後ろ側が同じ場所を探す (papers/x/latex → x/latex → latex).
  p=$(git -C "$newdir" rev-parse --show-prefix)
  p=${p%/}
  base=$(basename "$new")
  until git -C "$newdir" cat-file -e "$old:${p:+$p/}$base" 2>/dev/null; do
    case $p in
      */*) p=${p#*/} ;;
      ?*) p= ;;
      *) echo "$old に $base が見つからない. 前の版を .tex で渡すこと." >&2; exit 1 ;;
    esac
  done
  tmp=$(mktemp -d "${TMPDIR:-/tmp}/diff_tex.XXXXXX")
  if [ -n "$p" ]; then
    git -C "$(git -C "$newdir" rev-parse --show-toplevel)" archive "$old" "$p" | tar -x -C "$tmp"
  else
    git -C "$(git -C "$newdir" rev-parse --show-toplevel)" archive "$old" | tar -x -C "$tmp"
  fi
  old=$tmp/${p:+$p/}$base
fi

# Quarto が入れた TinyTeX (macOS) は PATH に無いことがあるので探す.
[ -d "$HOME/Library/TinyTeX/bin/universal-darwin" ] && PATH="$HOME/Library/TinyTeX/bin/universal-darwin:$PATH"
for cmd in latexdiff latexmk; do
  command -v "$cmd" >/dev/null 2>&1 || { echo "$cmd が無い. TinyTeX なら: tlmgr install latexdiff ulem latexmk" >&2; exit 1; }
done

old=$(cd "$(dirname "$old")" && pwd)/$(basename "$old")
cd "$(dirname "$new")"
new=$(basename "$new")
out=${new%.tex}_diff
log=$out.build.log
flatten=${FLATTEN:+--flatten}
if [ -n "$flatten" ]; then
  # --flatten は .bbl があると文献リストまで展開する. 前の版に .bbl が無いと文献リスト全体が追加に見えるので,
  # 新しい版は .tex だけの写しを比べる.
  [ -n "$tmp" ] || tmp=$(mktemp -d "${TMPDIR:-/tmp}/diff_tex.XXXXXX")
  mkdir "$tmp/_new"
  find . -name '*.tex' ! -name '*_diff.tex' | tar -cf - -T - | tar -xf - -C "$tmp/_new"
  cmp=$tmp/_new/$new
else
  cmp=$new
fi
# 組むエンジン. 和文 (LuaTeX-ja) の原稿は lualatex, それ以外は pdflatex. ENGINE=xelatex のように指定もできる.
if [ -z "${ENGINE:-}" ]; then
  if grep -q -E 'luatexja|ltjs|bxjs|fontspec' "$new"; then ENGINE=lualatex; else ENGINE=pdflatex; fi
fi
case $ENGINE in
  pdflatex) engine=-pdf ;;
  lualatex) engine=-lualatex ;;
  xelatex) engine=-xelatex ;;
  *) echo "ENGINE は pdflatex / lualatex / xelatex のどれか (platex, uplatex には対応していない)." >&2; exit 1 ;;
esac
# 取り消し線. ulem の \sout は和文の途中で行を折れず, 長い削除が段からはみ出す.
# lualatex で lua-ul があれば, 行を折れる \strikeThrough を使う (和文の原稿なら入れておく: tlmgr install lua-ul).
strike='\\sout'
if [ "$ENGINE" = lualatex ] && kpsewhich lua-ul.sty >/dev/null 2>&1; then
  strike='\\RequirePackage{lua-ul}\\strikeThrough'
elif [ "$ENGINE" = lualatex ]; then
  echo "注: lua-ul が無いので, 和文の長い削除は段からはみ出すことがある (tlmgr install lua-ul)."
fi

if [ "$strike" = '\\sout' ]; then
  del_def='\\providecommand{\\DIFdel}[1]{{\\protect\\color[rgb]{0.8,0,0}\\sout{#1}}}'
else
  del_def='\\RequirePackage{lua-ul}\\providecommand{\\DIFdel}[1]{{\\protect\\color[rgb]{0.8,0,0}\\strikeThrough{#1}}}'
fi
mark() {
  # 追加は latexdiff の既定 (青の波線) から波線を外し, 色を少し暗くする.
  # shellcheck disable=SC2086
  latexdiff $flatten --encoding=utf8 -t UNDERLINE "$@" "$old" "$cmp" 2>"$log" \
    | sed -e 's|\\providecommand{\\DIFadd}\[1\]{.*} %DIF PREAMBLE|\\providecommand{\\DIFadd}[1]{{\\protect\\color[rgb]{0,0.27,0.8}#1}} %DIF PREAMBLE|' \
          -e 's|\\providecommand{\\DIFdel}\[1\]{.*} %DIF PREAMBLE|'"$del_def"' %DIF PREAMBLE|' \
    > "$out.tex"
  [ -s "$out.tex" ] || { cat "$log" >&2; exit 1; }
  latexmk "$engine" -interaction=nonstopmode -halt-on-error "$out.tex" >"$log" 2>&1
}

if ! mark; then
  echo "表の中に印を付けると組めなかったので, 表 (tabular) は新しい版をそのまま出す."
  latexmk -C "$out.tex" >/dev/null 2>&1 || true
  if ! mark --config 'PICTUREENV=(?:picture|DIFnomarkup|tabular)[\w\d*@]*'; then
    tail -30 "$log" >&2
    echo "組めなかった. 新しい版そのものが組めるかを先に確かめること. 印を付けたソース: $(pwd)/$out.tex, ログ: $(pwd)/$log" >&2
    exit 1
  fi
fi
n_add=$(grep -v 'DIF PREAMBLE' "$out.tex" | grep -c '\\DIFaddbegin' || true)
n_del=$(grep -v 'DIF PREAMBLE' "$out.tex" | grep -c '\\DIFdelbegin' || true)
latexmk -c "$out.tex" >/dev/null 2>&1 || true
rm -f "$out.tex" "$out.bbl" "$log"
echo "$(pwd)/$out.pdf  (追加のある行 $n_add, 削除のある行 $n_del)"

"""Typst の原稿を前の版とソースで比べ, 追加を青, 削除を赤の取り消し線で組み込んだ差分 PDF を作る.

    python typdiff.py <前の版> [--dir <原稿のディレクトリ>] [--new <コミット>] [-o 出力.pdf]

標準ライブラリだけで動く (Python 3.10 以上). 組むのに typst が要る (無ければ Quarto 同梱のものを使う).

<前の版> は git のコミット (タグ, ブランチでもよい) か, 前の版の原稿ディレクトリ.
新しい版は既定で作業ツリー. --dir は原稿のディレクトリ (既定はカレント).
前の版で原稿の場所が違うときは, パスの後ろ側が同じ場所を探す (papers/x → x). 見つからなければ --old-dir で渡す.
出力は既定で <原稿>/review/main_diff-<前の版>.pdf.

比べるのは main.typ, front.typ, sections/*.typ (--files で替えられる). テンプレート (ieice.typ など) と図の中身は比べない.
比べる単位は和文が1字, 英数字が1語, 数値は1個. 改行の位置だけの違いは差分にしない.
削除した文が紙面に入るので, 行やページの割り付けは実物とずれる. 実物の組版のまま印を付けるには diff_pdf.py か diff_pdf_side.py を使う.

印の付き方:
- 本文, 見出し, 表のセル, キャプション, 脚注, 要旨の中の文は語の単位で印が付く.
- 数式, 参照 (@key), 生の文字列 (`...`) は1つのまとまりとして扱い, 変われば旧に取り消し線, 新に色が付く.
  数式には取り消し線が引けないので, 消えた数式は赤い字だけになる. 消えた別行立ての数式は, 式番号を進めないよう行内に出す.
- 表は, 増えたセルに色が付く. 消えたセルは出ない (件数を標準出力に出す).
- 消えた図表は出さず, その位置に「(図表を削除)」と出す. 消えた見出しは番号の付かない行として出す.
- 関数の引数など, コードだけが変わった箇所 (図のファイル名, 表の列数) には印が付かない (一覧を標準出力に出す).

消えた部分が今のテンプレートに無い関数を呼んでいて組めないときは, 消えた部分の文字だけを出す形で組み直す.
"""
import argparse
import difflib
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

DEFS = """// typdiff.py が書いた. 差分の印.
#let diff-add(body) = text(fill: rgb("#0044cc"), body)
#let diff-del(body) = text(fill: rgb("#cc0000"), strike(stroke: 0.5pt + rgb("#cc0000"), body))
"""
HEADER = '#import "/_diff.typ": diff-add, diff-del\n'
BOL = "\x01"  # この直後は行頭でなければならない (見出し, 箇条書きの印)

W = "0-9A-Za-zÀ-ɏ"
RE_SPACE = re.compile(r"\s+")
RE_NUM = re.compile(r"\d+(?:[.,]\d+)*%?")
RE_WORD = re.compile(rf"[{W}]+(?:_[{W}]+)*")
CJK = "[\u3000-\u30ff\u4e00-\u9fff\uff00-\uffef]"
# 和文に接する "," "." は隣の字と1つにする (テンプレートが和文の句読点に替える規則は, 印の境目をまたぐと効かない)
RE_PUNCT = re.compile(rf"{CJK}[,.] ?|[,.] ?{CJK}")
RE_URL = re.compile(r"https?://[^\s\]\)]+")
RE_LABEL = re.compile(r"<[A-Za-z0-9_][A-Za-z0-9_\-:.]*>")
RE_REF = re.compile(r"@[A-Za-z0-9_](?:[A-Za-z0-9_\-:.]*[A-Za-z0-9_])?")
RE_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*")
RE_HEAD = re.compile(r"(=+)[ \t]+")
RE_LIST = re.compile(r"(?:[-+/]|\d+\.)[ \t]+")
RE_TRAIL_LABEL = re.compile(r"[ \t]*" + RE_LABEL.pattern)
STMT = {"let", "set", "show", "import", "include", "if", "for", "while", "context"}
FLOATS = {"#figure"}  # 消えたら出さないもの


class ParseError(Exception):
    pass


@dataclass
class Tok:
    """ソースの1片.

    kind: text (語・字), space, par (段落の切れ目), atom (数式・生の文字列・エスケープ), ref (@key),
          label (何にも付いていない <label>), mark (箇条書きの印), node (中に文を持つもの).
    node の parts は, コードの文字列と, 中の文 (Tok のリスト) が交互に並ぶ.
    node の name は "#figure" のような関数名, "=2" (見出しと階層), "*" "_" (強調), "[" (文中の角括弧).
    label は, 直後に付いていた " <label>".
    """
    kind: str
    src: str
    name: str = ""
    parts: list = field(default_factory=list)
    label: str = ""
    stmt: bool = False

    @property
    def key(self):
        if self.kind == "space":
            return " "
        if self.kind == "par":
            return "¶"
        if self.kind == "node":
            return "\0" + self.name
        if self.kind == "atom":
            return RE_SPACE.sub(" ", self.src)
        return self.src

    @property
    def bodies(self):
        return [p for p in self.parts if isinstance(p, list)]

    @property
    def code(self):
        return [p for p in self.parts if isinstance(p, str)]


class Parser:
    def __init__(self, s):
        self.s = s

    # --- 文 (マークアップ) ---
    def markup(self, i, stops):
        """i から, stops のどれかの字 (その字は読まない) か末尾までを Tok にする. (Tok のリスト, 終わりの位置) を返す."""
        s, n, toks = self.s, len(self.s), []
        bol = True
        while i < n:
            m = RE_SPACE.match(s, i)
            if m:
                w = m.group()
                if "\n" in stops and "\n" in w:
                    w = w[:w.index("\n")]
                    if not w:
                        break
                toks.append(Tok("par" if w.count("\n") >= 2 else "space", w))
                i += len(w)
                bol = "\n" in w
                continue
            c = s[i]
            if bol:
                m = RE_HEAD.match(s, i)
                if m:
                    body, j = self.markup(m.end(), {"\n"} | (stops & {"]"}))
                    label = ""
                    if body and body[-1].kind == "label":
                        label = body.pop().src
                        if body and body[-1].kind == "space":
                            label = body.pop().src + label
                    toks.append(Tok("node", s[i:j], name="=" + str(len(m.group(1))), parts=[m.group(), body], label=label))
                    i = j
                    continue
                m = RE_LIST.match(s, i)
                if m:
                    toks.append(Tok("mark", m.group()))
                    i = m.end()
                    bol = False
                    continue
            bol = False
            if c in stops:
                break
            if c == "\\":
                j = i + 2 if i + 1 < n and not s[i + 1].isspace() else i + 1
                toks.append(Tok("atom", s[i:j]))
                i = j
                continue
            m = RE_URL.match(s, i)
            if m:
                toks.append(Tok("atom", m.group()))
                i = m.end()
                continue
            if s.startswith("//", i):  # コメントは出力に写さない
                j = s.find("\n", i)
                i = n if j < 0 else j
                continue
            if s.startswith("/*", i):
                j = s.find("*/", i)
                i = n if j < 0 else j + 2
                continue
            if c == "`":
                j = self.raw_end(i)
                toks.append(Tok("atom", s[i:j]))
                i = j
                continue
            if c == "$":
                j = self.math_end(i)
                tok = Tok("atom", s[i:j])
                i = self.take_label(tok, j)
                toks.append(tok)
                continue
            if c == "#":
                tok, j = self.code_expr(i)
                if tok:
                    i = self.take_label(tok, j)
                    toks.append(tok)
                    continue
            if c == "@":
                m = RE_REF.match(s, i)
                if m:
                    j = m.end()
                    if s[j:j + 1] == "[":
                        _, k = self.markup(j + 1, {"]"})
                        if s[k:k + 1] == "]":
                            j = k + 1
                    toks.append(Tok("ref", s[i:j], name=m.group()[1:]))
                    i = j
                    continue
            if c == "<":
                m = RE_LABEL.match(s, i)
                if m:
                    toks.append(Tok("label", m.group()))
                    i = m.end()
                    continue
            if c == "*" or (c == "_" and not (i > 0 and s[i - 1].isalnum() and s[i + 1:i + 2].isalnum())):
                body, j = self.markup(i + 1, stops | {c})
                if s[j:j + 1] == c and body and not any(t.kind == "par" for t in body):
                    toks.append(Tok("node", s[i:j + 1], name=c, parts=[c, body, c]))
                    i = j + 1
                    continue
            if c == "[":
                body, j = self.markup(i + 1, {"]"})
                if s[j:j + 1] == "]":
                    toks.append(Tok("node", s[i:j + 1], name="[", parts=["[", body, "]"]))
                    i = j + 1
                    continue
            m = RE_PUNCT.match(s, i) or RE_NUM.match(s, i) or RE_WORD.match(s, i)
            j = m.end() if m else i + 1
            toks.append(Tok("text", s[i:j]))
            i = j
        return toks, i

    def take_label(self, tok, j):
        m = RE_TRAIL_LABEL.match(self.s, j)
        if m:
            tok.label = m.group()
            return m.end()
        return j

    # --- まとまりとして読み飛ばすもの ---
    def raw_end(self, i):
        s = self.s
        k = i
        while k < len(s) and s[k] == "`":
            k += 1
        ticks = s[i:k]
        if len(ticks) == 2:  # 空の生文字列
            return k
        j = s.find(ticks, k)
        return len(s) if j < 0 else j + len(ticks)

    def math_end(self, i):
        s, j = self.s, i + 1
        while j < len(s):
            if s[j] == "\\":
                j += 2
            elif s[j] == '"':
                j = self.string_end(j)
            elif s[j] == "$":
                return j + 1
            else:
                j += 1
        raise ParseError(f"閉じていない数式 ({self.where(i)})")

    def string_end(self, i):
        s, j = self.s, i + 1
        while j < len(s):
            if s[j] == "\\":
                j += 2
            elif s[j] == '"':
                return j + 1
            else:
                j += 1
        raise ParseError(f"閉じていない文字列 ({self.where(i)})")

    def where(self, i):
        return f"{self.s.count(chr(10), 0, i) + 1} 行目"

    # --- コード ---
    def code_expr(self, i):
        """i は "#". (node, 終わりの位置) を返す. 式でなければ (None, i)."""
        s = self.s
        parts, st = [], [i]
        j = i + 1
        m = RE_IDENT.match(s, j)
        stmt = False
        if m and m.group() in STMT:
            name, stmt = "#" + m.group(), True
            j = self.code_scan(m.end(), parts, st, line=True)
        elif m:
            name, j = "#" + m.group(), m.end()
            while j < len(s):
                if s[j] == "(":
                    j = self.code_scan(j, parts, st)
                elif s[j] == "[":
                    j = self.body(j, parts, st)
                elif s[j] == "." and RE_IDENT.match(s, j + 1):
                    j = RE_IDENT.match(s, j + 1).end()
                else:
                    break
        elif s[j:j + 1] in ("(", "{"):
            name, j = "#" + s[j], self.code_scan(j, parts, st)
        elif s[j:j + 1] == "[":
            name, j = "#[", self.body(j, parts, st)
        else:
            return None, i
        parts.append(s[st[0]:j])
        return Tok("node", s[i:j], name=name, parts=parts, stmt=stmt), j

    def body(self, j, parts, st):
        """j は "[". 中の文を parts に足し, "]" の次の位置を返す."""
        toks, k = self.markup(j + 1, {"]"})
        if self.s[k:k + 1] != "]":
            raise ParseError(f"閉じていない [ ({self.where(j)})")
        parts.append(self.s[st[0]:j + 1])
        parts.append(toks)
        st[0] = k
        return k + 1

    def code_scan(self, j, parts, st, line=False):
        """コードを読み進める. line=False なら j の開き括弧が閉じるまで, True なら括弧の外の行末 (か ; か ]) まで."""
        s, n, stack = self.s, len(self.s), []
        while j < n:
            c = s[j]
            if line and not stack and (c == "\n" or c == "]"):
                return j
            if line and not stack and c == ";":
                return j + 1
            if c == '"':
                j = self.string_end(j)
            elif s.startswith("//", j):
                k = s.find("\n", j)
                j = n if k < 0 else k
            elif s.startswith("/*", j):
                k = s.find("*/", j)
                j = n if k < 0 else k + 2
            elif c == "`":
                j = self.raw_end(j)
            elif c == "$":
                j = self.math_end(j)
            elif c == "[":
                j = self.body(j, parts, st)
            elif c in "({":
                stack.append(c)
                j += 1
            elif c in ")}":
                if not stack:
                    raise ParseError(f"対応しない {c} ({self.where(j)})")
                stack.pop()
                j += 1
                if not stack and not line:
                    return j
            else:
                j += 1
        if stack:
            raise ParseError("閉じていない括弧")
        return j


def parse(src):
    toks, _ = Parser(src).markup(0, set())
    return toks


# --- 差分を組み立てる ---
@dataclass
class Ctx:
    labels: set            # 新しい版にあるラベルと文献のキー
    del_code: bool = True  # 消えた部分のコード (関数呼び出し) も出すか. False なら中の文字だけ
    cjk: bool = True
    n_add: int = 0
    n_del: int = 0
    notes: list = field(default_factory=list)


def raw(tok):
    return tok.src + tok.label


def raw_all(toks):
    return "".join(raw(t) for t in toks)


def guard(inner):
    """[ の直後は行頭の扱いになるので, 先頭が見出し・箇条書きの印に読まれないようにする."""
    inner = re.sub(r"^(\s*)([-+=/])(?=[\s=])", r"\1\\\2", inner)
    return re.sub(r"^(\s*\d+)\.(?=\s)", r"\1\\.", inner)


def render(tok, mode, ctx):
    """node を, 中の文に印を付けて書き出す."""
    out = "".join(p if isinstance(p, str) else emit(p, mode, ctx) for p in tok.parts)
    return out + (tok.label if mode == "add" else "")


def emit(toks, mode, ctx):
    """増えた (mode="add") か消えた (mode="del") Tok の並びを, 印を付けて書き出す."""
    out, run = [], []
    solid = any(t.kind not in ("space", "par") for t in toks)

    def flush():
        lo, hi = 0, len(run)
        while lo < hi and run[lo][0] == "space":
            lo += 1
        while hi > lo and run[hi - 1][0] == "space":
            hi -= 1
        edge = (lambda xs: "".join(x[1] for x in xs)) if mode == "add" else (lambda xs: " " if xs else "")
        out.append(edge(run[:lo]))
        if lo < hi:
            out.append(f"#diff-{mode}[{guard(''.join(x[1] for x in run[lo:hi]))}];")
            if mode == "add":
                ctx.n_add += 1
            else:
                ctx.n_del += 1
        out.append(edge(run[hi:]))
        run.clear()

    for t in toks:
        k = t.kind
        if k in ("text", "space"):
            run.append((k, t.src))
        elif k == "atom":
            if mode == "add":
                run.append((k, t.src + t.label))
            else:
                # 消えた別行立ての数式は行内の数式にする (式番号を進めないため)
                m = re.fullmatch(r"\$\s+(.*?)\s+\$", t.src, re.S)
                run.append((k, f"${m.group(1)}$" if m else t.src))
        elif k == "ref":
            # 消えた参照の先が今の版に無ければ, 字として出す
            run.append((k, t.src if mode == "add" or t.name in ctx.labels else "\\@" + t.name))
        elif k == "par":
            flush()
            if mode == "add" or solid:
                out.append(t.src if mode == "add" else "\n\n")
        elif k == "label":
            flush()
            if mode == "add":
                out.append(t.src)
        elif k == "mark":
            flush()
            out.append(BOL + t.src if mode == "add" else " ")
        elif t.stmt:
            flush()
            if mode == "add":
                out.append(t.src)
        elif t.name.startswith("="):
            flush()
            if mode == "add":
                out.append(BOL + t.parts[0] + emit(t.parts[1], mode, ctx) + t.label)
            else:
                out.append("\n\n" + emit(t.parts[1], mode, ctx) + "\n\n")
        elif mode == "del" and (t.name in FLOATS or (t.label and t.name.startswith("#"))):
            run.append(("text", "(図表を削除)" if ctx.cjk else "(figure removed)"))
        elif mode == "del" and not ctx.del_code and t.name.startswith("#"):
            flush()
            out.append(" ".join(emit(b, mode, ctx) for b in t.bodies))
        else:
            run.append(("node", render(t, mode, ctx)))
    flush()
    return "".join(out)


def clean(ops, old, new):
    """変更に挟まれた短い一致 (4字以下) を変更に含め, 続く変更を1つにまとめる. 和文の字単位の差分が細切れになるのを防ぐ."""
    def small(op):
        toks = [t for t in new[op[3]:op[4]] if t.kind != "space"]
        return all(t.kind == "text" for t in toks) and sum(len(t.src) for t in toks) <= 4

    absorbed = [op[0] != "equal" or (0 < n < len(ops) - 1 and small(op)) for n, op in enumerate(ops)]
    # 一致の両隣が変更でなければ含めない (一致が続くことは無いので, 両隣は必ず変更)
    out = []
    for op, ab in zip(ops, absorbed):
        if ab and out and out[-1][0] != "equal":
            p = out[-1]
            out[-1] = ("replace", p[1], op[2], p[3], op[4])
        elif ab:
            out.append(("replace",) + tuple(op[1:]))
        else:
            out.append(tuple(op))
    return out


def diff_seq(old, new, ctx):
    """旧と新の Tok の並びを比べ, 印を付けた新しい版のソースを返す."""
    sm = difflib.SequenceMatcher(None, [t.key for t in old], [t.key for t in new], autojunk=False)
    out = []
    for tag, i1, i2, j1, j2 in clean(sm.get_opcodes(), old, new):
        if tag == "equal":
            for o, n in zip(old[i1:i2], new[j1:j2]):
                if n.kind != "node":
                    out.append(raw(n))
                elif n.name.startswith("="):
                    out.append(BOL + merge(o, n, ctx))
                else:
                    out.append(merge(o, n, ctx))
        else:
            if i2 > i1:
                out.append(emit(old[i1:i2], "del", ctx))
            if j2 > j1:
                out.append(emit(new[j1:j2], "add", ctx))
    return "".join(out)


def body_key(toks):
    return "".join(t.key if t.kind != "node" else raw(t) for t in toks).strip()


def merge(o, n, ctx):
    """同じ種類の node どうしを, 中の文ごとに比べる."""
    ob, nb = o.bodies, n.bodies
    if o.code != n.code:
        what = (n.name + n.label).strip()
        ctx.notes.append(f"コードが変わったが印を付けていない: {what} ({shorten(raw_all(nb[0]) if nb else n.src)})")
    if len(ob) == len(nb) and len(o.code) == len(n.code):
        done = [diff_seq(a, b, ctx) for a, b in zip(ob, nb)]
    else:
        done, dropped = [], 0
        sm = difflib.SequenceMatcher(None, [body_key(b) for b in ob], [body_key(b) for b in nb], autojunk=False)
        for tag, i1, i2, j1, j2 in sm.get_opcodes():
            if tag == "equal":
                done += [raw_all(b) for b in nb[j1:j2]]
                continue
            if tag != "replace":
                done += [emit(b, "add", ctx) for b in nb[j1:j2]]
                dropped += i2 - i1
                continue
            # 数が違うとき, 先頭から順に組むと, 増えた列や行の分だけ後ろがずれ, 旧のキャプションが新のセルに重なる.
            # 旧の各ブロックを, 似ている新のブロックに順序を保って対応づける (似たものが無ければ出さない).
            ni = j1
            for k in range(i1, i2):
                best, score = None, 0.5
                for m in range(ni, j2):
                    r = difflib.SequenceMatcher(None, body_key(ob[k]), body_key(nb[m]), autojunk=False).ratio()
                    if r >= score:
                        best, score = m, r
                if best is None and i2 - i1 <= 3 and j2 - ni >= i2 - k:
                    best = ni  # 小さな変更で似たものが無いときは, 次の新と組む (b → x のような書き換え). 大きな変更では組まない
                if best is None:
                    dropped += 1
                    continue
                done += [emit(b, "add", ctx) for b in nb[ni:best]]
                done.append(diff_seq(ob[k], nb[best], ctx))
                ni = best + 1
            done += [emit(b, "add", ctx) for b in nb[ni:j2]]
        if dropped:
            ctx.notes.append(f"消えたセル・引数 {dropped} 個は出していない: {(n.name + n.label).strip()}")
    it = iter(done)
    return "".join(p if isinstance(p, str) else next(it) for p in n.parts) + n.label


def shorten(text, width=30):
    text = RE_SPACE.sub(" ", text).strip()
    return text if len(text) <= width else text[:width] + "…"


def finish(text):
    """BOL の印を, 行頭でなければ改行に替える."""
    text = re.sub(r"(\n[ \t]*)" + BOL, r"\1", text)
    text = re.sub(r"^([ \t]*)" + BOL, r"\1", text)
    return text.replace(BOL, "\n")


def labels_of(toks, found):
    for t in toks:
        if t.kind == "label":
            found.add(t.src[1:-1])
        if t.label:
            found.add(t.label.strip()[1:-1])
        for b in t.bodies:
            labels_of(b, found)
    return found


def diff_source(old_src, new_src, ctx):
    """旧と新のソース (1ファイル分) から, 印を付けたソースを作る."""
    return HEADER + finish(diff_seq(parse(old_src), parse(new_src), ctx))


# --- ファイルと git ---
def git(root, *args, **kw):
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, **kw)


def export(root, rev, rel, dest):
    """rev の rel (リポジトリのルートからのパス) を dest に取り出す."""
    dest.mkdir(parents=True)
    ar = git(root, "archive", rev, str(rel))
    if ar.returncode:
        sys.exit(ar.stderr.decode())
    subprocess.run(["tar", "-x", "-C", str(dest), "--strip-components", str(len(Path(rel).parts))], input=ar.stdout, check=True)


def find_old_dir(root, rev, rel, main):
    parts = Path(rel).parts
    for k in range(len(parts)):
        cand = Path(*parts[k:])
        if git(root, "cat-file", "-e", f"{rev}:{cand / main}").returncode == 0:
            return cand
    sys.exit(f"{rev} に {rel}/{main} が見つからない. --old-dir で前の版での場所を渡すこと.")


def compile_pdf(tree, main, out, extra, system_fonts=False):
    typst = [shutil.which("typst")] if shutil.which("typst") else [str(Path.home() / "Applications/quarto/bin/quarto"), "typst"]
    opts = ["--font-path", "fonts"] + ([] if system_fonts else ["--ignore-system-fonts"]) if (tree / "fonts").is_dir() else []
    return subprocess.run([*typst, "compile", *opts, *extra, main, str(out)], cwd=tree, capture_output=True, text=True)


def build(old_tree, new_tree, files, del_code):
    """対象ファイルごとに, 印を付けたソースを作る. ({ファイル: ソース}, Ctx) を返す."""
    labels = set()
    for bib in new_tree.rglob("*.bib"):
        labels |= set(re.findall(r"@\w+\s*\{\s*([^,\s]+)\s*,", bib.read_text()))
    sources = {}
    for f in files:
        new_src = (new_tree / f).read_text()
        old_path = old_tree / f
        sources[f] = (old_path.read_text() if old_path.exists() else "", new_src)
        labels_of(parse(new_src), labels)
    cjk = any(re.search(r"[぀-ヿ一-鿿]", new) for _, new in sources.values())
    ctx = Ctx(labels=labels, del_code=del_code, cjk=cjk)
    result = {}
    for f, (old_src, new_src) in sources.items():
        try:
            result[f] = diff_source(old_src, new_src, ctx)
        except ParseError as e:
            ctx.notes.append(f"{f}: 読めなかったので印を付けていない: {e}")
            result[f] = new_src
        if not old_src:
            ctx.notes.append(f"{f}: 前の版に無い (全体が追加)")
    return result, ctx


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("old", help="前の版. git のコミットか, 原稿のディレクトリ")
    ap.add_argument("--new", help="新しい版のコミット (既定は作業ツリー)")
    ap.add_argument("--dir", default=".", help="原稿のディレクトリ (既定はカレント)")
    ap.add_argument("--old-dir", help="前の版での原稿の場所 (リポジトリのルートから)")
    ap.add_argument("--main", default="main.typ")
    ap.add_argument("--files", nargs="+", default=["main.typ", "front.typ", "sections/*.typ"], help="比べるファイル (glob)")
    ap.add_argument("--system-fonts", action="store_true", help="システムのフォントも使う (日本語の原稿用. 既定は fonts/ だけ)")
    ap.add_argument("-o", "--out")
    ap.add_argument("--keep", action="store_true", help="印を付けたソースの置き場を消さずに残す")
    ap.add_argument("--typst-arg", action="append", default=[], help="typst compile に足す引数")
    a = ap.parse_args(argv)

    paper = Path(a.dir).resolve()
    top = git(paper, "rev-parse", "--show-toplevel", text=True)
    root = Path(top.stdout.strip()) if top.returncode == 0 else None
    rel = paper.relative_to(root) if root else None
    work = Path(tempfile.mkdtemp(prefix="typdiff-"))
    new_tree = work / "new"
    if a.new:
        export(root, a.new, rel, new_tree)
    else:
        shutil.copytree(paper, new_tree, ignore=shutil.ignore_patterns("review", "study", "__pycache__", "main*.pdf", "submit.pdf"))
    if Path(a.old).is_dir():
        old_tree, old_name = Path(a.old).resolve(), Path(a.old).resolve().name
    else:
        if not root:
            sys.exit(f"{paper} は git の管理下に無い. 前の版はディレクトリで渡すこと.")
        if git(root, "rev-parse", "--verify", "--quiet", a.old + "^{commit}").returncode:
            sys.exit(f"{a.old} はコミットでもディレクトリでもない.")
        old_tree = work / "old"
        export(root, a.old, a.old_dir or find_old_dir(root, a.old, rel, a.main), old_tree)
        old_name = git(root, "rev-parse", "--short", a.old, text=True).stdout.strip()

    files = sorted({str(p.relative_to(new_tree)) for g in a.files for p in new_tree.glob(g)})
    gone = sorted({str(p.relative_to(old_tree)) for g in a.files for p in old_tree.glob(g)} - set(files))
    out = Path(a.out).resolve() if a.out else paper / "review" / f"main_diff-{old_name}.pdf"
    out.parent.mkdir(parents=True, exist_ok=True)
    originals = {f: (new_tree / f).read_text() for f in files}
    (new_tree / "_diff.typ").write_text(DEFS)

    for del_code in (True, False):
        for f, src in originals.items():
            (new_tree / f).write_text(src)
        result, ctx = build(old_tree, new_tree, files, del_code)
        for f, src in result.items():
            (new_tree / f).write_text(src)
        done = compile_pdf(new_tree, a.main, out, a.typst_arg, a.system_fonts)
        if done.returncode == 0:
            break
        if del_code:
            print("消えた部分のコードごとでは組めなかったので, 消えた部分は文字だけにして組み直す.")
    if done.returncode:
        print(done.stderr, file=sys.stderr)
        sys.exit(f"組めなかった. 印を付けたソースは {new_tree} にある.")

    for f in gone:
        ctx.notes.append(f"{f}: 新しい版に無い (全体が削除. 出していない)")
    for note in ctx.notes:
        print("注:", note)
    print(f"{out}: 追加 {ctx.n_add} か所, 削除 {ctx.n_del} か所")
    if a.keep:
        print(f"印を付けたソース: {new_tree}")
    else:
        shutil.rmtree(work)


if __name__ == "__main__":
    main()

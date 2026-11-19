"""Draws the annotated parse tree of  print 2 * (7 - 3) / 4;  (Task 1a) as SVG."""
import sys

RED, BLUE, BLACK = "#c0392b", "#1f5fa8", "#222"

def N(name, attrs=(), kids=(), term=False):
    return {"name": name, "attrs": list(attrs), "kids": list(kids), "term": term}

def T(text):                       # terminal leaf
    return N(text, term=True)

val = lambda v: (f"val={v}", BLUE)
inh = lambda v: (f"inh={v}", RED)
syn = lambda v: (f"syn={v}", BLUE)
EPS = N("ε")

def factor_num(v):
    return N("Factor", [val(v)], [N("num", [(str(v), BLACK)], term=True)])

def eps_tail(name, i):
    return N(name, [inh(i), syn(i)], [N("ε")])

tree = N("Stmt", [("output 2", BLACK)], [
    T("print"),
    N("Expr", [val(2)], [
        N("Term", [val(2)], [
            factor_num(2),
            N("TermT", [inh(2), syn(2)], [
                T("*"),
                N("Factor", [val(4)], [
                    T("("),
                    N("Expr", [val(4)], [
                        N("Term", [val(7)], [factor_num(7), eps_tail("TermT", 7)]),
                        N("ExprT", [inh(7), syn(4)], [
                            T("-"),
                            N("Term", [val(3)], [factor_num(3), eps_tail("TermT", 3)]),
                            eps_tail("ExprT", 4),
                        ]),
                    ]),
                    T(")"),
                ]),
                N("TermT", [inh(8), syn(2)], [
                    T("/"),
                    factor_num(4),
                    eps_tail("TermT", 2),
                ]),
            ]),
        ]),
        eps_tail("ExprT", 2),
    ]),
])

SLOT, LEVEL, LINE = 66, 78, 14
counter = [0]

def layout(n, depth):
    n["y"] = 30 + depth * LEVEL
    if not n["kids"]:
        n["x"] = 40 + counter[0] * SLOT
        counter[0] += 1
    else:
        for k in n["kids"]:
            layout(k, depth + 1)
        n["x"] = (n["kids"][0]["x"] + n["kids"][-1]["x"]) / 2

layout(tree, 0)
out = []

def draw(n):
    lines = 1 + len(n["attrs"])
    for k in n["kids"]:
        out.append(f'<line x1="{n["x"]}" y1="{n["y"] + lines * LINE - 6}" '
                   f'x2="{k["x"]}" y2="{k["y"] - 13}" stroke="#888" stroke-width="1"/>')
        draw(k)
    if n["term"]:
        style = 'font-family="DejaVu Sans Mono, monospace" font-weight="bold"'
    elif n["name"] == "ε":
        style = 'font-style="italic"'
    else:
        style = 'font-style="italic"'
    out.append(f'<text x="{n["x"]}" y="{n["y"]}" text-anchor="middle" font-size="13" {style} fill="{BLACK}">{n["name"]}</text>')
    for i, (t, c) in enumerate(n["attrs"]):
        mono = 'font-family="DejaVu Sans Mono, monospace"' if c == BLACK and n["term"] else ''
        out.append(f'<text x="{n["x"]}" y="{n["y"] + (i + 1) * LINE}" text-anchor="middle" font-size="12" {mono} fill="{c}">{t}</text>')

draw(tree)
W = 40 + counter[0] * SLOT
H = max(int(l.split('y="')[1].split('"')[0]) for l in out if l.startswith("<text")) + 20
svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="100%" '
       f'font-family="DejaVu Serif, serif">' + "".join(out) + "</svg>")
open(sys.argv[1], "w").write(svg)
print("tree", W, "x", H)

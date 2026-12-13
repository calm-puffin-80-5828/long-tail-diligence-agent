"""Generate demo/interactive.py — a marimo notebook that re-runs the
Long Tail bundle verifier in the browser (WASM/Pyodide).

The verifier code inside the notebook is NOT hand-copied: this script
extracts the transitive closure of `verify_bundle` / `bundle_digest`
from src/*.py via AST, so the browser verifier cannot drift from the
shipped core logic. After generation it proves agreement: the
extracted verifier and src.verify_bundle must return identical
ok/failed-checks on the clean shipped bundle and all four tamper
classes from scripts/tamper_repro.py.

Run:  python3 demo/build_interactive.py
Then: marimo check --select MW demo/interactive.py
      marimo export html-wasm demo/interactive.py -o demo/interactive.html --mode run
"""
from __future__ import annotations

import ast
import base64
import copy
import json
import os
import sys
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SRC = os.path.join(ROOT, "src")
sys.path.insert(0, SRC)

MODULES = ["snapshot_plane", "span_anchoring", "grounded_report",
           "diligence_core", "durable_plane", "diligence_service"]
ROOTS = ["verify_bundle", "bundle_digest"]
SIBLINGS = set(MODULES) | {"narrative_cassette", "demo_rehearsal",
                           "offline_plane"}
BUILTINS = set(dir(__builtins__)) if isinstance(__builtins__, dict) \
    else set(dir(__builtins__))


def collect():
    """name -> (node, module); imports: bound name -> import source."""
    defs, imports = {}, {}
    for mod in MODULES:
        tree = ast.parse(open(os.path.join(SRC, mod + ".py"),
                              encoding="utf-8").read())
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                                 ast.ClassDef)):
                defs[node.name] = (node, mod)
            elif isinstance(node, ast.Assign) and len(node.targets) == 1 \
                    and isinstance(node.targets[0], ast.Name):
                defs[node.targets[0].id] = (node, mod)
            elif isinstance(node, ast.AnnAssign) \
                    and isinstance(node.target, ast.Name):
                defs[node.target.id] = (node, mod)
            elif isinstance(node, ast.Import):
                for a in node.names:
                    bound = (a.asname or a.name).split(".")[0]
                    if bound not in SIBLINGS:
                        imports[bound] = ast.unparse(node)
            elif isinstance(node, ast.ImportFrom):
                if node.module in SIBLINGS or node.module == "__future__":
                    continue
                for a in node.names:
                    bound = a.asname or a.name
                    imports[bound] = ast.unparse(node)
    return defs, imports


def referenced(node):
    """Names loaded at runtime; annotations do not count (they are
    scrubbed to `object` when unknown, so annotation-only deps like
    DurablePlane/sqlite3 must not enter the WASM closure)."""
    names = set()

    def walk(n):
        if isinstance(n, (ast.arg, ast.AnnAssign)):
            if isinstance(n, ast.AnnAssign) and n.value is not None:
                walk(n.value)
            return
        if isinstance(n, ast.FunctionDef):
            for d in n.decorator_list:
                walk(d)
            for d in n.args.defaults:
                walk(d)
            for d in n.args.kw_defaults:
                if d is not None:
                    walk(d)
            for stmt in n.body:
                walk(stmt)
            return
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load):
            names.add(n.id)
        for child in ast.iter_child_nodes(n):
            walk(child)

    walk(node)
    return names


def scrub_annotations(node, known):
    """Replace annotations mentioning unknown names with `object`."""
    for sub in ast.walk(node):
        ann = getattr(sub, "annotation", None)
        if ann is not None and isinstance(
                sub, (ast.arg, ast.AnnAssign)):
            if referenced(ann) - known:
                sub.annotation = ast.Name(id="object", ctx=ast.Load())
        if isinstance(sub, ast.FunctionDef) and sub.returns is not None:
            if referenced(sub.returns) - known:
                sub.returns = ast.Name(id="object", ctx=ast.Load())


def closure(defs, imports):
    order, seen = [], set()

    def visit(name):
        if name in seen or name not in defs:
            return
        seen.add(name)
        node, _mod = defs[name]
        for ref in sorted(referenced(node)):
            visit(ref)
        order.append(name)

    for root in ROOTS:
        visit(root)
    known = seen | set(imports) | BUILTINS
    chunks, used_imports = [], set()
    for name in order:
        node, _mod = defs[name]
        for ref in referenced(node):
            if ref in imports:
                used_imports.add(imports[ref])
    emitted_bound = set()
    for ln in used_imports:
        for node in ast.parse(ln).body:
            if isinstance(node, ast.Import):
                for a in node.names:
                    emitted_bound.add((a.asname or a.name).split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                for a in node.names:
                    emitted_bound.add(a.asname or a.name)
    scrub_known = seen | emitted_bound | BUILTINS
    for name in order:
        node, _mod = defs[name]
        scrub_annotations(node, scrub_known)
        chunks.append(ast.unparse(node))
    return "\n\n\n".join(chunks), sorted(used_imports), order


def tampers(bundle, bundle_digest):
    out = {}
    t1 = copy.deepcopy(bundle)
    exact = next(a["exact"] for a in t1["anchors"]
                 if a["fact_id"] == "price_usd")
    flipped = exact[:-1] + ("9" if exact[-1] != "9" else "8")
    t1["text"] = t1["text"].replace(exact, flipped, 1)
    out["text_digit_flip"] = t1
    t2 = copy.deepcopy(bundle)
    t2["decision"]["verdict"] = "RELATIVELY_HEALTHY"
    t2["decision"]["verdict_label"] = "相对健康"
    t2["bundle_digest"] = bundle_digest(t2)
    out["verdict_flip_rehashed"] = t2
    t3 = copy.deepcopy(bundle)
    t3["anchors"][0]["fact_id"], t3["anchors"][1]["fact_id"] = (
        t3["anchors"][1]["fact_id"], t3["anchors"][0]["fact_id"])
    t3["bundle_digest"] = bundle_digest(t3)
    out["anchor_swap_rehashed"] = t3
    t4 = copy.deepcopy(bundle)
    t4["snapshot_material"]["payload"]["market_data"][
        "current_price"]["usd"] = 999.0
    t4["bundle_digest"] = bundle_digest(t4)
    out["material_flip_rehashed"] = t4
    return out


def agreement_check(verifier_src, import_lines):
    """Extracted verifier must agree with src.verify_bundle exactly."""
    ns = {}
    exec("\n".join(import_lines), ns)
    exec(verifier_src, ns)
    from diligence_service import verify_bundle as src_verify
    bundle = json.load(open(os.path.join(
        ROOT, "examples", "example_bundle.json"), encoding="utf-8"))
    cases = {"clean": bundle}
    cases.update(tampers(bundle, ns["bundle_digest"]))
    lines = []
    for name, b in cases.items():
        got = ns["verify_bundle"](copy.deepcopy(b))
        want = src_verify(copy.deepcopy(b))
        got_f = sorted(f["check"] for f in got["failures"])
        want_f = sorted(f["check"] for f in want["failures"])
        assert got["ok"] == want["ok"] and got_f == want_f, (
            f"{name}: extracted ok={got['ok']} {got_f} != "
            f"src ok={want['ok']} {want_f}")
        lines.append(f"AGREE {name}: ok={got['ok']} failed={got_f}")
    return lines


NOTEBOOK_TEMPLATE = '''import marimo

__generated_with = "0.26.1"
app = marimo.App(width="medium")


@app.cell
def _():
    import base64
    import copy
    import zlib

    import marimo as mo
{IMPORTS_INDENTED}

    return ({RETURN_NAMES},)


@app.cell
def _(mo):
    mo.md(
        """
        # Long Tail — attack the bundle yourself

        Every figure in this report is either a CoinGecko field shown
        with its exact field path, or a value derived in code from
        such fields with its formula shown. Tamper-evident, not
        tamper-proof: sealing proves the bundle was not changed
        after sealing, not that it was true when sealed. The LLM
        writes prose only; scores, arithmetic and publish gates are
        computed in code. This page runs the **same verifier** that
        ships in `src/diligence_service.py` (extracted mechanically
        by `demo/build_interactive.py`, agreement-tested against the
        core) entirely in your browser — no server, no API key.

        Data powered by [CoinGecko](https://www.coingecko.com)
        (Powered by CoinGecko · Data by Coingecko API). The shipped
        payload material is a point-in-time snapshot truncated to
        the fields the rubric consumes.

        **Live verification, not a screenshot.** Nothing on this
        page is pre-rendered: the VERIFIED banner below is computed
        in your browser when the page loads (Pyodide cold start,
        ~15-20s on desktop; the banner appears only after the
        verifier has actually run). Change the Tamper class below
        to re-run the verifier live and watch it refuse.

        Pick a tamper below. The clean bundle verifies; every tamper
        is refused with the failing check named. Toggle **rehash** to
        see why a recomputed digest alone cannot save a forged bundle:
        the deeper checks re-derive the decision from the snapshot.
        """
    )
    return


@app.cell
def _({VERIFIER_ARGS}):
    # ---- verifier: AST-extracted closure of verify_bundle /
    # bundle_digest from src/*.py (see demo/build_interactive.py).
    # Do not edit by hand; regenerate instead.
{VERIFIER_INDENTED}
    return bundle_digest, verify_bundle


@app.cell
def _(base64, json, zlib):
    _BUNDLE_B64 = (
        "{BUNDLE_B64}"
    )
    bundle_clean = json.loads(zlib.decompress(base64.b64decode(_BUNDLE_B64)))
    return (bundle_clean,)


@app.cell
def _(bundle_clean, mo):
    _price = bundle_clean["snapshot_material"]["payload"]["market_data"][
        "current_price"
    ]["usd"]
    mo.md(
        f"""
        **Shipped bundle** — verdict
        `{bundle_clean["decision"]["verdict"]}`, snapshot
        `{bundle_clean["snapshot_id"][:16]}…`, payload price
        `market_data.current_price.usd = {_price}` (the field the
        report's `$0.00000166` anchor traces to).
        """
    )
    return


@app.cell
def _(mo, result, tamper_choice):
    if result["ok"]:
        _banner = mo.callout(
            mo.md(
                f"**VERIFIED** — `{tamper_choice.value}` bundle passes "
                f"all {len(result['checks'])} checks; render allowed."
            ),
            kind="success",
        )
    else:
        _rows = "\\n".join(
            f"| `{f['check']}` | {f['detail'][:180]} |"
            for f in result["failures"]
        )
        _banner = mo.callout(
            mo.md(
                f"**REFUSED (HTTP 422)** — `{tamper_choice.value}` "
                f"caught by {len(result['failures'])} check(s):\\n\\n"
                f"| check | detail |\\n|---|---|\\n{_rows}"
            ),
            kind="danger",
        )
    _banner
    return


@app.cell
def _(mo):
    tamper_choice = mo.ui.dropdown(
        options=[
            "clean",
            "text_digit_flip",
            "verdict_flip",
            "anchor_swap",
            "material_flip",
        ],
        value="clean",
        label="Tamper class",
    )
    forged_price = mo.ui.slider(
        start=0.00000166,
        stop=999.0,
        step=0.5,
        value=999.0,
        label="Forged payload price (material_flip)",
        show_value=True,
    )
    rehash = mo.ui.checkbox(
        value=True,
        label="Recompute bundle_digest after tampering (rehash)",
    )
    mo.vstack([tamper_choice, forged_price, rehash])
    return forged_price, rehash, tamper_choice


@app.cell
def _(bundle_clean, bundle_digest, copy, forged_price, rehash,
      tamper_choice, verify_bundle):
    def apply_tamper(bundle, kind, price, do_rehash):
        b = copy.deepcopy(bundle)
        if kind == "text_digit_flip":
            exact = next(
                a["exact"] for a in b["anchors"] if a["fact_id"] == "price_usd"
            )
            flipped = exact[:-1] + ("9" if exact[-1] != "9" else "8")
            b["text"] = b["text"].replace(exact, flipped, 1)
        elif kind == "verdict_flip":
            b["decision"]["verdict"] = "RELATIVELY_HEALTHY"
            b["decision"]["verdict_label"] = "相对健康"
        elif kind == "anchor_swap":
            b["anchors"][0]["fact_id"], b["anchors"][1]["fact_id"] = (
                b["anchors"][1]["fact_id"],
                b["anchors"][0]["fact_id"],
            )
        elif kind == "material_flip":
            b["snapshot_material"]["payload"]["market_data"][
                "current_price"
            ]["usd"] = float(price)
        if kind != "clean" and do_rehash:
            b["bundle_digest"] = bundle_digest(b)
        return b

    attacked = apply_tamper(
        bundle_clean, tamper_choice.value, forged_price.value, rehash.value
    )
    result = verify_bundle(attacked)
    return attacked, result


@app.cell
def _(bundle_clean, bundle_digest, copy, mo, verify_bundle):
    # Self-test: clean + the four tamper classes of
    # scripts/tamper_repro.py (rehash defaults mirror that script).
    def _tampers(bundle):
        out = {}
        t1 = copy.deepcopy(bundle)
        exact = next(
            a["exact"] for a in t1["anchors"] if a["fact_id"] == "price_usd"
        )
        flipped = exact[:-1] + ("9" if exact[-1] != "9" else "8")
        t1["text"] = t1["text"].replace(exact, flipped, 1)
        out["text_digit_flip"] = t1
        t2 = copy.deepcopy(bundle)
        t2["decision"]["verdict"] = "RELATIVELY_HEALTHY"
        t2["decision"]["verdict_label"] = "相对健康"
        t2["bundle_digest"] = bundle_digest(t2)
        out["verdict_flip_rehashed"] = t2
        t3 = copy.deepcopy(bundle)
        t3["anchors"][0]["fact_id"], t3["anchors"][1]["fact_id"] = (
            t3["anchors"][1]["fact_id"],
            t3["anchors"][0]["fact_id"],
        )
        t3["bundle_digest"] = bundle_digest(t3)
        out["anchor_swap_rehashed"] = t3
        t4 = copy.deepcopy(bundle)
        t4["snapshot_material"]["payload"]["market_data"][
            "current_price"
        ]["usd"] = 999.0
        t4["bundle_digest"] = bundle_digest(t4)
        out["material_flip_rehashed"] = t4
        return out

    _lines = ["| case | ok | failed checks |", "|---|---|---|"]
    _cases = {"clean": bundle_clean}
    _cases.update(_tampers(bundle_clean))
    for _name, _b in _cases.items():
        _r = verify_bundle(copy.deepcopy(_b))
        _failed = ", ".join(f["check"] for f in _r["failures"]) or "—"
        _lines.append(f"| {_name} | {_r['ok']} | {_failed} |")
        print(f"SELFTEST {_name}: ok={_r['ok']} failed={_failed}")
    mo.md("## Self-test (mirrors `scripts/tamper_repro.py`)\\n\\n"
          + "\\n".join(_lines))
    return


if __name__ == "__main__":
    app.run()
'''


def main():
    defs, imports = collect()
    verifier_src, import_lines, order = closure(defs, imports)
    print(f"extracted {len(order)} definitions: {', '.join(order)}")
    print("imports:", "; ".join(import_lines))
    for line in agreement_check(verifier_src, import_lines):
        print(line)
    bundle = json.load(open(os.path.join(
        ROOT, "examples", "example_bundle.json"), encoding="utf-8"))
    b64 = base64.b64encode(zlib.compress(
        json.dumps(bundle, ensure_ascii=False).encode("utf-8"), 9)
    ).decode("ascii")
    indented = "\n".join(
        ("    " + ln) if ln.strip() else ln
        for ln in verifier_src.split("\n"))
    imports_indented = "\n".join("    " + ln for ln in import_lines)
    bound = {"base64", "copy", "zlib", "mo"}
    for ln in import_lines:
        tree = ast.parse(ln)
        for node in tree.body:
            if isinstance(node, ast.Import):
                for a in node.names:
                    bound.add((a.asname or a.name).split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                for a in node.names:
                    bound.add(a.asname or a.name)
    verifier_args = ", ".join(sorted(bound - {"base64", "copy",
                                               "zlib", "mo"}))
    return_names = ", ".join(sorted(bound))
    notebook = NOTEBOOK_TEMPLATE.replace(
        "{IMPORTS_INDENTED}", imports_indented).replace(
        "{RETURN_NAMES}", return_names).replace(
        "{VERIFIER_ARGS}", verifier_args).replace(
        "{VERIFIER_INDENTED}", indented).replace(
        "{BUNDLE_B64}", b64)
    out = os.path.join(HERE, "interactive.py")
    with open(out, "w", encoding="utf-8") as f:
        f.write(notebook)
    print(f"wrote {out} ({len(notebook)} chars, bundle b64 {len(b64)})")


if __name__ == "__main__":
    main()
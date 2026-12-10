r"""Is a small model enough for the table column mapping? Runs the production mapping call (agent/nodes.map_table:
same prompt, same check in code) with each model on every table of the sample files in scripts/test_tables.py,
and compares the answers with the mapping made from the header names there.

What counts most is the last column: with the model's mapping, does each check's rule flag exactly the rows the
answer key names? A mapping can differ from the reference (an extra optional column, say) and still give the same
flags; a wrong date column can't.

    .venv\Scripts\python scripts\compare_table_mapping.py --models openai/gpt-oss-20b --repeat 3
    .venv\Scripts\python scripts\compare_table_mapping.py --models openai/gpt-oss-120b
    .venv\Scripts\python scripts\compare_table_mapping.py --report      side by side from the saved results, no LLM

Groq calls (about 1.5k tokens a table); Groq's daily limit is per model. Each model's results are saved to
reports/table_mapping_<model>.json, so models can be run on different days. Docling reads the pictures with
OCR, so the first part takes a few minutes on CPU.
"""

import argparse
import json
import sys
import time
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from langchain_core.callbacks import get_usage_metadata_callback  # noqa: E402

import test_tables as tt  # noqa: E402  (the sample cases, the header-name mapping, the flag check)
from components import request_context  # noqa: E402
from components import tables as tb  # noqa: E402
from config import SAMPLES_DIR  # noqa: E402

REPORTS = ROOT / "reports"


def slug(model: str) -> str:
    return model.replace("/", "-")


def load_tables(only: list[str] | None = None) -> dict:
    """{file: (doc_type, tables)} for every file in the sample cases (or those whose name contains one of
    `only`), read the way the review reads them."""
    from components.document_loader import convert, sheet_names

    files = {}
    for name, doc_type, _check, _expected in tt.SAMPLE_CASES:
        if name not in files and (not only or any(o in name for o in only)):
            path = SAMPLES_DIR / name
            print(f"  reading {name}", flush=True)
            files[name] = (doc_type, tb.extract_tables(convert(path), path.name, sheet_names(path)))
    return files


def compare(mapping: dict | None, ref: dict | None) -> dict:
    """The model's checked mapping against the header-name one: header row, and each reference role right /
    wrong / missed. Roles the reference doesn't name are 'extra': listed, not counted wrong (the reference only
    names the columns the rules need, so an extra optional column isn't an error by itself)."""
    got = (mapping or {}).get("columns", {})
    if ref is None:
        return {"reference": False, "extra": sorted(got)}
    want = ref["columns"]
    out = {"reference": True,
           "header_ok": mapping is not None and mapping["header_row"] == ref["header_row"],
           "right": sorted(r for r in want if got.get(r) == want[r]),
           "wrong": sorted(r for r in want if r in got and got[r] != want[r]),
           "missed": sorted(r for r in want if r not in got),
           "extra": sorted(r for r in got if r not in want)}
    return out


def run_model(model: str, files: dict, repeat: int) -> dict:
    from agent.llm import RETRY_STATS
    from agent.nodes import map_table

    def bad_answers() -> int:  # retries after the model wrote something other than the tool call
        return RETRY_STATS["tool_use_failed"] + RETRY_STATS["output_parse_failed"]

    runs, retries_before, failures_in_a_row = [], bad_answers(), 0
    for rep in range(1, repeat + 1):
        print(f"\n{model}, run {rep} of {repeat}")
        tables_out, cases_out, stopped = [], [], False
        with request_context.request("compare", "script", user_name="compare_table_mapping"):
            for name, (doc_type, tables) in files.items():
                maps = {}
                for t in tables:
                    ref = tt.map_by_headers(t, tt.SAMPLE_HEADERS[doc_type], doc_type)
                    started = time.perf_counter()
                    with get_usage_metadata_callback() as cb:
                        mapping = map_table(t, doc_type, model=model)
                    ms = round((time.perf_counter() - started) * 1000)
                    usage = list(cb.usage_metadata.values())
                    failures_in_a_row = 0 if usage else failures_in_a_row + 1
                    if failures_in_a_row == 3:  # three calls in a row failed: most likely the daily limit
                        print(f"  {name} {t['location']}: three calls in a row failed; stopping (results so far "
                              "are saved)")
                        stopped = True
                        break
                    if mapping:
                        maps[t["table_id"]] = mapping
                    row = {"file": name, "doc_type": doc_type, "table_id": t["table_id"], "location": t["location"],
                           "rows": len(t["rows"]), "mapping": mapping, "ms": ms, "call_failed": not usage,
                           "input_tokens": sum(u.get("input_tokens", 0) for u in usage),
                           "output_tokens": sum(u.get("output_tokens", 0) for u in usage),
                           **compare(mapping, ref)}
                    tables_out.append(row)
                    print(f"  {name} {t['location']} ({len(t['rows'])} rows): "
                          + ("CALL FAILED (no mapping: its checks fall back to retrieval)" if row["call_failed"] else
                             f"header {'ok' if row['header_ok'] else 'WRONG'}, right {len(row['right'])}, "
                             f"wrong {row['wrong'] or 0}, missed {row['missed'] or 0}, extra {row['extra'] or 0}"
                             if row["reference"] else f"not a register; mapped {row['extra'] or 'nothing'}")
                          + f"  [{row['input_tokens']}+{row['output_tokens']} tokens, {ms} ms]", flush=True)
                if stopped:
                    break
                for case_file, _type, check_id, expected in tt.SAMPLE_CASES:
                    if case_file != name:
                        continue
                    got = tt.flagged(check_id, tables, maps)
                    ok = (len(got) == expected and "<not checked>" not in got) if isinstance(expected, int) \
                        else got == expected
                    cases_out.append({"file": name, "check": check_id, "expected": expected, "got": got, "ok": ok})
                    if not ok:
                        print(f"    {check_id}: expected {expected}, flagged {got}")
        runs.append({"run": rep, "complete": not stopped, "tables": tables_out, "cases": cases_out})
        if stopped:
            break
    return {"model": model, "date": date.today().isoformat(), "repeat": repeat, "runs": runs,
            "tool_use_failed_retries": bad_answers() - retries_before, "summary": summarise(runs)}


def summarise(runs: list[dict]) -> dict:
    tables = [t for r in runs for t in r["tables"]]
    refs = [t for t in tables if t["reference"]]
    cases = [c for r in runs for c in r["cases"]]
    # Stable = every run gave the same mapping for this table
    by_table = {}
    for r in runs:
        for t in r["tables"]:
            m = t["mapping"]
            by_table.setdefault(t["table_id"] + t["file"], set()).add(
                json.dumps(m and {"h": m["header_row"], "c": m["columns"]}, sort_keys=True))
    calls = len(tables)
    return {
        "runs": len(runs), "calls": calls, "calls_failed": sum(t.get("call_failed", False) for t in tables),
        "header_ok": f"{sum(t['header_ok'] for t in refs)}/{len(refs)}",
        "roles_right": sum(len(t["right"]) for t in refs),
        "roles_wrong": sum(len(t["wrong"]) for t in refs),
        "roles_missed": sum(len(t["missed"]) for t in refs),
        "roles_extra": sum(len(t["extra"]) for t in tables),
        "cases_ok": f"{sum(c['ok'] for c in cases)}/{len(cases)}",
        "stable_tables": f"{sum(len(v) == 1 for v in by_table.values())}/{len(by_table)}",
        "tokens_per_call": round(sum(t["input_tokens"] + t["output_tokens"] for t in tables) / calls) if calls else 0,
        "input_tokens": sum(t["input_tokens"] for t in tables),
        "output_tokens": sum(t["output_tokens"] for t in tables),
        "median_ms": sorted(t["ms"] for t in tables)[calls // 2] if calls else 0,
    }


def prices() -> dict:
    """List prices per million tokens from the llm_prices table (Grafana's), if the database is up."""
    try:
        import psycopg

        from config import POSTGRES_URL
        with psycopg.connect(POSTGRES_URL, connect_timeout=3) as c:
            return {m: (float(i), float(o)) for m, i, o in
                    c.execute("SELECT model, input_per_million, output_per_million FROM llm_prices")}
    except Exception:  # noqa: BLE001
        return {}


def report() -> None:
    results = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(REPORTS.glob("table_mapping_*.json"))
               if not p.stem.endswith("_only")]
    if not results:
        sys.exit("No saved results yet: run with --models first.")
    price = prices()
    rows = [("Model", lambda r: f"`{r['model']}`"), ("Date", lambda r: r["date"]), ("Runs", lambda r: r["summary"]["runs"]),
            ("Checks flagging exactly the answer key's rows", lambda r: r["summary"]["cases_ok"]),
            ("Header row right", lambda r: r["summary"]["header_ok"]),
            ("Roles right / wrong / missed", lambda r: f"{r['summary']['roles_right']} / {r['summary']['roles_wrong']} / "
                                                       f"{r['summary']['roles_missed']}"),
            ("Extra roles mapped", lambda r: r["summary"]["roles_extra"]),
            ("Same mapping every run", lambda r: r["summary"]["stable_tables"]),
            ("Tokens per call", lambda r: r["summary"]["tokens_per_call"]),
            ("Median time per call", lambda r: f"{r['summary']['median_ms']} ms"),
            ("Retries after a bad tool call", lambda r: r["tool_use_failed_retries"]),
            ("Calls that failed after retries", lambda r: r["summary"].get("calls_failed", 0)),
            ("List price per 1,000 calls", lambda r: _cost(r, price))]
    lines = ["# Table column mapping: model comparison", "",
             "Written by `scripts/compare_table_mapping.py --report`. Every table of the sample files in "
             "`scripts/test_tables.py` (spreadsheets, OCR'd pictures, a Word table), mapped by the production call "
             "(`agent/nodes.map_table`), compared with the mapping from the header names, then each check's rule run "
             "with the model's mapping.", "",
             "| | " + " | ".join(f"`{r['model']}`" for r in results) + " |",
             "|---|" + "---|" * len(results)]
    for label, get in rows[1:]:
        lines.append(f"| {label} | " + " | ".join(str(get(r)) for r in results) + " |")
    misses = [f"- `{r['model']}` run {run['run']}: {c['file']} {c['check']} expected {c['expected']}, flagged {c['got']}"
              for r in results for run in r["runs"] for c in run["cases"] if not c["ok"]]
    lines += ["", "## Checks whose flags differed from the answer key", ""] + (misses or ["None."])
    out = REPORTS / "table_mapping_comparison.md"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    print(f"\nSaved {out.relative_to(ROOT)}")


def _cost(r: dict, price: dict) -> str:
    if r["model"] not in price or not r["summary"]["calls"]:
        return "no price"
    i, o = price[r["model"]]
    s = r["summary"]
    per_call = (s["input_tokens"] * i + s["output_tokens"] * o) / 1e6 / s["calls"]
    return f"${per_call * 1000:.2f}"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--models", nargs="+", default=[], help="Groq model ids to run")
    parser.add_argument("--repeat", type=int, default=1, help="runs per model (temperature 0 still varies a little)")
    parser.add_argument("--only", nargs="+", help="only the sample files whose name contains one of these "
                        "(results saved as table_mapping_<model>_only.json, not over the full run)")
    parser.add_argument("--report", action="store_true", help="write the side-by-side report from saved results")
    args = parser.parse_args()
    if args.models:
        print("Reading the sample files (Docling; OCR for the pictures)")
        files = load_tables(args.only)
        for model in args.models:
            result = run_model(model, files, args.repeat)
            out = REPORTS / f"table_mapping_{slug(model)}{'_only' if args.only else ''}.json"
            out.write_text(json.dumps(result, indent=1), encoding="utf-8")
            print(f"\n{model}: {json.dumps(result['summary'])}\nSaved {out.relative_to(ROOT)}")
    if args.report or not args.models:
        report()


if __name__ == "__main__":
    main()

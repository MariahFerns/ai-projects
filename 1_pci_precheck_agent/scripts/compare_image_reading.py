r"""How well does each method read our pictures? OCR (Docling, local) vs the vision model (Groq, paid).

    .venv\Scripts\python scripts\compare_image_reading.py

The samples are generated (scripts\generate_samples.py), so the true text of each picture is known exactly.
Each reading is scored against it:
    words      share of the picture's words found in the reading
    values     share of its numbers, addresses, ports, dates and ids found (a wrong digit counts as missed)
    key        the answer key's proving phrases (samples\expected.json) found, which is what retrieval needs
plus, for the vision model, whether it saw the signature the answer key expects.
Writes reports\image_reading.json. Costs a few thousand tokens on the vision model (well under a cent).
"""

import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from components import vision  # noqa: E402
from components.chunker import chunk_document  # noqa: E402
from components.document_loader import convert  # noqa: E402
from config import BASE_DIR, SAMPLES_DIR, VISION_MODEL  # noqa: E402
from generate_samples import SAMPLES  # noqa: E402  (the true text of every sample)

WORD_RE = re.compile(r"[a-z0-9]+")


def truth(blocks: list) -> str:
    parts = []
    for kind, content in blocks:
        parts += [" ".join(map(str, row)) for row in content] if kind == "table" else [content]
    return "\n".join(parts)


def score(reading: str, true_text: str, phrases: list[str]) -> dict:
    words, got = WORD_RE.findall(true_text.lower()), set(WORD_RE.findall(reading.lower()))
    values, got_values = set(vision._VALUE_RE.findall(true_text)), set(vision._VALUE_RE.findall(reading))
    return {"words": round(sum(w in got for w in words) / len(words), 3),
            "values": round(len(values & got_values) / len(values), 3) if values else None,
            "values_missed": sorted(values - got_values),
            "key": round(sum(p.lower() in reading.lower() for p in phrases) / len(phrases), 3) if phrases else None}


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    images = [s for s in SAMPLES if vision.is_image(s["file"])]
    report = {}
    for s in images:
        path = SAMPLES_DIR / s["file"]
        true_text, phrases = truth(s["blocks"]), sorted({p for _, p in s["checks"].values()})
        t = time.perf_counter()
        ocr_text = " ".join(c["text"] for c in chunk_document(convert(path)))
        ocr_s = time.perf_counter() - t
        t = time.perf_counter()
        reading = vision.read_image(path)
        vision_s = time.perf_counter() - t
        report[s["file"]] = {
            "ocr": {**score(ocr_text, true_text, phrases), "seconds": round(ocr_s, 1)},
            "vision": {**score(reading["transcription"], true_text, phrases), "seconds": round(vision_s, 1),
                       "signature": reading["signature"], "signature_expected": s.get("vision", {}).get("signature"),
                       "visual_facts": reading["visual_facts"]},
        }
        print(f"\n=== {s['file']}")
        for method in ("ocr", "vision"):
            r = report[s["file"]][method]
            print(f"  {method:6} words {r['words']:.0%}  values {r['values'] or 0:.0%}  key phrases {r['key'] or 0:.0%}  "
                  f"{r['seconds']}s  missed values: {', '.join(r['values_missed'][:8]) or '-'}")
        v = report[s["file"]]["vision"]
        if v["signature_expected"]:
            print(f"  signature: expected {v['signature_expected']}, vision saw {v['signature']}")
    out = BASE_DIR / "reports" / "image_reading.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps({"vision_model": VISION_MODEL, "images": report}, indent=2), encoding="utf-8")
    print(f"\nSaved {out.relative_to(BASE_DIR)}")


if __name__ == "__main__":
    main()

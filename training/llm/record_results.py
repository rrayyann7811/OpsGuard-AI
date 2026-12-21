"""Recompute paired scores from Colab generations and replace one Markdown block."""

import argparse, json
from pathlib import Path

if __package__:
    from .scoring import score, unique
else:
    from scoring import score, unique

HERE = Path(__file__).resolve().parent
DOC = HERE.parents[1] / "docs/BENCHMARKS.md"
START = "<!-- llm-v3-start -->"
END = "<!-- llm-v3-end -->"


def record(result, folder, doc):
    tables = score(folder, result)
    lines = [
        START,
        "## Colab LoRA evaluation",
        "",
        f"Base model `{result['model']}`. One adapter trained on both prompt variants.",
        "Invalid JSON or unsupported evidence counts as a miss. Brackets show 95% Wilson intervals.",
        "Paired columns give wins/losses and two-sided exact McNemar p against the simple-detector references.",
        "Tests are unadjusted. Test B contains datagen only.",
        "",
    ]
    for split, methods in tables.items():
        lines.extend(
            [
                "### " + ("Original test" if split == "test" else "Test B"),
                "",
                "| Method | Top-1 | Invalid | vs BARO | vs ranker |",
                "|---|---|---|---|---|",
            ]
        )
        for name, row in methods.items():
            k, n = row["correct"], row["n"]
            lo, hi = row["wilson"]
            cells = [
                name.replace("_hints", " + ranker hints"),
                f"{k}/{n} {100*k/n:.1f}% [{lo:.1f}, {hi:.1f}]",
                str(row["invalid"]),
            ]
            for ref in ("baro", "ranker"):
                t = row[ref]
                cells.append(f"{t['wins']}/{t['losses']}, p = {t['p']:.5g}")
            lines.append("| " + " | ".join(cells) + " |")
        lines.append("")
    text = doc.read_text()
    block = "\n".join(lines + [END])
    if START in text:
        left, right = text.split(START)
        text = left + block + right.split(END, 1)[1]
    else:
        text = text.rstrip() + "\n\n" + block + "\n"
    doc.write_text(text)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("results", type=Path)
    args = parser.parse_args()
    record(
        json.loads(args.results.read_text(), object_pairs_hook=unique),
        HERE / "data",
        DOC,
    )

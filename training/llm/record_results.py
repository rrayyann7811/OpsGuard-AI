"""Recompute paired scores from Colab generations and replace one Markdown block."""

import argparse, json
from pathlib import Path

if __package__:
    from .scoring import score, unique, parse_answer
else:
    from scoring import score, unique, parse_answer

HERE = Path(__file__).resolve().parent
DOC = HERE.parents[1] / "docs/BENCHMARKS.md"
START = "<!-- llm-v3-start -->"
END = "<!-- llm-v3-end -->"


def record(result, folder, doc):
    tables = score(folder, result)
    answers = score(folder, result, parse_answer)
    lines = [
        START,
        "## Colab LoRA evaluation",
        "",
        f"Base model `{result['model']}`. One adapter trained on both prompt variants.",
        "Strict scoring requires the complete response to satisfy the original schema and evidence rules.",
        "Lenient scoring reads the first valid JSON object and checks only its root_cause_service against the candidates.",
        "Invalid answers count as misses in both modes. Brackets show 95% Wilson intervals.",
        "Paired columns and invalid counts are shown on separate lines, strict above lenient.",
        "Paired columns give wins/losses and two-sided exact McNemar p against the simple-detector references.",
        "Tests are unadjusted. Test B contains datagen only.",
        "",
    ]
    if "best_epoch" in result:
        lines.extend(
            [f"Best validation checkpoint was epoch {int(result['best_epoch'])}.", ""]
        )
    for split, methods in tables.items():
        lines.extend(
            [
                "### " + ("Original test" if split == "test" else "Test B"),
                "",
                "| Method | Strict top-1 | Lenient top-1 | Invalid | vs BARO | vs ranker |",
                "|---|---|---|---|---|---|",
            ]
        )
        for name, row in methods.items():
            pair = (row, answers[split][name])
            cells = [name.replace("_hints", " + ranker hints")]
            for item in pair:
                k, n = item["correct"], item["n"]
                lo, hi = item["wilson"]
                cells.append(f"{k}/{n} {100*k/n:.1f}% [{lo:.1f}, {hi:.1f}]")
            cells.append("<br>".join(str(item["invalid"]) for item in pair))
            for ref in ("baro", "ranker"):
                cells.append(
                    "<br>".join(
                        f"{t['wins']}/{t['losses']}, p = {t['p']:.5g}"
                        for t in (item[ref] for item in pair)
                    )
                )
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

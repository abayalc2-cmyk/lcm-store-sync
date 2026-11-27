"""The run's report: a CSV file (kept with the GitHub run) and a short summary on the run's page."""
import csv
import os
from collections import Counter
from pathlib import Path

ORDER = {"Failed": 0, "Problem": 1, "Oversold": 1}


class Report:
    def __init__(self, path, title, log=print):
        self.path, self.title, self.log = Path(path), title, log
        self.rows = []

    def add(self, what, name, result, detail=""):
        self.rows.append([what, name, result, str(detail)[:1000]])

    def save(self, apply):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        rows = sorted(self.rows, key=lambda r: (ORDER.get(r[2], 2), r[0], r[1]))
        with open(self.path, "w", newline="", encoding="utf-8-sig") as f:
            out = csv.writer(f)
            out.writerow(["What", "Name", "Result", "Detail"])
            out.writerows(rows)
        counts = Counter((r[0], r[2]) for r in rows)
        lines = [f"## {self.title} ({'APPLY: changes made' if apply else 'TEST: nothing was changed'})", "",
                 "| What | Result | Count |", "|---|---|---|"]
        lines += [f"| {what} | {result} | {n} |" for (what, result), n in sorted(counts.items())]
        notable = [r for r in rows if ORDER.get(r[2], 2) < 2][:40]
        if notable:
            lines += ["", "### Needs attention", "", "| What | Name | Result | Detail |", "|---|---|---|---|"]
            lines += ["| " + " | ".join(c.replace("|", "/").replace("\n", " ") for c in r) + " |" for r in notable]
        lines += ["", f"Full list: download **report** at the bottom of this run's page ({self.path.name})."]
        summary = "\n".join(lines)
        for (what, result), n in sorted(counts.items()):
            self.log(f"{what}: {n} {result.lower()}")
        if os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
                f.write(summary + "\n")
        return rows

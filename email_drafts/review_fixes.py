"""
Hand corrections from the EMAIL-1214 read-through (every draft read against its stored evidence, 14 Dec 2026).
Each entry replaces one sentence that the evidence does not support (a guess about the business or a wrong spelling),
or fixes whitespace. Usage: python email_drafts/review_fixes.py out/drafts-<runId>.jsonl  (rewrites jsonl + csv in place).
"""
import csv
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from draft_contract import tidy, validate_record  # noqa: E402

# (businessName, where, old text, new text, why)
FIXES = [
    ("Megamind Academic classes", "followups.0",
     "without worrying about builder subdomains changing or disappearing.", "without the builder name in it.",
     "guess that builder subdomains disappear; nothing in the evidence says so"),
    ("Ample Convent School", "followups.0",
     "It also looks more established on printed materials like admission brochures or school bags.",
     "It is also easy to put on a printed notice.", "admission brochures / school bags: invented details about the school"),
    ("Swaram Dental Clinic", "followups.1", "Hinjewadi", "Hinjawadi", "city is spelled Hinjawadi in the listing"),
    ("Narayani Hospital", "followups.1", "Thank you for your care and service to the community.", "Thank you for your time.",
     "claim about community service is not in the evidence"),
    ("Aadharshila Sainik Academy", "followups.0", "for parents to remember", "for people to remember",
     "who the customers are is not in the evidence"),
    ("Wellness Physiotherapy Clinic", "draft", "find one clear list of your care", "see your clinic's details on one clear page",
     "unclear wording"),
]


def main(path: str) -> None:
    p = Path(path)
    recs = [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]
    applied = 0
    for r in recs:
        # whitespace: the draft keeps its paragraph breaks, everything else is one line
        head, _, rest = r["draft"].partition("\n\n")
        body, _, tail = rest.partition("\n\nRegards,")
        r["draft"] = head + "\n\n" + tidy(body) + "\n\nRegards," + tail
        r["draft"] = r["draft"].replace(" team, Your page", " team, your page")
        r["followups"] = [tidy(x) for x in r["followups"]]
        for name, where, old, new, _why in FIXES:
            if r["businessName"] != name:
                continue
            if where == "draft":
                if old in r["draft"]:
                    r["draft"] = r["draft"].replace(old, new); applied += 1
            else:
                i = int(where.split(".")[1])
                if old in r["followups"][i]:
                    r["followups"][i] = r["followups"][i].replace(old, new); applied += 1
        problems = validate_record(r)
        assert not problems, (r["businessName"], problems)
    p.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in recs), encoding="utf-8", newline="\n")
    csv_path = p.with_suffix(".csv")
    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["business", "city", "category", "score", "email", "source_page", "subject", "draft", "followup_1", "followup_2", "language"])
        for r in recs:
            w.writerow([r["businessName"], r["city"], r["category"], r["score"], r["publicEmail"], r["profileUrl"],
                        r["draft"].split("\n", 1)[0].removeprefix("Subject: "), r["draft"], r["followups"][0], r["followups"][1], r["language"]])
    print(f"{len(recs)} records, {applied} text fixes applied, all valid")


if __name__ == "__main__":
    main(sys.argv[1])

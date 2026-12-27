"""Check *real* output files against an accepted batch CSV (all rows must have succeeded).
Prints observations; does not invent lost/duplicate counts or interpret a DLQ.
"""
from argparse import ArgumentParser
from collections import Counter
from pathlib import Path
import csv,json
def main():
    p=ArgumentParser(description=__doc__)
    p.add_argument("--accepted-csv",required=True)
    p.add_argument("--data",default="data")
    a=p.parse_args();root=Path(a.data)
    with open(a.accepted_csv,newline="",encoding="utf-8") as f: expected={r["id"] for r in csv.DictReader(f)}
    out=[json.loads(line) for line in (root/"outbox.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    timebook=json.loads((root/"timetable.json").read_text(encoding="utf-8"))
    rows=[e for es in timebook.values() for e in es]
    t=Counter(e["exam_id"] for e in rows);n=Counter(e["exam_id"] for e in out)
    print(json.dumps({"expected_unique_accepted_exams":len(expected),
          "notifier_unique_exams":len(n),"notifier_worker_counts":dict(Counter(e["worker"] for e in out)),
          "notifier_missing_relative_to_csv":sorted(expected-n.keys()),
          "notifier_duplicates":{k:v for k,v in n.items() if v>1},
          "timetable_rows":len(rows),"timetable_unique_exams":len(t),
          "timetable_missing":sorted(expected-t.keys()),"timetable_unexpected":sorted(t.keys()-expected),
          "timetable_duplicates":{k:v for k,v in t.items() if v>1}},indent=2))
if __name__=="__main__":main()

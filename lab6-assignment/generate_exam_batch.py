"""Generate fresh synthetic test inputs matching the provided Lab 5 CLI.
Not a measurement or a completed assignment report.
Usage: python generate_exam_batch.py --output exams_30.csv
"""
from argparse import ArgumentParser
from csv import DictWriter
from datetime import date, timedelta
from pathlib import Path

FIELDS = ["id", "course_code", "day", "start_hour", "end_hour", "students_count"]

def make_rows(first_id: int, first_day: date, count: int):
    if first_id < 100 or count < 1 or first_day < date.today():
        raise ValueError("Use IDs >=100, count >=1, future or today's date.")
    for i in range(count):
        # One room of capacity >= 60 can accommodate 5 non-overlapping exams/day.
        start = 8 + (i % 5) * 2
        yield dict(id=f"E{first_id+i}", course_code=f"CS{100+i%900}",
                   day=(first_day+timedelta(days=i//5)).isoformat(),
                   start_hour=start, end_hour=start+2, students_count=20+(i%41))

if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--output", default="exams_30.csv")
    parser.add_argument("--count", type=int, default=30)
    parser.add_argument("--first-id", type=int, default=700)
    parser.add_argument("--first-day", type=date.fromisoformat, default=date.today()+timedelta(days=1))
    args = parser.parse_args()
    target = Path(args.output)
    with target.open("x", encoding="utf-8", newline="") as f:
        w = DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(make_rows(args.first_id, args.first_day, args.count))
    print(f"Generated {args.count} synthetic input rows: {target}")

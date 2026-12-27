"""Runs the Lab 6 and Lab 7 experiments with Docker Compose and writes both README.md files.
Run from this folder:  python collect.py   (it resets this project's Docker volumes)."""
import collections, json, subprocess, time, urllib.error, urllib.request
from datetime import date, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE = "http://127.0.0.1:8001"

def run(*args, check=True):
    p = subprocess.run(["docker", *args], cwd=HERE, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if check and p.returncode:
        raise SystemExit(f"docker {' '.join(args)} failed:\n{p.stderr[-2000:]}")
    return (p.stdout + ("" if p.stdout else p.stderr)).strip()

def dc(*args, **kw):
    return run("compose", *args, **kw)

def need(ok, message):
    if not ok:
        raise SystemExit("CHECK FAILED: " + message)

def wait_healthy(timeout=180):
    end = time.time() + timeout
    while time.time() < end:
        ids = dc("ps", "-q").split()
        states = [run("inspect", "-f", "{{.State.Health.Status}}", i) for i in ids]
        if ids and all(s == "healthy" for s in states):
            return
        time.sleep(3)
    raise SystemExit("services did not become healthy:\n" + dc("ps"))

def http(path, data=None, key=None):
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Idempotency-Key"] = key
    req = urllib.request.Request(BASE + path, data=json.dumps(data).encode() if data else None, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()

def day(n):
    return (date.today() + timedelta(days=n)).isoformat()

def schedule(exam_id, start):
    return http("/exams", dict(id=exam_id, course_code="CS101", day=day(60), start_hour=start,
                               end_hour=start + 2, students_count=30), exam_id)

def read(name):
    return dc("exec", "-T", "timetable", "sh", "-c", f"cat /app/data/{name} 2>/dev/null || true")

def queues():
    return dc("exec", "-T", "rabbitmq", "rabbitmqctl", "-q", "list_queues", "name", "messages", "consumers")

def settle():
    for _ in range(60):
        rows = [l.split() for l in queues().splitlines()]
        if all(r[1] == "0" for r in rows if r and r[0].endswith("scheduled")):
            return
        time.sleep(2)
    raise SystemExit("queues did not empty")

def batch(first, offset, stop_one=False):
    path = f"/tmp/{first}.csv"
    dc("exec", "-T", "exam-scheduler", "python", "/app/generate_exam_batch.py", "--output", path,
       "--count", "30", "--first-id", str(first), "--first-day", day(offset))
    out = dc("exec", "-T", "exam-scheduler", "python", "/app/exams.py", "--base-url", "http://127.0.0.1:8001",
             "--log-file", f"/tmp/{first}.log", "schedule-batch", path)
    need("New: 30" in out, "not all 30 exams were accepted:\n" + out[-800:])
    ids = {f"E{first + i}" for i in range(30)}
    stopped = ""
    if stop_one:
        done = 0
        for _ in range(100):
            done = len(read("outbox.jsonl").splitlines())
            if done >= 10:
                break
        victim = dc("ps", "-q", "notifier").split()[-1]
        run("stop", victim)
        stopped = f"One notifier ({victim[:12]}) was stopped after {done} of 30 emails."
    settle()
    emails = [e for e in map(json.loads, read("outbox.jsonl").splitlines()) if e["exam_id"] in ids]
    rows = [e["exam_id"] for es in json.loads(read("timetable.json")).values() for e in es if e["exam_id"] in ids]
    need(len(rows) == 30 and set(rows) == ids, "timetable does not hold each exam exactly once")
    sent = {e["exam_id"] for e in emails}
    need(len(sent) == len(emails), "duplicate email found")
    summary = "\n".join([
        f"accepted exams: 30", f"emails per worker: {dict(collections.Counter(e['worker'] for e in emails))}",
        f"emails total: {len(emails)}", f"exams with no email (see notifier.dead): {sorted(ids - sent) or 'none'}",
        f"timetable rows: {len(rows)}, distinct exams: {len(set(rows))}", "", "queues:", queues()])
    return ids, stopped, summary

def block(text):
    return "```text\n" + text.strip() + "\n```"

def main():
    print("1/5 build and start")
    dc("down", "-v", "--remove-orphans")
    dc("build")
    dc("up", "-d")
    wait_healthy()
    uids = "\n".join(f"{s} uid={dc('exec', '-T', s, 'id', '-u')}" for s in
                     ("room-booking", "exam-scheduler", "notifier", "timetable"))
    need("uid=0\n" not in uids + "\n", "a container runs as root")
    images = dc("images")

    print("2/5 rebuild time")
    source = HERE / "exam-scheduler" / "main.py"
    original = source.read_bytes()
    try:
        source.write_bytes(original + f"\n# rebuild test {time.time()}\n".encode())
        start = time.time()
        p = subprocess.run(["docker", "compose", "--progress", "plain", "build", "exam-scheduler"], cwd=HERE,
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        seconds = time.time() - start
        need(p.returncode == 0, "rebuild failed")
        lines = (p.stdout + p.stderr).splitlines()
        cached = [f"{a}\n{b}" for a, b in zip(lines, lines[1:]) if "pip install" in a and "CACHED" in b]
    finally:
        source.write_bytes(original)
    need(cached, "the pip install layer was not reused")

    print("3/5 stop and recover Room Booking")
    health = []
    def probe(title):
        health.append(f"--- {title}")
        for kind in ("live", "ready"):
            code, body = http("/health/" + kind)
            health.append(f"{kind}: {code} {body}")
        health.append(dc("ps", "-a", "--format", "{{.Service}}  {{.Status}}"))
    probe("all healthy")
    dc("stop", "room-booking")
    time.sleep(40)
    probe("room-booking stopped")
    code, body = schedule("E501", 8)
    need(code >= 500, "expected an error while room-booking is stopped")
    health.append(f"new exam: {code} {body}")
    dc("start", "room-booking")
    wait_healthy()
    probe("room-booking started again")
    code, body = schedule("E502", 10)
    need(code == 201, "scheduling did not recover")
    health.append(f"new exam: {code} {body}")
    health_log = "\n".join([l for l in dc("logs", "-t", "exam-scheduler").splitlines()
                            if "POST /exams" in l or "event_published" in l][-4:])

    print("4/5 two notifiers, one stopped; then three notifiers")
    dc("up", "-d", "--scale", "notifier=2")
    wait_healthy()
    _, stopped, lab6_numbers = batch(600, 5, stop_one=True)
    logs = dc("logs", "-t", "notifier").splitlines()
    retries = [l for l in logs if '"retry"' in l]
    need(retries, "no retry happened; run again")
    retried = retries[0].split('"message_id": "')[1].split('"')[0]
    for l in retries:
        mid = l.split('"message_id": "')[1].split('"')[0]
        if any(mid in x and '"handled"' in x for x in logs):
            retried = mid
            break
    retry_lines = "\n".join(sorted((l for l in logs if retried in l), key=lambda l: l.split("|", 1)[-1]))
    dead = "\n".join(l for l in logs if "to_dlq" in l) or "No message reached the dead-letter queue in this run."

    dc("up", "-d", "--scale", "notifier=3")
    wait_healthy()
    ps = dc("ps")
    ids, _, scale_numbers = batch(700, 20)
    handled = {}
    for l in dc("logs", "-t", "notifier").splitlines():
        if '"handled"' in l and any(f'"{i}"' in l for i in ids):
            handled.setdefault(l.split('"worker": "')[1].split('"')[0], l)

    print("5/5 three Room Booking copies")
    dc("up", "-d", "--scale", "room-booking=3", "--scale", "notifier=3")
    wait_healthy()
    results = []
    for n in (1, 2, 3):
        code = ("import urllib.request as u,json;"
                f"b=json.dumps(dict(room_id='LAB-A',date='{day(90)}',start_hour=8,end_hour=10,purpose='copy {n}')).encode();"
                f"r=u.Request('http://127.0.0.1:8000/bookings/test-{n}',data=b,method='PUT',headers={{'Content-Type':'application/json'}});"
                "print(u.urlopen(r).status);"
                f"print(u.urlopen('http://127.0.0.1:8000/bookings?room_id=LAB-A&date={day(90)}').read().decode())")
        status, bookings = dc("exec", "-T", "--index", str(n), "room-booking", "python", "-c", code).splitlines()[-2:]
        results.append(f"copy {n}: PUT -> {status}, bookings: {bookings}")
    dc("up", "-d", "--scale", "room-booking=1", "--scale", "notifier=1")

    lab6 = f"""# Lab 6: Exam Events

## Run
```powershell
docker run -d --name lab6-rabbit -p 5672:5672 -p 15672:15672 rabbitmq:4-management
pip install -r requirements.txt
```
Open five terminals in this folder and run `$env:PYTHONPATH=(Get-Location).Path` in each, then one command per terminal:
```powershell
python -m uvicorn main:app --app-dir room-booking --port 8000
python -m uvicorn main:app --app-dir exam-scheduler --port 8001
$env:WORKER_ID="notifier-a"; python notifier.py
$env:WORKER_ID="notifier-b"; python notifier.py
python timetable.py
```
Add a room and schedule 30 exams with the Lab 5 client:
```powershell
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/rooms -ContentType "application/json" -Body '{{"id":"LAB-A","building":"Demo","capacity":100}}'
python generate_exam_batch.py --output exams_run.csv --count 30 --first-id 800
python exams.py schedule-batch exams_run.csv
```

## Design
The scheduler publishes a persistent `exam.scheduled` message to the topic exchange `exams.events` in the background, so the office does not wait. Each consumer has its own durable queue and dead-letter queue. A consumer acks only after its work, retries after 1 s and 2 s, and dead-letters on the third failure or a malformed message. SQLite keeps handled message IDs, so a redelivery adds no second email or row.

If the broker is down, the exam is still scheduled and `event_publish_failed` is logged. That event is not sent later, because there is no producer outbox.

## Step 4 results
30 exams with a 30% notifier failure rate and two notifiers, run with the Lab 7 Compose stack. Worker names are container IDs.

{stopped}

{block(lab6_numbers)}

Retries: {len(retries)}

Log lines of one retried event:
{block(retry_lines)}

Dead-letter log:
{block(dead)}
"""
    lab7 = f"""# Lab 7: The Exam System in One Command

```powershell
docker compose up --build -d
```
Optional settings: copy `.env.example` to `.env` (the same values are the defaults). Scheduler: http://127.0.0.1:8001, RabbitMQ page: http://127.0.0.1:15672 (labuser / lab-local-password).

## docker compose ps (notifier scaled to 3)
{block(ps)}

## 1. Images and rebuild
Libraries are installed before the code is copied, `.dockerignore` limits the build context, and containers do not run as root.
{block(uids)}
Image sizes:
{block(images)}
Rebuild after changing one `.py` file: **{seconds:.1f} s**. The library layer was reused:
{block(cached[0])}

## 2 and 3. Health, stop and recovery
{block(chr(10).join(health))}
{block(health_log)}
While Room Booking is stopped the scheduler stays live but is not ready, Docker marks it unhealthy and new exams get an error. After the restart it is ready again and scheduling works. Room Booking keeps data in memory, so earlier bookings are lost; the demo rooms are seeded again.

## 4. Three notifiers, 30 exams
{block(scale_numbers)}
Messages already in `notifier.dead` from the previous experiment stay there; the list of exams with no email refers to this batch only.
{block(chr(10).join(handled.values()))}
The three workers consume one queue, so RabbitMQ shares the messages between them. The split does not have to be equal.

## Room Booking as 3 copies
It starts as 3 copies, but it is **not safe today**: each copy accepted the same room and hour.
{block(chr(10).join(results))}
Each copy has its own in-memory data. It needs a shared database, a transaction or constraint that rejects overlapping bookings, and shared idempotency records.
"""
    (HERE / "README.md").write_text(lab7, encoding="utf-8")
    other = HERE.parent / "lab6-assignment" / "README.md"
    if other.parent.is_dir():
        other.write_text(lab6, encoding="utf-8")
    print("ALL CHECKS PASSED. Both README.md files were written.")

if __name__ == "__main__":
    main()

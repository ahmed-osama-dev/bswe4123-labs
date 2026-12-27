# Lab 6: Exam Events

> Test environment: Linux with Docker Compose. `python:3.12-slim` and `rabbitmq:4-management` were locally built Ubuntu substitutes, so image sizes and build time differ from the official images.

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
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/rooms -ContentType "application/json" -Body '{"id":"LAB-A","building":"Demo","capacity":100}'
python generate_exam_batch.py --output exams_run.csv --count 30 --first-id 800
python exams.py schedule-batch exams_run.csv
```

## Design
The scheduler publishes a persistent `exam.scheduled` message to the topic exchange `exams.events` in the background, so the office does not wait. Each consumer has its own durable queue and dead-letter queue. A consumer acks only after its work, retries after 1 s and 2 s, and dead-letters on the third failure or a malformed message. SQLite keeps handled message IDs, so a redelivery adds no second email or row.

If the broker is down, the exam is still scheduled and `event_publish_failed` is logged. That event is not sent later, because there is no producer outbox.

## Step 4 results
30 exams with a 30% notifier failure rate and two notifiers, run with the Lab 7 Compose stack. Worker names are container IDs.

One notifier (578514dba7ef) was stopped after 10 of 30 emails.

```text
accepted exams: 30
emails per worker: {'578514dba7ef': 12, 'f78acd1484a4': 17}
emails total: 29
exams with no email (see notifier.dead): ['E618']
timetable rows: 30, distinct exams: 30

name	messages	consumers
notifier.dead	1	0
timetable.exam.scheduled	0	1
notifier.exam.scheduled	0	1
timetable.dead	0	0
```

Retries: 7

Log lines of one retried event:
```text
notifier-2  | 2026-12-27T08:33:19.207959226Z {"action": "retry", "worker": "578514dba7ef", "kind": "notifier", "message_id": "010271f0-9745-5812-a0a0-75ea763f8370", "failed_attempt": 1, "next_attempt": 2, "backoff_seconds": 1, "error": "RuntimeError"}
notifier-1  | 2026-12-27T08:33:22.961657214Z {"action": "handled", "worker": "f78acd1484a4", "kind": "notifier", "message_id": "010271f0-9745-5812-a0a0-75ea763f8370", "exam_id": "E609"}
```

Dead-letter log:
```text
notifier-1  | 2026-12-27T08:33:24.971412158Z {"action": "attempts_exhausted_to_dlq", "worker": "f78acd1484a4", "kind": "notifier", "message_id": "5567d1b0-b4c6-55f7-8811-736ac4fe3fc7", "attempts": 3, "error": "RuntimeError"}
```

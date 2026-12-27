# Lab 6 — Exam Events for Everyone Who Needs Them

**Reviewable assistance draft, not a final submitted report.** Built on the supplied colleague's Lab 5 source at commit `b17c334796687891d713eb17c6e0db8106c2aaaa`. Review, understand, adapt, and keep only code you can explain. The reports must use the user's own measured results.

## Architecture

- Existing FastAPI room booking and scheduler, and Lab 5 CLI retained.
- Scheduler enqueues one `exam.scheduled` message after successful booking and idempotency state publication. Network publishing happens in an asynchronous background task and does not wait for notifier/timetable. Broker failure logs an event-publish failure; the booking still succeeds. It is best effort on scheduler/broker outage, not a transactional producer outbox.
- Durable topic exchange `exams.events` and two durable queues `notifier.exam.scheduled` and `timetable.exam.scheduled`. Persistent message, confirmed/mandatory publish, stable UUID from booking ID. Both queue bindings are declared before publishing.
- Worker retries to the **failed queue only** with same message ID and attempt header, after 1s and 2s; third failure or malformed message is rejected to its configured DLQ. Replacement publication is confirmed before the original is acked. If replacement fails, retain/requeue the original.
- Two competing notifier workers share the same queue and **same local data volume**. A SQLite unique message/exam ledger serializes deduplication; outbox JSON lines and timetable JSON are atomic projections. Redelivery after a crash repairs the projection and does not append another simulated email. No real emails are sent.
- Delivery is at-least-once; duplicates are possible on the wire, and deduplication protects the simulated local side effects. There is no distributed exactly-once guarantee. A scheduler process crash before publishing or broker outage can lose the event; a persistent producer outbox would be needed to close that limitation.

## Run locally (PowerShell)

Install Python dependencies in a virtual environment:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

Run a **local** RabbitMQ broker (Docker Desktop or a pre-installed RabbitMQ). For example:

```powershell
docker run -d --name bswe-lab6-broker -p 127.0.0.1:5672:5672 -p 127.0.0.1:15672:15672 -v bswe-lab6-broker:/var/lib/rabbitmq rabbitmq:4-management
```

Use five terminals, virtual environment active in each, all from `lab6-assignment` root. Replace the default RabbitMQ URL if you configured a different local broker.

1. Room booking: `$env:PYTHONPATH=(Get-Location).Path; $env:FAILURE_RATE="0"; python -m uvicorn main:app --app-dir room-booking --host 127.0.0.1 --port 8000`
2. Scheduler: `$env:PYTHONPATH=(Get-Location).Path; $env:DROP_FIRST_REPLY="0"; $env:ROOM_BOOKING_URL="http://127.0.0.1:8000"; python -m uvicorn main:app --app-dir exam-scheduler --host 127.0.0.1 --port 8001`
3. Notifier A: `$env:WORKER_ID="notifier-a"; $env:NOTIFIER_FAILURE_RATE="0.3"; python notifier.py`
4. Notifier B: `$env:WORKER_ID="notifier-b"; $env:NOTIFIER_FAILURE_RATE="0.3"; python notifier.py`
5. Timetable: `$env:WORKER_ID="timetable"; python timetable.py`

All worker terminals use the same current directory (and default `./data`), or explicitly set the same `DATA_DIR`. Local RabbitMQ management page: http://127.0.0.1:15672, default guest/guest for a local non-public lab.

### Seed rooms and conduct the 30-exam experiment

A new Lab 5 room service starts with no rooms. In a sixth terminal:

```powershell
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/rooms -ContentType "application/json" -Body '{"id":"LAB-A","building":"Demo","capacity":100}'
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/rooms -ContentType "application/json" -Body '{"id":"LAB-B","building":"Demo","capacity":150}'
python generate_exam_batch.py --output batch_a.csv --count 15 --first-id 800
python generate_exam_batch.py --output batch_b.csv --count 15 --first-id 815 --first-day (Get-Date).AddDays(4).ToString("yyyy-MM-dd")
python exams.py --log-file client_a.log schedule-batch batch_a.csv
```

Observe worker logs and RabbitMQ queue counts. Stop notifier A halfway (Ctrl+C) and keep notifier B and timetable active. Run the next 15 exams:

```powershell
python exams.py --log-file client_b.log schedule-batch batch_b.csv
```

Confirm 30 unique accepted IDs (no rejected/unknown), wait for queue ready/unacked counts to settle, inspect both DLQs, and combine accepted CSV rows only. For a batch where all 30 rows succeeded, use the generated combined file or concatenate the two actual accepted inputs. Then run `python check_outputs.py --accepted-csv accepted.csv --data data`. Inspect actual outbox rows per worker, retries and DLQ message IDs. A simulated notification may remain in a DLQ after three failures; timetable should still contain every accepted exam exactly once. No fixed 10/15 split of workers is promised.

Test duplicate delivery using a replay of the same scheduler idempotency key. For an independent broker outage test, stop only RabbitMQ, schedule a valid new exam on a running room service, and check if the scheduler returns a booking and logs `event_publish_failed`. Restart broker and workers; do not assert previously failed publications were recovered (there is no persistent producer outbox).

## Tests conducted in the preparation environment

`python -m unittest discover -s tests -v`: **13/13 passed** with actual local SQLite and mock AMQP channel. Tests include stable ID, malformed rejection, acknowledgment after projection, redelivery dedup, same-queue retries, requeue on unconfirmed replacement, third failure, 30 unique timetable rows in a local store, three competing threads on a duplicate, projection crash repair and conflicting identity. These are not actual broker delivery/distribution measurements.

RabbitMQ and Docker were not available in the preparation environment. Run the actual 30-exam broker experiment above on your machine; do not use mock test counts as your submission observations.

## Lab 6 evidence (fill from actual runs)
- Actual command output and 30 accepted IDs:
- Notifier A/B sent (unique simulated lines):
- Retry log, message ID and attempt:
- DLQ names, count and IDs:
- Timetable total / unique IDs:
- Explanation in your own words:

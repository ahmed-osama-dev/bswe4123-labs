# Lab 7: The Exam System in One Command

```powershell
docker compose up --build -d
```
Optional settings: copy `.env.example` to `.env` (the same values are the defaults). Scheduler: http://127.0.0.1:8001, RabbitMQ page: http://127.0.0.1:15672 (labuser / lab-local-password).

## docker compose ps (notifier scaled to 3)
```text
NAME                               IMAGE                            COMMAND                  SERVICE          CREATED              STATUS                        PORTS
lab7-assignment-exam-scheduler-1   lab7-assignment-exam-scheduler   "uvicorn main:app --…"   exam-scheduler   29 seconds ago       Up 27 seconds (healthy)       127.0.0.1:8001->8001/tcp
lab7-assignment-notifier-1         lab7-assignment-notifier         "python notifier.py"     notifier         About a minute ago   Up About a minute (healthy)   
lab7-assignment-notifier-2         lab7-assignment-notifier         "python notifier.py"     notifier         29 seconds ago       Up 6 seconds (healthy)        
lab7-assignment-notifier-3         lab7-assignment-notifier         "python notifier.py"     notifier         8 seconds ago        Up 7 seconds (healthy)        
lab7-assignment-rabbitmq-1         rabbitmq:4-management            "docker-entrypoint.s…"   rabbitmq         About a minute ago   Up About a minute (healthy)   4369/tcp, 5671-5672/tcp, 15671/tcp, 15691-15692/tcp, 25672/tcp, 127.0.0.1:15672->15672/tcp
lab7-assignment-room-booking-1     lab7-assignment-room-booking     "uvicorn main:app --…"   room-booking     About a minute ago   Up 35 seconds (healthy)       8000/tcp
lab7-assignment-timetable-1        lab7-assignment-timetable        "python timetable.py"    timetable        About a minute ago   Up About a minute (healthy)
```

## 1. Images and rebuild
Libraries are installed before the code is copied, `.dockerignore` limits the build context, and containers do not run as root.
```text
room-booking uid=10001
exam-scheduler uid=10001
notifier uid=10001
timetable uid=10001
```
Image sizes:
```text
CONTAINER                          REPOSITORY                       TAG                 PLATFORM            IMAGE ID            SIZE                CREATED
lab7-assignment-exam-scheduler-1   lab7-assignment-exam-scheduler   latest              linux/amd64         9fcbb41e291b        49.6MB              18 seconds ago
lab7-assignment-notifier-1         lab7-assignment-notifier         latest              linux/amd64         51fc822dbfe4        49.6MB              18 seconds ago
lab7-assignment-rabbitmq-1         rabbitmq                         4-management        linux/amd64         55a4d0c7057d        139MB               12 days ago
lab7-assignment-room-booking-1     lab7-assignment-room-booking     latest              linux/amd64         62ebaee85543        49.6MB              18 seconds ago
lab7-assignment-timetable-1        lab7-assignment-timetable        latest              linux/amd64         834abdda9dd6        49.6MB              18 seconds ago
```
Rebuild after changing one `.py` file: **0.5 s**. The library layer was reused:
```text
#7 [base 4/4] RUN pip install --no-cache-dir -r requirements.txt     && groupadd --gid 10001 lab     && useradd --uid 10001 --gid lab --no-create-home lab     && mkdir -p /app/data /app/service     && touch /app/data/.keep     && chown -R lab:lab /app
#7 CACHED
```

## 2 and 3. Health, stop and recovery
```text
--- all healthy
live: 200 {"status":"live","service":"exam-scheduler"}
ready: 200 {"status":"ready","room_booking":"ready"}
exam-scheduler  Up 8 seconds (healthy)
notifier  Up 8 seconds (healthy)
rabbitmq  Up 14 seconds (healthy)
room-booking  Up 14 seconds (healthy)
timetable  Up 8 seconds (healthy)
--- room-booking stopped
live: 200 {"status":"live","service":"exam-scheduler"}
ready: 503 {"status":"not_ready","room_booking":"unavailable"}
exam-scheduler  Up 48 seconds (unhealthy)
notifier  Up 48 seconds (healthy)
rabbitmq  Up 54 seconds (healthy)
room-booking  Exited (0) 40 seconds ago
timetable  Up 48 seconds (healthy)
new exam: 503 {"status_code":503,"code":"SERVICE_UNAVAILABLE","message":"Room Booking Service unreachable while fetching rooms","request_id":"1ef628c4-77e7-4605-a6fa-dd4c9dbb2975"}
--- room-booking started again
live: 200 {"status":"live","service":"exam-scheduler"}
ready: 200 {"status":"ready","room_booking":"ready"}
exam-scheduler  Up 58 seconds (healthy)
notifier  Up 58 seconds (healthy)
rabbitmq  Up About a minute (healthy)
room-booking  Up 6 seconds (healthy)
timetable  Up 58 seconds (healthy)
new exam: 201 {"exam_id":"E502","course_code":"CS101","day":"2027-02-25","start_hour":10,"end_hour":12,"students_count":30,"room":{"id":"LAB-A","building":"Demo","capacity":100},"booking":{"room_id":"LAB-A","date":"2027-02-25","start_hour":10,"end_hour":12,"purpose":"Exam CS101 (E502)","booking_id":"exam-E502"}}
```
```text
exam-scheduler-1  | 2026-12-27T08:59:30.887073435Z INFO:     172.18.0.1:47366 - "POST /exams HTTP/1.1" 503 Service Unavailable
exam-scheduler-1  | 2026-12-27T08:59:37.759243811Z INFO:     172.18.0.1:60946 - "POST /exams HTTP/1.1" 201 Created
exam-scheduler-1  | 2026-12-27T08:59:37.803768726Z {"action": "event_published", "message_id": "5b30d2e0-9663-5fce-a413-b2b7cb69a8b8", "exam_id": "E502"}
```
While Room Booking is stopped the scheduler stays live but is not ready, Docker marks it unhealthy and new exams get an error. After the restart it is ready again and scheduling works. Room Booking keeps data in memory, so earlier bookings are lost; the demo rooms are seeded again.

## 4. Three notifiers, 30 exams
```text
accepted exams: 30
emails per worker: {'5eb27f25e545': 2, '0748b1545d40': 16, 'd8ac0373dd32': 12}
emails total: 30
exams with no email (see notifier.dead): none
timetable rows: 30, distinct exams: 30

queues:
name	messages	consumers
timetable.dead	0	0
notifier.dead	1	0
timetable.exam.scheduled	0	1
notifier.exam.scheduled	0	3
```
Messages already in `notifier.dead` from the previous experiment stay there; the list of exams with no email refers to this batch only.
```text
notifier-3  | 2026-12-27T09:00:06.957223282Z {"action": "handled", "worker": "0748b1545d40", "kind": "notifier", "message_id": "15f4cc6f-2e2e-577f-acae-882d3a224961", "exam_id": "E701"}
notifier-1  | 2026-12-27T09:00:06.940207347Z {"action": "handled", "worker": "5eb27f25e545", "kind": "notifier", "message_id": "561d2d19-cfc3-58ad-83fc-c579c4868711", "exam_id": "E700"}
notifier-2  | 2026-12-27T09:00:06.978213132Z {"action": "handled", "worker": "d8ac0373dd32", "kind": "notifier", "message_id": "870c18a6-bd74-598d-8b47-64a4c58ecde7", "exam_id": "E702"}
```
The three workers consume one queue, so RabbitMQ shares the messages between them. The split does not have to be equal.

## Room Booking as 3 copies
It starts as 3 copies, but it is **not safe today**: each copy accepted the same room and hour.
```text
copy 1: PUT -> 201, bookings: [{"room_id":"LAB-A","date":"2027-03-27","start_hour":8,"end_hour":10,"purpose":"copy 1","booking_id":"test-1"}]
copy 2: PUT -> 201, bookings: [{"room_id":"LAB-A","date":"2027-03-27","start_hour":8,"end_hour":10,"purpose":"copy 2","booking_id":"test-2"}]
copy 3: PUT -> 201, bookings: [{"room_id":"LAB-A","date":"2027-03-27","start_hour":8,"end_hour":10,"purpose":"copy 3","booking_id":"test-3"}]
```
Each copy has its own in-memory data. It needs a shared database, a transaction or constraint that rejects overlapping bookings, and shared idempotency records.

# Lab 5 Assignment — A Safe Client for the Exams Office

## 1. Project Overview

This project implements a fault-tolerant exam scheduling system using two FastAPI microservices and a command-line client (`exams.py`).

The main goal is to handle network failures safely and prevent duplicate exam bookings, even when a request succeeds but its response is lost.

The project consists of three main parts:

- **Room Booking Service:** Manages available rooms and room bookings on port `8000`.
- **Exam Scheduler Service:** Schedules exams on port `8001` by communicating with the Room Booking Service.
- **CLI Client (`exams.py`):** Allows users to list rooms, schedule an exam, view a booking, and schedule multiple exams from a CSV file.

### Main Features

- Schedule individual exams or process multiple exams from a CSV file.
- Use `Idempotency-Key` to prevent duplicate bookings.
- Retry failed requests safely using the same idempotency key.
- Resume batch processing after interruption.
- Handle rejected and unknown outcomes.
- Use request IDs and structured JSON logs to trace operations.
- Measure request durations across the client and both services.

## 2. Project Structure

```text
lab5-assignment/
│
├── exams.py
├── exams.csv
├── observability.py
│
├── room-booking/
│   ├── main.py
│   └── ...
│
├── exam-scheduler/
│   ├── main.py
│   └── ...
│
└── README.md
```

## 3. Requirements

The project requires:

- Python 3.8 or newer
- FastAPI
- Uvicorn
- HTTPX

Install the required packages using the project's dependency files, if provided.

It is recommended to run the project inside a Python virtual environment.

## 4. Running the Project

Open three separate PowerShell terminals from the `lab5-assignment` directory.

### Terminal 1 — Room Booking Service

```powershell
cd .\room-booking
$env:PYTHONPATH=".."
$env:FAILURE_RATE="0"
python -m uvicorn main:app --host 127.0.0.1 --port 8000
```

The Room Booking Service runs at:

`http://127.0.0.1:8000`

### Terminal 2 — Exam Scheduler Service

Open another terminal from the project root:

```powershell
cd .\exam-scheduler
$env:PYTHONPATH=".."
$env:DROP_FIRST_REPLY="1"
python -m uvicorn main:app --host 127.0.0.1 --port 8001
```

The Exam Scheduler Service runs at:

`http://127.0.0.1:8001`

### Terminal 3 — CLI Client

Open a third terminal from the project root:

```powershell
python exams.py --help
```

This displays the available commands and their arguments.

The client supports four main operations:

| Command | Description |
|---|---|
| `rooms` | Lists available rooms. |
| `schedule` | Schedules a single exam. |
| `show` | Displays an exam booking. |
| `schedule-batch` | Schedules exams from a CSV file. |

To see the arguments for each operation:

```powershell
python exams.py rooms --help
python exams.py schedule --help
python exams.py show --help
python exams.py schedule-batch --help
```

### Example CLI Usage

```powershell
python exams.py rooms

python exams.py schedule --exam-id E101 --course CS101 --day 2026-12-14 --start-hour 8 --end-hour 10 --students 25

python exams.py show E101

python exams.py --timeout 1.5 schedule-batch exams.csv
```

## 5. CSV File

The batch client reads exam information from `exams.csv`.

The CSV file uses the following columns:

```csv
id,course_code,day,start_hour,end_hour,students_count
E101,CS101,2026-12-14,8,10,25
E102,CS102,2026-12-14,10,12,40
E103,CS103,2026-12-14,12,14,60
```

The assignment test file contains at least 30 exam records, from `E101` to `E130`.

Each exam receives a deterministic idempotency key derived from its exam ID. This allows the client to safely resume a batch using the same keys without creating duplicate bookings.

## 6. Idempotency and Retry Handling

The Exam Scheduler supports the `Idempotency-Key` header for `POST /exams`.

The system handles idempotency keys as follows:

- A new key with a valid request creates a booking and stores the response.
- Reusing the same key with the same request body returns the previously saved response.
- Reusing the same key with a different request body returns HTTP `422`.
- The client reuses the same key when retrying a request.
- POST requests are retried only when an idempotency key is available.

This mechanism is important when a booking succeeds but the response is lost. Instead of creating another booking, the client can retry the request using the same key and receive the saved response.

For batch processing, the key is derived from the exam ID. Therefore, running the same CSV file again uses the same keys and allows previously processed requests to be replayed safely.

## 7. Batch Testing Results

The batch tests cover interruption, resuming, replaying requests, and handling lost replies.

### Test 1 — Stop and Resume

The batch was interrupted during processing and then executed again using the same exam IDs and deterministic idempotency keys.

**Results:**

| Result | Count |
|---|---:|
| New exams | 11 |
| Replayed exams | 19 |
| Rejected exams | 0 |
| Unknown outcomes | 0 |
| **Total** | **30** |

The replayed requests returned their previously saved results instead of creating new bookings.

This test shows that the client can continue processing after an interruption without creating new bookings for exams that were already processed.

### Test 2 — Replay-Heavy Run with Lost Replies

The batch was executed again with the Exam Scheduler configured to lose its first replies using:

```powershell
$env:DROP_FIRST_REPLY="1"
```

The client used a timeout of 1.5 seconds:

```powershell
--timeout 1.5
```

**Results:**

| Result | Count |
|---|---:|
| New exams | 0 |
| Replayed exams | 30 |
| Rejected exams | 0 |
| Unknown outcomes | 0 |
| **Total** | **30** |

This test demonstrates that the client can retry requests safely and receive previously saved results without creating another booking.

### Additional Client Log Summary

The recorded client log contains events from multiple runs.

The aggregated batch outcomes were:

| Outcome | Count |
|---|---:|
| New | 25 |
| Replayed | 110 |
| Rejected | 53 |
| Unknown | 7 |
| **Total** | **195** |

These counts are aggregated log results and are separate from the two individual 30-exam test summaries above.

Rejected exams were reported when the server could not find a suitable room. Unknown outcomes were reported when the client could not determine the final result after its retry attempts.

### Duplicate Booking Verification

Idempotency keys are used to prevent the same exam from creating another booking during retries or batch resuming.

After running the tests, the stored booking records were checked across the scheduled rooms and exam dates using the Room Booking Service endpoint:

```http
GET /bookings?room_id=...&date=...
```

**Verification Results:**

| Verification Item | Result |
|---|---:|
| Booking records checked | 30 |
| Duplicate booking keys | 0 |

No duplicate booking keys were found in the checked records.

This confirms that retrying requests and resuming batch runs reused existing bookings and saved responses instead of creating duplicate exam bookings.

## 8. Performance Measurements

The following measurements were extracted from the recorded JSON logs:

| Component | Measured Events | p50 | p95 |
|---|---:|---:|---:|
| CLI Client — recorded log events | 457 | 1533.58 ms | 3676.12 ms |
| Exam Scheduler — completed requests | 314 | 415.29 ms | 3699.09 ms |
| Room Booking Service — completed requests | 103 | 4.01 ms | 9.13 ms |

**Note:** These measurements were calculated from logs containing multiple runs. Therefore, they represent aggregated behavior rather than one isolated batch execution. The number of measured events refers to the events used for each component's duration calculations.

### Explanation of the Differences

- **CLI Client:** Measures the time experienced by the user, including network communication, waiting for responses, timeouts, and retries.
- **Exam Scheduler:** Measures the processing time inside the scheduler, including communication with the Room Booking Service and its retry behavior.
- **Room Booking Service:** Measures the time spent processing individual requests inside the booking service.

The client usually records a longer duration because it includes the complete request-response process. The Exam Scheduler may also take longer when it needs to retry requests. The Room Booking Service generally has shorter processing times because it handles individual booking operations.

These measurements show why the same operation can have different recorded durations depending on where the duration is measured.

## 9. Lost Reply Trace — Exam E104

The logs show an example where the first reply was lost after the booking had already succeeded.

**Exam ID:** `E104`

**Idempotency Key:**

```text
idem-E104-7d39eb4500a390eb0d451b4e
```

### What Happened?

1. The client sent a POST request to `/exams` using the idempotency key.
2. The Exam Scheduler communicated with the Room Booking Service.
3. The room booking succeeded.
4. The scheduler logged that the first reply was dropped after the booking succeeded.
5. The client experienced a read timeout.
6. The client retried the same POST request using the same idempotency key.
7. The scheduler returned the saved response with HTTP `201` and indicated that the response was replayed.

### Evidence from the Logs

The Exam Scheduler recorded:

```text
Dropping first reply after booking succeeded
exam_id: E104
booking_id: exam-E104
```

The client recorded:

```text
Request failed due to network/timeout error
attempt: 1
reason: ReadTimeout: timed out
```

Then the client retried:

```text
Sending HTTP request
attempt: 2
```

The scheduler returned:

```text
status_code: 201
replayed: true
```

This confirms that the retry received the previously saved response using the same idempotency key. The booking was not created again during this retry.

## 10. Logging and Observability

The client and both services write structured JSON logs.

The logs include information such as:

- Timestamp
- Log level
- Service name
- Request ID
- HTTP method and path
- Status code
- Request duration
- Idempotency key
- Retry attempt information
- Batch outcome

Request IDs make it possible to follow an operation across the client and both services.

The log files are used for debugging, tracing requests, and calculating performance measurements. They are not included in the submission repository.

## 11. Conclusion

This project demonstrates how to build a safe command-line client for a distributed exam scheduling system.

The implementation handles network failures, retries, duplicate requests, interrupted batch operations, and unknown outcomes.

Using deterministic idempotency keys makes it possible to retry requests and resume batch processing without creating duplicate bookings. The tests also demonstrate how the system handles a lost response after a booking has already succeeded.

Structured JSON logging makes it easier to trace requests, investigate failures, and understand the behavior of the system under unreliable network conditions.
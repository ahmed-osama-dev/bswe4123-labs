# Lab Assignment 4: Making the Exam Scheduler Observable

## How to Run Everything

### 1. Start the `room-booking` Service (Port 8001)

Open the first terminal:

```powershell
cd C:\Users\hp\Desktop\bswe4123-labs\lab4-assignment

$env:FAILURE_RATE="0.3"

python -m uvicorn main:app --app-dir room-booking --reload --port 8001
```

### 2. Start the `exam-scheduler` Service (Port 8002)

Open a second terminal:

```powershell
cd C:\Users\hp\Desktop\bswe4123-labs\lab4-assignment

python -m uvicorn main:app --app-dir exam-scheduler --reload --port 8002
```

### 3. Run the 50-Request Benchmark

Open a third terminal:

```powershell
cd C:\Users\hp\Desktop\bswe4123-labs\lab4-assignment

python benchmark.py
```

---

## Tested Status Codes and Exams Office Actions

| Status Code | Situation Tested | What the Exams Office Should Do Next |
|---|---|---|
| 201 | Exam scheduled and room booked successfully. | Nothing needed; the exam is scheduled. |
| 409 | No free room available or schedule/capacity conflict. | Pick another time or date, adjust the student count, or add a suitable room. |
| 422 | Invalid input, such as a past date, invalid hours, invalid ID/course code, or student count outside 1–500. | Fix the invalid fields and submit the request again. |
| 502 | The room-booking service returned an error and all retry attempts were exhausted. | Retry shortly and check whether the booking was created. |
| 503 | The room-booking service is temporarily unavailable. | Wait a bit and send the request again. |
| 504 | The room-booking service took too long and timed out. | Retry after a short wait and verify the booking status to avoid duplicates. |

---

## Benchmark Results and Cross-Service Retry Trail

**Configuration:** `FAILURE_RATE = 0.3`

| Metric | Result |
|---|---:|
| Total requests | 50 |
| Successful requests (201) | 47 |
| Failed requests | 3 |
| Succeeded only after retry | 35 |
| p50 latency | 1580.18 ms |
| p95 latency | 4727.75 ms |

The benchmark results show that 47 requests were completed successfully, while 3 requests failed. Also, 35 requests succeeded only after a retry.

---

## Full Trail Across Both Services

**Request ID:** `00234191-9682-4746-97fd-3ec7a87284f9`

**Exam ID:** `E1032`

**Course Code:** `CS132`

**Room ID:** `R101`

**Booking ID:** `exam-E1032`

This request encountered simulated 503 failures in the room-booking service during `GET /rooms` and `PUT /bookings/exam-E1032`. The exam-scheduler service retried these operations using backoff delays and the request eventually completed successfully with status code 201.

### 1. Room-Booking Logs

The first `GET /rooms` request failed with a simulated 503 error:

```json
{
  "message": "Injected simulated failure in room-booking service",
  "request_id": "00234191-9682-4746-97fd-3ec7a87284f9",
  "service": "room-booking",
  "operation": "get_rooms",
  "failure_rate": 0.3,
  "status_code": 503,
  "reason": "simulated_failure_rate"
}
```

The service logged the failed request:

```json
{
  "message": "Request completed",
  "request_id": "00234191-9682-4746-97fd-3ec7a87284f9",
  "service": "room-booking",
  "method": "GET",
  "path": "/rooms",
  "status_code": 503
}
```

After retrying, the request succeeded with status code 200:

```json
{
  "message": "Request completed",
  "request_id": "00234191-9682-4746-97fd-3ec7a87284f9",
  "service": "room-booking",
  "method": "GET",
  "path": "/rooms",
  "status_code": 200
}
```

The `GET /bookings` request also completed successfully with status code 200.

Later, the booking operation encountered another simulated 503 error:

```json
{
  "message": "Injected simulated failure in room-booking service",
  "request_id": "00234191-9682-4746-97fd-3ec7a87284f9",
  "service": "room-booking",
  "operation": "book_room",
  "failure_rate": 0.3,
  "status_code": 503,
  "reason": "simulated_failure_rate"
}
```

After another retry, the booking succeeded with status code 201:

```json
{
  "message": "Request completed",
  "request_id": "00234191-9682-4746-97fd-3ec7a87284f9",
  "service": "room-booking",
  "method": "PUT",
  "path": "/bookings/exam-E1032",
  "status_code": 201
}
```

### 2. Exam-Scheduler Logs

The exam-scheduler service started by sending a request to get the available rooms:

```json
{
  "message": "Sending request to room-booking",
  "request_id": "00234191-9682-4746-97fd-3ec7a87284f9",
  "service": "exam-scheduler",
  "method": "GET",
  "url": "http://127.0.0.1:8001/rooms",
  "attempt": 1,
  "max_attempts": 4
}
```

After receiving the 503 response, it logged the retry:

```json
{
  "message": "Retrying after 5xx response",
  "request_id": "00234191-9682-4746-97fd-3ec7a87284f9",
  "service": "exam-scheduler",
  "method": "GET",
  "url": "http://127.0.0.1:8001/rooms",
  "attempt": 1,
  "next_attempt": 2,
  "max_attempts": 4,
  "status_code": 503,
  "backoff": 0.5,
  "reason": "HTTP_503"
}
```

The second attempt succeeded, and the scheduler continued checking existing bookings.

When the booking request failed with 503, the scheduler logged another retry:

```json
{
  "message": "Retrying after 5xx response",
  "request_id": "00234191-9682-4746-97fd-3ec7a87284f9",
  "service": "exam-scheduler",
  "method": "PUT",
  "url": "http://127.0.0.1:8001/bookings/exam-E1032",
  "attempt": 1,
  "next_attempt": 2,
  "max_attempts": 4,
  "status_code": 503,
  "backoff": 0.5,
  "reason": "HTTP_503"
}
```

The second booking attempt succeeded, and the exam-scheduler service confirmed that the exam was scheduled:

```json
{
  "message": "Exam scheduled successfully",
  "request_id": "00234191-9682-4746-97fd-3ec7a87284f9",
  "service": "exam-scheduler",
  "exam_id": "E1032",
  "course_code": "CS132",
  "room_id": "R101",
  "booking_id": "exam-E1032"
}
```

Finally, the main request completed successfully:

```json
{
  "message": "Request completed",
  "request_id": "00234191-9682-4746-97fd-3ec7a87284f9",
  "service": "exam-scheduler",
  "method": "POST",
  "path": "/exams",
  "status_code": 201
}
```

---

## How request_id Helped

Using the same `request_id` across both services and all retry attempts made debugging much easier.

When the room-booking service injected a 503 error, I could use the request ID to find the related logs in both services.

I could see the failed request, the retry attempt, the backoff delay, and the final successful response.

This helped me understand what happened to the request without guessing which log messages belonged together.
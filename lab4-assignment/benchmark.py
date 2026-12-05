import asyncio
import time
import uuid
from datetime import date, timedelta

import httpx


ROOM_BOOKING_URL = "http://127.0.0.1:8001"
EXAM_SCHEDULER_URL = "http://127.0.0.1:8002/exams"
TOTAL_REQUESTS = 50
CONCURRENCY = 10


async def seed_rooms(client: httpx.AsyncClient) -> None:
    rooms = [
        {"id": f"R{100 + i}", "building": "Engineering", "capacity": 100}
        for i in range(1, 6)
    ]
    for room in rooms:
        for _ in range(10):
            resp = await client.post(f"{ROOM_BOOKING_URL}/rooms", json=room)
            if resp.status_code in (201, 409):
                break


async def send_exam(
    client: httpx.AsyncClient,
    semaphore: asyncio.Semaphore,
    index: int,
) -> dict:
    exam_date = date.today() + timedelta(days=1 + (index // 6))
    start_hour = 8 + (index % 6) * 2

    payload = {
        "id": f"E{1000 + index}",
        "course_code": f"CS{100 + index}",
        "day": exam_date.isoformat(),
        "start_hour": start_hour,
        "end_hour": start_hour + 1,
        "students_count": 40,
    }

    request_id = str(uuid.uuid4())

    async with semaphore:
        start_time = time.perf_counter()
        try:
            response = await client.post(
                EXAM_SCHEDULER_URL,
                json=payload,
                headers={"X-Request-ID": request_id},
            )
            elapsed_ms = (time.perf_counter() - start_time) * 1000
            return {
                "request_id": request_id,
                "status": response.status_code,
                "elapsed_ms": elapsed_ms,
            }
        except httpx.RequestError as error:
            elapsed_ms = (time.perf_counter() - start_time) * 1000
            return {
                "request_id": request_id,
                "status": "ERROR",
                "elapsed_ms": elapsed_ms,
                "error": str(error),
            }


def percentile(values, percentage):
    sorted_values = sorted(values)
    position = (len(sorted_values) - 1) * percentage
    lower = int(position)
    upper = min(lower + 1, len(sorted_values) - 1)
    if lower == upper:
        return sorted_values[lower]
    fraction = position - lower
    return sorted_values[lower] * (1 - fraction) + sorted_values[upper] * fraction


async def main():
    semaphore = asyncio.Semaphore(CONCURRENCY)
    async with httpx.AsyncClient(timeout=30) as client:
        await seed_rooms(client)
        tasks = [
            send_exam(client, semaphore, index)
            for index in range(TOTAL_REQUESTS)
        ]
        results = await asyncio.gather(*tasks)

    successful = [r for r in results if r["status"] == 201]
    latencies = [r["elapsed_ms"] for r in results]

    print("\n========== BENCHMARK RESULTS ==========")
    print(f"Total requests: {TOTAL_REQUESTS}")
    print(f"Successful requests (201): {len(successful)}")
    print(f"Failed requests: {TOTAL_REQUESTS - len(successful)}")
    print(f"p50: {percentile(latencies, 0.50):.2f} ms")
    print(f"p95: {percentile(latencies, 0.95):.2f} ms")

    print("\nRequest IDs:")
    for r in results:
        print(r["request_id"], r["status"], f'{r["elapsed_ms"]:.2f} ms')


if __name__ == "__main__":
    asyncio.run(main())
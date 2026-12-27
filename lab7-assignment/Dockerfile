FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && groupadd --gid 10001 lab \
    && useradd --uid 10001 --gid lab --no-create-home lab \
    && mkdir -p /app/data /app/service \
    && touch /app/data/.keep \
    && chown -R lab:lab /app

FROM base AS room
COPY --chown=lab:lab observability.py /app/
COPY --chown=lab:lab room-booking/main.py /app/service/
WORKDIR /app/service
USER lab
EXPOSE 8000
CMD ["uvicorn","main:app","--host","0.0.0.0","--port","8000"]

FROM base AS scheduler
COPY --chown=lab:lab observability.py messaging.py exams.py generate_exam_batch.py /app/
COPY --chown=lab:lab exam-scheduler/main.py exam-scheduler/config.py /app/service/
WORKDIR /app/service
USER lab
EXPOSE 8001
CMD ["uvicorn","main:app","--host","0.0.0.0","--port","8001"]

FROM base AS consumer
COPY --chown=lab:lab messaging.py worker.py storage.py notifier.py timetable.py worker_health.py check_outputs.py /app/
USER lab
CMD ["python","notifier.py"]

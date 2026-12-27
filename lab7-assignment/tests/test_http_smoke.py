"""Local subprocess HTTP smoke: no Docker or RabbitMQ assumed.
Uses real uvicorn listeners on localhost, deliberately unavailable broker.
Never reports this as a RabbitMQ integration or Compose test.
"""
import json, os, subprocess, sys, tempfile, time
from datetime import date,timedelta
from pathlib import Path
import httpx
ROOT=Path(__file__).resolve().parents[1]
ROOM_PORT=48200
SCHED_PORT=48201
ROOM=f"http://127.0.0.1:{ROOM_PORT}"
SCHED=f"http://127.0.0.1:{SCHED_PORT}"
def wait(url):
    for _ in range(80):
        try:
            if httpx.get(url,timeout=1,trust_env=False).status_code==200:return
        except httpx.HTTPError:pass
        time.sleep(.15)
    raise RuntimeError("HTTP service did not start: "+url)
def stop(p):
    if p.poll() is None:
        p.terminate()
        try:p.wait(timeout=12)
        except subprocess.TimeoutExpired:p.kill();p.wait()
def run(service,port,log,env):
    return subprocess.Popen([sys.executable,"-m","uvicorn","main:app","--host","127.0.0.1","--port",str(port)],
            cwd=ROOT/service,env=env,stdout=log,stderr=log)
def exam(n):
    return {"id":f"E{n}","course_code":"CS101","day":(date.today()+timedelta(days=n-900+1)).isoformat(),
            "start_hour":8,"end_hour":10,"students_count":25}
def post(n):
    return httpx.post(SCHED+"/exams",json=exam(n),headers={"Idempotency-Key":f"test-{n}"},timeout=12,trust_env=False)
def main():
    env={**os.environ,"PYTHONPATH":str(ROOT)+os.pathsep+os.environ.get("PYTHONPATH",""),
         "DEMO_SEED_ROOMS":"1","FAILURE_RATE":"0","BOOKING_DELAY":"0",
         "ROOM_BOOKING_URL":ROOM,"REQUEST_TIMEOUT":"0.5","MAX_RETRIES":"1",
         "DROP_FIRST_REPLY":"0","RABBITMQ_URL":"amqp://guest:guest@127.0.0.1:48202/%2F"}
    env={k:v for k,v in env.items() if k.lower() not in {"http_proxy","https_proxy","all_proxy"}}
    env["NO_PROXY"]="127.0.0.1,localhost"
    with tempfile.TemporaryDirectory() as temp:
        with open(Path(temp)/"room.log","w+") as rl, open(Path(temp)/"scheduler.log","w+") as sl:
            room=run("room-booking",ROOM_PORT,rl,env);sched=None
            try:
                wait(ROOM+"/health/ready");sched=run("exam-scheduler",SCHED_PORT,sl,env);wait(SCHED+"/health/ready")
                first=post(900);duplicate=post(900);assert first.status_code==201 and duplicate.status_code==201
                assert first.json()==duplicate.json()
                time.sleep(1.0)
                sl.flush();sl.seek(0);lines=[line for line in sl if "event_publish_failed" in line]
                assert len(lines)==1,lines
                print("Real HTTP broker-down: first 201, same idempotency key 201 and same payload; one publish-failure log.")
                stop(room)
                live=httpx.get(SCHED+"/health/live",timeout=3,trust_env=False);ready=httpx.get(SCHED+"/health/ready",timeout=3,trust_env=False)
                rejected=post(901)
                assert (live.status_code,ready.status_code,rejected.status_code)==(200,503,503),(live.status_code,ready.status_code,rejected.status_code)
                print("Actual stopped booking process: live=200 ready=503 new schedule=503.")
                room=run("room-booking",ROOM_PORT,rl,env);wait(ROOM+"/health/ready");wait(SCHED+"/health/ready")
                recovered=post(902);assert recovered.status_code==201
                print("Actual restarted booking: readiness=200 new schedule=201 with fresh seeded room state.")
                # The assignment uses actual broker/workers for 30-exam test; this
                # intentionally does not pretend to exercise them on a missing broker.
            finally:
                if sched:stop(sched)
                stop(room)
if __name__=="__main__": main()

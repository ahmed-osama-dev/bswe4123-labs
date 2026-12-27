"""Demonstrate local independent in-memory state, not Docker scaling."""
import os,sys,tempfile,subprocess,time
from pathlib import Path
from datetime import date,timedelta
import httpx
ROOT=Path(__file__).resolve().parents[1]
PORTS=(48210,48211,48212)
def main():
    env={k:v for k,v in os.environ.items() if k.lower() not in {"http_proxy","https_proxy","all_proxy"}}
    env.update(PYTHONPATH=str(ROOT)+os.pathsep+env.get("PYTHONPATH",""),NO_PROXY="127.0.0.1,localhost",
               DEMO_SEED_ROOMS="1",FAILURE_RATE="0",BOOKING_DELAY="0")
    procs=[]
    with tempfile.TemporaryDirectory() as d:
        try:
            with open(Path(d)/"replicas.log","w") as log:
                for port in PORTS:
                    procs.append(subprocess.Popen([sys.executable,"-m","uvicorn","main:app","--host","127.0.0.1","--port",str(port)],cwd=ROOT/"room-booking",env=env,stdout=log,stderr=log))
                for port in PORTS:
                    for _ in range(80):
                        try:
                            if httpx.get(f"http://127.0.0.1:{port}/health/ready",timeout=.5,trust_env=False).status_code==200:break
                        except httpx.HTTPError:pass
                        time.sleep(.1)
                    else:raise RuntimeError("Room process unavailable")
                payload={"room_id":"LAB-A","date":(date.today()+timedelta(days=1)).isoformat(),"start_hour":8,"end_hour":10,"purpose":"synthetic test"}
                codes=[]
                for i,port in enumerate(PORTS):
                    response=httpx.put(f"http://127.0.0.1:{port}/bookings/test-replica-{i+1}",json=payload,timeout=2,trust_env=False)
                    codes.append(response.status_code)
                assert codes==[201,201,201],codes
                again=httpx.put(f"http://127.0.0.1:{PORTS[0]}/bookings/conflicting-second",json=payload,timeout=2,trust_env=False)
                assert again.status_code==409,again.status_code
                print("Three independent local room processes: same room/date/time with different booking IDs returned",codes,"; another overlapping booking on process 1 returned",again.status_code)
                print("Demonstrates in-memory isolation; not a Docker-replica or Compose DNS test.")
        finally:
            for q in procs:
                if q.poll() is None:q.terminate()
            for q in procs:
                try:q.wait(timeout=8)
                except subprocess.TimeoutExpired:q.kill();q.wait()
if __name__=="__main__":main()

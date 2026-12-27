"""Used by Docker health check; no network or privileged operation."""
import os, sys, time
from pathlib import Path
path = Path(os.getenv("WORKER_HEARTBEAT", "/tmp/worker-health"))
try:
    healthy = time.time() - path.stat().st_mtime < 30
except OSError:
    healthy = False
sys.exit(0 if healthy else 1)

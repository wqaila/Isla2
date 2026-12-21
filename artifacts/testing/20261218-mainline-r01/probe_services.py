import json
import urllib.request
import urllib.error

urls = [
    "http://127.0.0.1:8765/api/devices",
    "http://127.0.0.1:8765/api/stats",
    "http://127.0.0.1:50000/health",
    "http://127.0.0.1:50001/health",
    "http://127.0.0.1:50001/api/v1/system/status",
    "http://127.0.0.1:8766/health",
    "http://127.0.0.1:5173/",
]
for url in urls:
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            body = r.read(800).decode("utf-8", "replace")
            print(f"OK {r.status} {url} -> {body[:500]}")
    except Exception as exc:
        print(f"ERR {url} -> {exc!r}")

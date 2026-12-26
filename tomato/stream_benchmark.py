"""Measure local SSE fan-out to concurrent HTTP clients."""
import argparse
import concurrent.futures
import json
import tempfile
import threading
import time
from pathlib import Path
from urllib.request import urlopen

from .benchmark import percentile
from .orders import create_order, transition
from .server import Handler, TomatoHTTPServer
from .store import Store


class QuietHandler(Handler):
    def log_message(self, format, *args):
        pass


def run(clients):
    if not 1 <= clients <= 64:
        raise ValueError("clients must be between 1 and 64")
    with tempfile.TemporaryDirectory() as directory:
        store = Store(str(Path(directory) / "streams.sqlite3"))
        oid, _ = create_order(store, "stream-benchmark", {
            "customer_id": "c", "restaurant_id": "r", "total": 10,
            "pickup": {"lat": 1, "lng": 1}, "dropoff": {"lat": 1.01, "lng": 1.01}})
        server = TomatoHTTPServer(("127.0.0.1", 0), QuietHandler)
        server.store = store
        server_thread = threading.Thread(target=server.serve_forever)
        server_thread.start()
        ready = threading.Barrier(clients + 1, timeout=30)
        sent = [0.0]
        url = f"http://127.0.0.1:{server.server_port}/api/orders/{oid}/track"

        def watch():
            with urlopen(url, timeout=30) as response:
                lines = [response.readline() for _ in range(4)]
                if b"event: snapshot\n" not in lines:
                    raise RuntimeError("Missing initial snapshot")
                ready.wait()
                for line in response:
                    if b'"CANCELLED"' in line:
                        return time.monotonic() - sent[0]
                raise RuntimeError("Stream ended before cancellation")

        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=clients) as pool:
                futures = [pool.submit(watch) for _ in range(clients)]
                ready.wait()
                sent[0] = time.monotonic()
                transition(store, oid, "CANCELLED")
                latencies = [future.result(timeout=30) for future in futures]
            return {"clients": clients, "received": len(latencies),
                    "event_latency_seconds_p50": round(percentile(latencies, 0.5), 3),
                    "event_latency_seconds_p95": round(percentile(latencies, 0.95), 3),
                    "event_latency_seconds_max": round(max(latencies), 3)}
        finally:
            server.shutdown()
            server.server_close()
            server_thread.join()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--clients", type=int, default=24)
    args = parser.parse_args()
    if not 1 <= args.clients <= 64:
        parser.error("--clients must be between 1 and 64")
    print(json.dumps(run(args.clients), indent=2))


if __name__ == "__main__":
    main()

import argparse
import asyncio
import json
import math
import os
import random
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import ExitStack, closing
from datetime import datetime, timezone
from pathlib import Path

import httpx
from proxy import HOST, Proxy

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "datasets/generated"
USER, ORDER, PAYMENT = SERVICES = ("user-service", "order-service", "payment-service")
SCENARIOS = {
    "baseline": ("none", None, None),
    "db_down": ("database", PAYMENT, "record-store"),
    "slow_dependency": ("dependency", USER, "lookup-link"),
    "network_partition": ("network", USER, "lookup-link"),
    "bad_config_deploy": ("config", PAYMENT, "fee-config"),
    "memory_leak": ("code", USER, "record-cache"),
    "dependency_5xx": ("dependency", USER, "identity-provider"),
    "cpu_saturation": ("capacity", USER, "request-worker"),
    "expired_credentials": ("config", PAYMENT, "provider-auth"),
    "clock_skew": ("time", PAYMENT, "signature-clock"),
}


def url(port):
    return f"http://{HOST}:{port}"


def stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(12)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
            raise


async def ready(client, endpoint, process):
    for _ in range(300):
        if process.poll() is not None:
            raise RuntimeError(f"Process exited during startup: {endpoint}")
        try:
            if (await client.get(endpoint)).is_success:
                return
        except httpx.TransportError:
            pass
        await asyncio.sleep(0.1)
    raise TimeoutError(endpoint)


async def workload(client, urls, users, duration, rng):
    loop = asyncio.get_running_loop()
    start = loop.time()

    async def visit():
        user = rng.choice(users)
        if rng.random() < 0.3:
            await client.get(urls[USER] + "/users/" + user)
            return
        amount = rng.choice([499, 1299, 2499, 9999])
        order = await client.post(
            urls[ORDER] + "/orders", json=dict(user_id=user, amount_cents=amount)
        )
        if order.is_success and rng.random() < 0.8:
            await client.post(
                urls[PAYMENT] + "/payments",
                json=dict(order_id=order.json()["data"]["id"], amount_cents=amount),
            )

    async with asyncio.TaskGroup() as group:
        while (elapsed := loop.time() - start) < duration:
            group.create_task(visit())
            rate = 6 + 3 * math.sin(elapsed / 5)
            await asyncio.sleep(min(duration - elapsed, rng.uniform(0.4, 1.6) / rate))


async def inject(client, urls, proxy, token, scenario, duration, seed):
    if scenario == "baseline":
        return None, None
    rng = random.Random(seed)
    target = urls[SCENARIOS[scenario][1]]

    async def switch(name):
        if scenario == "network_partition":
            return proxy.set_fault(partition=name != "off")
        if scenario == "slow_dependency":
            return proxy.set_fault(latency=1.2 if name != "off" else 0)
        response = await client.post(
            target + "/simulate/window/" + name,
            headers={"Authorization": "Bearer " + token},
        )
        return response.raise_for_status().json()["timestamp"]

    await asyncio.sleep(duration * rng.uniform(0.18, 0.32))
    start = await switch(scenario)
    try:
        await asyncio.sleep(duration * rng.uniform(0.35, 0.48))
    finally:
        end = await switch("off")
    return start, end


def rows(path):
    with path.open() as stream:
        for line in stream:
            yield json.loads(line)


def metrics(tmp, start, duration):
    for service in SERVICES:
        buckets = [[] for _ in range(math.ceil(duration / 10))]
        for row in rows(tmp / service):
            if row.get("method") is None or row["path"].startswith(
                ("/health", "/simulate")
            ):
                continue
            elapsed = datetime.fromisoformat(row["timestamp"]).timestamp() - start
            if 0 <= elapsed < duration:
                buckets[int(elapsed // 10)].append(row)
        for i, bucket in enumerate(buckets):
            seconds = min(10, duration - i * 10)
            latencies = sorted(r["duration_ms"] for r in bucket)
            n = len(bucket)
            errors = sum(r["status_code"] >= 400 for r in bucket)
            yield dict(
                service_name=service,
                timestamp=datetime.fromtimestamp(
                    start + 10 * i, timezone.utc
                ).isoformat(),
                seconds=seconds,
                requests=n,
                request_rate=n / seconds,
                error_rate=errors / n if n else 0,
                p50_ms=latencies[math.ceil(n * 0.5) - 1] if n else None,
                p95_ms=latencies[math.ceil(n * 0.95) - 1] if n else None,
            )


def export(tmp, directory, label, start, duration):
    encoded = json.dumps(label, indent=2) + "\n"
    subprocess.run(
        ["node", ROOT / "services/shared/labels.cjs"],
        input=encoded,
        text=True,
        check=True,
    )
    directory.mkdir(parents=True)

    def write(name, records):
        with (directory / (name + ".jsonl")).open("w") as stream:
            for record in records:
                line = json.dumps(record).replace(ROOT.as_uri(), "file:///opsguard")
                print(line.replace(str(ROOT), "/opsguard"), file=stream)

    with closing(sqlite3.connect(tmp / "run.db")) as db:
        db.row_factory = sqlite3.Row
        write("incidents", map(dict, db.execute("SELECT * FROM incidents")))
        events = db.execute(
            "SELECT e.*, i.service_name FROM incident_events e "
            "JOIN incidents i ON i.id=e.incident_id ORDER BY e.id"
        )
        write(
            "events",
            ({**event, "metadata": json.loads(event["metadata"])} for event in events),
        )
    write(
        "monitor_checks",
        (
            r
            for r in rows(tmp / "checks")
            if 0
            <= datetime.fromisoformat(r["last_attempt"]).timestamp() - start
            < duration
        ),
    )
    write("metrics", metrics(tmp, start, duration))
    has_events = (directory / "events.jsonl").stat().st_size > 0
    if has_events != (label["scenario"] != "baseline"):
        raise RuntimeError(
            f"Unexpected incident activity for {label['scenario']} in {directory}"
        )
    (directory / "labels.json").write_text(encoded)


async def run(scenario, duration, seed, output=OUTPUT):
    if not math.isfinite(duration) or duration < 3:
        raise ValueError("Duration must be at least three seconds")
    category, service, component = SCENARIOS[scenario]
    run_id = uuid.uuid4().hex
    token = uuid.uuid4().hex
    with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
        tmp = Path(folder)
        sockets = {}
        for key in (*SERVICES, "backend", "proxy"):
            sock = stack.enter_context(socket.socket())
            sock.bind((HOST, 0))
            sockets[key] = sock
        ports = {k: s.getsockname()[1] for k, s in sockets.items()}
        urls = {k: url(p) for k, p in ports.items()}
        proxy = Proxy(ports[USER], seed)
        server = await asyncio.start_server(proxy.connect, sock=sockets["proxy"])
        env = dict(
            PATH=os.environ["PATH"],
            INCIDENT_WEBHOOK_TOKEN=token,
            HOME=folder,
            PYTHONPATH=str(ROOT / "backend"),
        )

        def launch(key, command, **settings):
            sockets[key].close()
            process = subprocess.Popen(
                command,
                env={**env, **settings},
                cwd=tmp,
                stdout=stack.enter_context((tmp / key).open("w")),
            )
            stack.callback(stop, process)
            return process

        async with server, httpx.AsyncClient(trust_env=False) as client:
            backend = launch(
                "backend",
                [sys.executable, ROOT / "datagen/server.py", str(ports["backend"])],
                MONITOR_INTERVAL_SECONDS="1",
                REDACTION_SALT=uuid.uuid4().hex,
                DATABASE_URL="sqlite:///run.db",
                USER_SERVICE_URL=urls[USER],
                PAYMENT_SERVICE_URL=urls[PAYMENT],
                ORDER_SERVICE_URL=urls[ORDER],
            )
            processes = {}
            for key in SERVICES:
                processes[key] = launch(
                    key,
                    ["node", ROOT / "services" / key / "index.js"],
                    NODE_ENV="development",
                    ENABLE_FAULT_INJECTION="true",
                    HOST=HOST,
                    PORT=str(ports[key]),
                    FAULT_CONTROL_TOKEN=token,
                    INCIDENT_INGESTION_URL=urls["backend"] + "/api/incidents/events",
                    USER_SERVICE_URL=urls["proxy"],
                    ORDER_SERVICE_URL=urls[ORDER],
                    PAYMENT_QUOTE_URL=urls[PAYMENT] + "/quote",
                )
            await ready(client, urls["backend"] + "/api/health", backend)
            for key, process in processes.items():
                await ready(client, urls[key] + "/health", process)
            users = []
            for i in range(6):
                response = await client.post(
                    urls[USER] + "/users",
                    json=dict(name=f"Buyer {i}", email=f"buyer{i}@example.test"),
                )
                users.append(response.raise_for_status().json()["data"]["id"])
            start = time.time()
            async with asyncio.TaskGroup() as tasks:
                window = tasks.create_task(
                    inject(client, urls, proxy, token, scenario, duration, seed)
                )
                tasks.create_task(
                    workload(client, urls, users, duration, random.Random(seed))
                )
            begin, end = window.result()
            for process in [*processes.values(), backend]:
                await asyncio.to_thread(stop, process)
                if process.returncode not in (0, -15):
                    raise RuntimeError(f"Shutdown failed: {process.args}")
        label = dict(
            run_id=run_id,
            source="datagen",
            scenario=scenario,
            category=category,
            root_cause_service=service,
            root_cause_component=component,
            fault_start=begin,
            fault_end=end,
            seed=seed,
            notes="",
        )
        export(tmp, output / run_id, label, start, duration)
        return label


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--scenario", choices=SCENARIOS, required=True)
    parser.add_argument("--duration", type=float, required=True)
    parser.add_argument("--seed", type=int, required=True)
    print(asyncio.run(run(**vars(parser.parse_args()))))

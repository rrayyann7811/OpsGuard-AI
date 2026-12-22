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
from scenarios import USER, ORDER, PAYMENT, SERVICES, SCENARIOS, target_for
from leakage_check import check_directory, rows
from traffic import background, strength, visits
from proxy import HOST, Proxy, RecordStore, now

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "datasets/generated"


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
            response = await client.get(endpoint)
            # The full API challenges anonymous probes after ASGI startup.
            if response.is_success or (
                response.request.url.path == "/api/health" and response.status_code == 401
            ):
                return
        except httpx.TransportError:
            pass
        await asyncio.sleep(0.1)
    raise TimeoutError(endpoint)


async def workload(client, urls, users, token, duration, seed):
    loop = asyncio.get_running_loop()
    start = loop.time()

    async def checkout(buyer, amount, pay):
        user = users[buyer]
        if amount is None:
            await client.get(urls[USER] + "/users/" + user)
            return
        order = await client.post(
            urls[ORDER] + "/orders", json=dict(user_id=user, amount_cents=amount)
        )
        if order.is_success and pay:
            await client.post(
                urls[PAYMENT] + "/payments",
                json=dict(order_id=order.json()["data"]["id"], amount_cents=amount),
            )

    async def noise(service, timeout):
        routes = {USER: "/users", ORDER: "/orders", PAYMENT: "/payments"}
        headers = {"x-delay": token} if timeout else {}
        await client.post(urls[service] + routes[service], json={}, headers=headers)

    async def send(request, args):
        try:
            await request(*args)
        except httpx.TransportError:
            # During a restart, direct traffic can lose its connection.
            pass

    async def schedule(plan, request):
        async with asyncio.TaskGroup() as group:
            for offset, *args in plan:
                await asyncio.sleep(max(0, start + offset - loop.time()))
                group.create_task(send(request, args))

    async with asyncio.TaskGroup() as group:
        group.create_task(schedule(visits(seed, duration), checkout))
        group.create_task(schedule(background(seed, duration), noise))
        await asyncio.sleep(duration)


def harmless_deploy(seed, duration):
    rng = random.Random(f"deploy:{seed}")
    if rng.random() < 0.30:
        return rng.random() * duration, rng.choice(SERVICES)


async def deploy(client, backend, webhook, service, timestamp):
    delivery = uuid.uuid4().hex
    response = await client.post(
        backend + "/api/changes",
        headers={"Authorization": "Bearer " + webhook},
        json=dict(
            service=service,
            kind="deploy",
            version=delivery[:8],
            timestamp=timestamp,
            delivery_id=delivery,
            source="datagen",
        ),
    )
    response.raise_for_status()


async def background_deploy(client, backend, webhook, seed, duration):
    plan = harmless_deploy(seed, duration)
    if plan:
        offset, service = plan
        await asyncio.sleep(offset)
        await deploy(client, backend, webhook, service, now())


async def inject(
    client,
    urls,
    proxy,
    token,
    scenario,
    duration,
    seed,
    store,
    processes,
    launch_service,
    webhook,
):
    if scenario == "baseline":
        return None, None
    rng = random.Random(seed)
    service = target_for(scenario, seed)
    target = urls[service]
    await asyncio.sleep(duration * rng.uniform(0.18, 0.32))
    hold = duration * rng.uniform(0.35, 0.48)

    latency, drops, interval = strength(seed, hold)

    async def switch(name):
        if scenario == "network_partition":
            return proxy.set_fault(drops=drops if name != "off" else 0)
        if scenario == "db_down":
            return proxy.set_fault(partition=name != "off")
        if scenario == "slow_dependency":
            return proxy.set_fault(latency=latency if name != "off" else 0)
        if scenario == "dependency_5xx":
            store.unavailable = None if name == "off" else service
            return now()
        response = await client.post(
            target + "/simulate/window/" + name,
            json={"interval": interval},
            headers={"Authorization": "Bearer " + token},
        )
        return response.raise_for_status().json()["timestamp"]

    start = await switch(scenario)
    if scenario == "bad_config_deploy":
        await deploy(client, urls["backend"], webhook, service, start)
    await asyncio.sleep(hold)
    if scenario == "memory_leak":
        process = processes[service]
        if process.poll() != 75:
            raise RuntimeError("Leak watchdog did not trip")
        processes[service] = launch_service(service)
        await ready(client, target + "/health", processes[service])
        end = now()
    else:
        end = await switch("off")
    return start, end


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
                count_4xx=sum(400 <= r["status_code"] < 500 for r in bucket),
                count_5xx=sum(r["status_code"] >= 500 for r in bucket),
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
        correlations = json.loads((tmp / "correlations").read_text())
        write(
            "incidents",
            (
                dict(row, suspect_changes=correlations[row["id"]])
                for row in db.execute("SELECT * FROM incidents")
            ),
        )
        write(
            "changes", map(dict, db.execute("SELECT * FROM changes ORDER BY timestamp"))
        )
        write(
            "live_metrics",
            (
                dict(row)
                for row in db.execute(
                    "SELECT * FROM request_metrics ORDER BY timestamp, service_name"
                )
            ),
        )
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
    check_directory(directory)
    (directory / "labels.json").write_text(encoded)


def ranked_snapshot(tmp):
    """Use the frozen local model on the drained database, before cleanup."""
    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import Session
    from app.correlation import suspect_map
    from app.models import Incident
    from app.root_cause import incident_prediction

    engine = create_engine("sqlite:///" + str(tmp / "run.db"))
    try:
        with Session(engine) as db:
            incidents = db.scalars(select(Incident)).all()
            predictions = {
                i.id: incident_prediction(db, i, event_only=True) for i in incidents
            }
            result = suspect_map(db, incidents, 60, predictions=predictions)
            (tmp / "correlations").write_text(json.dumps(result))
    finally:
        engine.dispose()


async def run(scenario, duration, seed, output=OUTPUT, ranked=False):
    if not math.isfinite(duration) or duration < 3:
        raise ValueError("Duration must be at least three seconds")
    category, component = SCENARIOS[scenario]
    service = target_for(scenario, seed)
    run_id = uuid.uuid4().hex
    token = uuid.uuid4().hex
    with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
        tmp = Path(folder)
        sockets = {}
        for key in (*SERVICES, "backend", "proxy", "store"):
            sock = stack.enter_context(socket.socket())
            sock.bind((HOST, 0))
            sockets[key] = sock
        ports = {k: s.getsockname()[1] for k, s in sockets.items()}
        urls = {k: url(p) for k, p in ports.items()}
        store = RecordStore()
        storage = await asyncio.start_server(store.connect, sock=sockets["store"])
        upstream = "store" if scenario == "db_down" else service or USER
        proxy = Proxy(ports[upstream], seed)
        links = {k: urls["proxy"] if k == upstream else urls[k] for k in SERVICES}
        server = await asyncio.start_server(proxy.connect, sock=sockets["proxy"])
        env = dict(
            PATH=os.environ["PATH"],
            INCIDENT_WEBHOOK_TOKEN=uuid.uuid4().hex,
            PEER_SIGNING_KEY=uuid.uuid4().hex,
            HOME=folder,
            PYTHONPATH=str(ROOT / "backend"),
        )

        def launch(key, command, **settings):
            sockets[key].close()
            process = subprocess.Popen(
                command,
                env={**env, **settings},
                cwd=tmp,
                stdout=stack.enter_context((tmp / key).open("a")),
            )
            stack.callback(stop, process)
            return process

        async with storage, server, httpx.AsyncClient(trust_env=False) as client:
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

            def launch_service(key):
                peer = SERVICES[(SERVICES.index(key) + 1) % len(SERVICES)]
                via_proxy = scenario == "db_down" and key == service
                return launch(
                    key,
                    ["node", ROOT / "services" / key / "index.js"],
                    NODE_ENV="development",
                    ENABLE_FAULT_INJECTION="true",
                    HOST=HOST,
                    PORT=str(ports[key]),
                    FAULT_CONTROL_TOKEN=token,
                    INCIDENT_INGESTION_URL=urls["backend"] + "/api/incidents/events",
                    USER_SERVICE_URL=links[USER],
                    ORDER_SERVICE_URL=links[ORDER],
                    PAYMENT_QUOTE_URL=links[PAYMENT] + "/quote",
                    PEER_URL=links[peer],
                    STORE_PORT=str(ports["proxy" if via_proxy else "store"]),
                )

            processes = {key: launch_service(key) for key in SERVICES}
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
            start_ms = int(time.time() * 1000) + 300
            for key in SERVICES:
                response = await client.post(
                    urls[key] + "/simulate/window/metrics",
                    headers={"Authorization": "Bearer " + token},
                    json={"start": start_ms},
                )
                response.raise_for_status()
            start = start_ms / 1000
            await asyncio.sleep(max(0, start - time.time()))
            async with asyncio.TaskGroup() as tasks:
                window = tasks.create_task(
                    inject(
                        client,
                        urls,
                        proxy,
                        token,
                        scenario,
                        duration,
                        seed,
                        store,
                        processes,
                        launch_service,
                        env["INCIDENT_WEBHOOK_TOKEN"],
                    )
                )
                if scenario != "bad_config_deploy":
                    tasks.create_task(
                        background_deploy(
                            client,
                            urls["backend"],
                            env["INCIDENT_WEBHOOK_TOKEN"],
                            seed,
                            duration,
                        )
                    )
                tasks.create_task(workload(client, urls, users, token, duration, seed))
            begin, end = window.result()
            await asyncio.sleep(max(0, start + duration - time.time()))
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
        if ranked:
            await asyncio.to_thread(ranked_snapshot, tmp)
        export(tmp, output / run_id, label, start, duration)
        return label


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--scenario", choices=SCENARIOS, required=True)
    parser.add_argument("--duration", type=float, required=True)
    parser.add_argument("--seed", type=int, required=True)
    print(asyncio.run(run(**vars(parser.parse_args()))))

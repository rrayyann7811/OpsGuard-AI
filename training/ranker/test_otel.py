from scripts.evaluate_otel_demo import split, table, summary


def test_no_overlap_and_misses(capsys):
    runs = [
        dict(
            target="payment" if i % 5 else None,
            alerts=0,
            overlapping=[],
            event_delay=None,
            outages=0,
            delay=None,
            index=i,
            frozen=[],
            BARO=["payment"],
            history=["payment"],
        )
        for i in range(10)
    ]
    history, held = split(runs, 42)
    assert len(history) == len(held) == 5
    assert not any(r in history for r in held)
    assert (history, held) == split(runs, 42)
    summary(runs)
    table(held, ["BARO", "frozen", "history"])
    result = capsys.readouterr().out
    assert "Baselines 2 with new alerts 0/2" in result
    assert "frozen 0/4" in result and "history 4/4" in result
    assert "vs frozen wins 4 losses 0 p 0.125" in result


def test_sparse_baro_uses_available_service_windows(tmp_path):
    import json
    from datetime import datetime, timezone
    from scripts.evaluate_otel_demo import span_baro

    observations = [
        dict(
            service_name=name,
            seconds=10,
            requests=10,
            count_5xx=0,
            error_rate=0,
            timestamp=datetime.fromtimestamp(t, timezone.utc).isoformat(),
            p95_ms=latency,
        )
        for name, samples in [
            ("payment", [(0, 5), (10, 5), (20, 100)]),
            ("cart", [(0, 6), (20, 7)]),
            ("quiet", [(10, 1)]),
        ]
        for t, latency in samples
    ]
    (tmp_path / "events.jsonl").write_text("")
    (tmp_path / "metrics.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in observations)
    )
    assert span_baro(tmp_path) == ["payment", "cart"]


def test_extract_half_open_utc_and_preexisting_outage(tmp_path):
    from datetime import datetime, timedelta
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from app.models import Alert, Outage, RequestMetric, Base
    from scripts.evaluate_otel_demo import extract, RCA

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    t = datetime(2026, 1, 1)
    label = dict(
        quiet_start="2026-01-01T00:00:00Z",
        start="2026-01-01T00:00:10Z",
        end="2026-01-01T00:00:30Z",
        service="cart",
        index=0,
    )
    with Session(engine) as db:
        db.add(Outage(started=t, origin="cart", ranked=False, members=[]))
        for seconds in (0, 10, 20, 30):
            when = t + timedelta(seconds=seconds)
            db.add(
                RequestMetric(
                    service_name="cart",
                    timestamp=when,
                    seconds=10,
                    requests=1,
                    count_4xx=0,
                    count_5xx=0,
                    request_rate=0.1,
                    error_rate=0,
                    p50_ms=10,
                    p95_ms=15,
                )
            )
        for seconds in (12, 30):
            db.add(
                Alert(
                    started=t + timedelta(seconds=seconds),
                    service="cart",
                    objective="latency",
                    rates=[],
                    resolved=t + timedelta(seconds=seconds + 1),
                )
            )
        db.commit()
        run = extract(db, label, tmp_path / "case")
        assert run["alerts"] == 1 and run["delay"] == 2
        assert run["outages"] == 0 and len(run["overlapping"]) == 1
        assert len(RCA["load"](run["path"])[1]) == 3


def test_per_flag_denominators(capsys):
    from scripts.evaluate_otel_demo import per_flag

    fault = dict(
        flag="cartFailure", target="cart", delay=None, BARO=["cart"], frozen=[]
    )
    per_flag(
        [
            dict(flag=None, target=None),
            fault,
            dict(fault, delay=0, history=["cart"]),
            dict(fault, flag="other"),
        ]
    )
    output = capsys.readouterr().out
    assert "cartFailure | 1/2 | 0.00 | 2/2 | 0/2 | 1/1 | 0/1 | 1/1" in output
    assert "other | 0/1 | n/a | 1/1 | 0/1 | n/a | n/a | n/a" in output

"""Reproducible request schedules independent of service response order."""

from random import Random

from scenarios import SERVICES


def visits(seed, duration):
    """Yield arrival time, buyer index, optional order amount and payment intent."""
    rng = Random(f"traffic:{seed}")
    base = rng.uniform(3, 18)
    shape = rng.choice(("steady", "ramp", "burst"))
    peak = rng.uniform(0.15, 0.75)
    reads = rng.uniform(0.1, 0.65)
    payments = rng.uniform(0.35, 0.95)
    elapsed = 0
    while elapsed < duration:
        rate = base
        if shape == "ramp":
            rate *= 0.5 + elapsed / duration
        elif shape == "burst" and peak <= elapsed / duration < peak + 0.12:
            rate *= 2
        buyer = rng.randrange(6)
        amount = None if rng.random() < reads else rng.choice((499, 1299, 2499, 9999))
        yield elapsed, buyer, amount, rng.random() < payments
        elapsed += rng.uniform(0.4, 1.6) / rate


def background(seed, duration):
    """Schedule independent Poisson streams and occasional malformed client bursts."""
    requests = []
    for timeout, maximum in ((False, 0.25), (True, 0.12)):
        rng = Random(f"noise:{timeout}:{seed}")
        rate = maximum * rng.random() ** 2
        if rate:
            t = rng.expovariate(rate)
            while t < duration:
                requests.append((t, rng.choice(SERVICES), timeout))
                t += rng.expovariate(rate)
    rng = Random(f"burst:{seed}")
    if rng.random() < 0.2:
        span = min(5, duration)
        start = rng.uniform(0, duration - span)
        service = rng.choice(SERVICES)
        requests.extend((start + i * span / 20, service, False) for i in range(20))
    return sorted(requests)


def strength(seed, hold):
    """Latency seconds, connection drop probability and watchdog tick in ms."""
    rng = Random(f"strength:{seed}")
    latency = rng.uniform(0.3, 2)
    drops = rng.choice((1.0, rng.uniform(0.35, 0.85)))
    interval = max(20, int(hold * rng.uniform(0.35, 0.78) * 1000 / 32))
    return latency, drops, interval

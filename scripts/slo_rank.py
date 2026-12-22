"""Generate offline full-run predictions for the outage comparison."""

import json
from app.observations import load, detect, observations
from app.root_cause import neighbors, load_bundle, predict
from training.anomaly.data import cases

if __name__ == "__main__":
    bundle = load_bundle()
    for part in ("test", "test_b"):
        for path, label in cases(part):
            events, metrics = load(path)
            start = detect(events, metrics)
            if start is not None and events:
                rows = observations(
                    events,
                    metrics,
                    start,
                    neighbors(events, metrics),
                    bundle["kinds"],
                    path,
                )
                print(
                    json.dumps(
                        [
                            path.name,
                            predict(bundle, rows)["services"][0]["service_name"],
                        ]
                    ),
                    flush=True,
                )

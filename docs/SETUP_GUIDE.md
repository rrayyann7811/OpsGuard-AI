# Development and test setup

For a working UI with login use [Compose](DEPLOYMENT.md#first-start).
For frontend-only work use the [bundled demo](CLOUD_OPTION_A.md).
For the [test suites](../README.md#checks) use Node 22.18+ and Python
with wheels compatible with the backend lockfile. From the repository root run

```sh
python3 -m venv backend/.venv
backend/.venv/bin/python -m pip install -r backend/requirements.lock.txt
(cd frontend && npm ci)
(cd services && npm ci)
(cd agent && npm ci)
```

Additional evaluation suites use NumPy, scikit-learn and jsonschema.
See [RCA dependencies](../datasets/requirements-rca.txt) and
[optional embedding setup](RAG_PIPELINE.md). Datagen starts temporary
loopback servers. Its anonymous backend readiness probe accepts the
login challenge. The service probes still require successful responses.
See [simulation](INCIDENT_SIMULATION.md) for manual service tests.

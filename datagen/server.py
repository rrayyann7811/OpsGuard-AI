"""Run the normal ASGI app, capturing every completed monitor check."""

import json
import sys

import uvicorn
from app import main


class RecordingMonitor(main.ServiceMonitor):
    async def check(self, client, name, url):
        await super().check(client, name, url)
        with open("checks", "a") as stream:
            print(json.dumps(self.states[name]), file=stream)


main.ServiceMonitor = RecordingMonitor
uvicorn.run(
    main.app,
    host="127.0.0.1",
    port=int(sys.argv[1]),
    log_level="warning",
    access_log=False,
)

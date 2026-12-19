"""Service-local template state. Run a single writer per state directory."""
import hashlib
import ipaddress
import json
import re
import threading
from pathlib import Path

from drain3 import TemplateMiner
from drain3.file_persistence import FilePersistence
from drain3.template_miner_config import TemplateMinerConfig

UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
IPV6 = re.compile(r"\[[0-9a-f:.]+\](?::\d+)?|(?<![\w:])[0-9a-f:]*:[0-9a-f:]*:[0-9a-f:.]*", re.I)
MASKS = [
    (r"\b(?:\d{1,3}\.){3}\d{1,3}(?::\d+)?\b", "<ip>"),
    (UUID, "<uuid>"),
    (r"\bblk_-?\d+\b", "<blk>"),
    (r"\b0x[0-9a-f]+\b|\b[0-9a-f]{12,}\b", "<hex>"),
    (r"(?:[a-z]:)?(?:[/\\][\w.\-]+)+[/\\]?", "<path>"),
    (r"[-+]?\d+(?:\.\d+)?", "<num>"),
]


def ipv6(match):
    value = match.group()
    try:
        ipaddress.IPv6Address(value.split("]")[0].lstrip("["))
    except ValueError:
        return value
    return "<ip>"


def mask(message):
    message = IPV6.sub(ipv6, message.casefold())
    for pattern, token in MASKS:
        message = re.sub(pattern, token, message)
    return " ".join(message.split())


def top_frame(stack):
    frames = (stack or "").splitlines()
    lines = frames[1:] if len(frames) > 1 else frames
    frame = next((line.strip() for line in lines if "node:internal" not in line and "node_modules" not in line), "")
    frame = re.sub(r":\d+(?::\d+)?", "", frame)
    return re.sub(r"(?:file://)?/(?:[^/()\s]+/)+", "", frame)


class AtomicFile(FilePersistence):
    def save_state(self, state):
        tmp = Path(self.file_path).with_suffix(".tmp")
        FilePersistence(tmp).save_state(state)
        tmp.replace(self.file_path)


class Grouping:
    def __init__(self, directory=None):
        self.directory = Path(directory) if directory else None
        self.miners = {}
        self.lock = threading.Lock()

    def group(self, event):
        service = event["service_name"]
        message = mask(event["error_message"])
        with self.lock:
            if service not in self.miners:
                persistence = None
                if self.directory:
                    self.directory.mkdir(parents=True, exist_ok=True)
                    persistence = AtomicFile(self.directory / f"{service}.drain")
                config = TemplateMinerConfig()
                config.drain_sim_th = 0.7
                self.miners[service] = TemplateMiner(persistence, config)
            result = self.miners[service].add_log_message(message)
        endpoint = re.sub(rf"(?<=/)(?:\d+|{UUID})(?=/|$)", "<id>", event.get("endpoint") or "", flags=re.I)
        fields = [service, event["error_type"].casefold(), result["cluster_id"],
                  endpoint, top_frame(event.get("stack_trace"))]
        return hashlib.sha256(json.dumps(fields).encode()).hexdigest(), result["template_mined"]

"""Service-local template state. Run a single writer per state directory."""
import hashlib
import ipaddress
import json
import re
import threading
from pathlib import Path
from uuid import UUID as Epoch, uuid4

from drain3 import TemplateMiner
from drain3.file_persistence import FilePersistence
from drain3.template_miner_config import TemplateMinerConfig

UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
IPV6 = re.compile(r"\[[0-9a-f:.]+\](?::\d+)?|(?<![\w:])[0-9a-f:]*:[0-9a-f:]*:[0-9a-f:.]*", re.I)
# Match complete DNS labels, never a prefix inside a dotted package name.
LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
TLD = r"com|net|org|edu|gov|io|co|uk|de|cn|hk|jp|in|au|ca|fr|us|ru|br|it|es|nl|sg|tw|kr|ch|info|biz|dev|app|ai|me|mil|xyz"
HOST = (
    rf"(?<![\w.$-])(?=[a-z0-9.-]*[a-z])(?:"
    rf"(?:{LABEL}\.)*{LABEL}:\d{{1,5}}|(?:{LABEL}\.)+(?:{TLD})"
    rf")(?![\w$-]|\.[\w$-])"
)


PACKAGE_ROOTS = frozenset("com org net io java javax kotlin android scala".split())


def mask_host(match):
    # A stack location can look like an internal hostname with a port.
    value = match.group()
    name, _, port = value.partition(":")
    labels = name.split(".")
    if labels[0].casefold() in PACKAGE_ROOTS or (len(labels) == 1 and name.casefold() != "localhost"):
        return value
    if port:
        if not 0 < int(port) <= 65535:
            return value
        if labels[-1].lower() in {"java", "py", "js", "ts", "cpp", "go", "rs"}:
            return value
        if len(labels) > 1 and labels[-1].lower() not in TLD.split("|"):
            if any(label[0].isupper() and not label.isupper() for label in labels):
                return value
    return "<host>"


MASKS = [
    (r"\S+\.exe\b", "<exe>"),
    (r"\b(?:\d{1,3}\.){3}\d{1,3}:\d+\b", "<host>"),
    (r"\b(?:\d{1,3}\.){3}\d{1,3}\b", "<ip>"),
    (HOST, mask_host),
    (UUID, "<uuid>"),
    (r"\bblk_-?\d+\b", "<blk>"),
    (r"\b0x[0-9a-f]+\b|\b[0-9a-f]{12,}\b", "<hex>"),
    (r"(?:[a-z]:)?(?:[/\\][\w.\-]+)+[/\\]?", "<path>"),
    # Keep an attached numeric suffix as a separate token so a versioned
    # identifier retains its alphabetic part during template generalization.
    (r"(?<![\w.$-])((?-i:[A-Z]+))\d+(?=\s|$)", r"\1 <num>"),
    (r"[-+]?\d+(?:\.\d+)?", "<num>"),
]


def ipv6(match):
    value = match.group()
    try:
        ipaddress.IPv6Address(value.split("]")[0].lstrip("["))
    except ValueError:
        return value
    return "<host>" if "]:" in value else "<ip>"


def normalize_tokens(value):
    return re.sub(r"<(ip|mac|jwt|aws|api|email|card):[0-9a-f]{6,64}>", r"<\1>", value)


def mask(message):
    message = normalize_tokens(message)
    message = re.sub(r"blk_-?<card>", "<blk>", message, flags=re.I)
    # Preserve the existing host:port and long numeric ID template categories.
    message = message.replace("<ip>:<port>", "<host>").replace("<card>", "<hex>")
    message = IPV6.sub(ipv6, message)
    for pattern, token in MASKS:
        message = re.sub(pattern, token, message, flags=re.I)
    return " ".join(message.casefold().split())


def top_frame(stack):
    frames = normalize_tokens(stack or "").splitlines()
    lines = frames[1:] if len(frames) > 1 else frames
    frame = next((line.strip() for line in lines if "node:internal" not in line and "node_modules" not in line), "")
    frame = re.sub(r":\d+(?::\d+)?", "", frame)
    return re.sub(r"(?:file://)?/(?:[^/()\s]+/)+", "", frame)


class AtomicFile(FilePersistence):
    # The original Drain3 snapshots are base64. Keep the epoch and those
    # bytes in one atomic replacement so they cannot get out of sync.
    MAGIC = b"opsguard-v1:"

    def load_state(self):
        data = super().load_state()
        if not data:
            self.epoch = uuid4().hex
            return None
        if not data.startswith(self.MAGIC):
            self.epoch = ""
            return data
        epoch, payload = data[len(self.MAGIC):].split(b"\n", 1)
        self.epoch = Epoch(hex=epoch.decode("ascii")).hex
        return payload

    def save_state(self, state):
        if self.epoch:
            state = self.MAGIC + self.epoch.encode("ascii") + b"\n" + state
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
                miner = TemplateMiner(persistence, config)
                self.miners[service] = (miner, persistence.epoch if persistence else uuid4().hex)
            miner, epoch = self.miners[service]
            try:
                result = miner.add_log_message(message)
            except Exception:
                # A failed snapshot must not leave an unsaved cluster in use.
                del self.miners[service]
                raise
        endpoint = re.sub(rf"(?<=/)(?:\d+|{UUID})(?=/|$)", "<id>", normalize_tokens(event.get("endpoint") or ""), flags=re.I)
        fields = [service, normalize_tokens(event["error_type"]).casefold(), result["cluster_id"],
                  endpoint, top_frame(event.get("stack_trace"))]
        if epoch:  # Preserve the exact pre-epoch signature for old snapshots.
            fields.append(epoch)
        return hashlib.sha256(json.dumps(fields).encode()).hexdigest(), result["template_mined"]

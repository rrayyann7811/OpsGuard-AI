import random

USER, ORDER, PAYMENT = SERVICES = ("user-service", "order-service", "payment-service")
SCENARIOS = {
    "baseline": ("none", None),
    "db_down": ("database", "record-store"),
    "slow_dependency": ("dependency", "inbound-link"),
    "network_partition": ("network", "inbound-link"),
    "bad_config_deploy": ("config", "currency"),
    "memory_leak": ("code", "record-cache"),
    "dependency_5xx": ("dependency", "policy-provider"),
    "cpu_saturation": ("capacity", "policy-worker"),
    "expired_credentials": ("config", "provider-auth"),
    "clock_skew": ("time", "signature-clock"),
}


def target_for(scenario, seed):
    if scenario != "baseline":
        return random.Random(f"{scenario}:{seed}").choice(SERVICES)

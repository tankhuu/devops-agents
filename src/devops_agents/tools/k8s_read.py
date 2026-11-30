"""Build kubectl read commands. The verb set is get, describe, and logs."""

from __future__ import annotations

import re

from devops_agents.policy import PolicyViolation, assert_command_allowed

READ_VERBS = {"get", "describe", "logs"}
TOKEN = re.compile(r"^[A-Za-z0-9._-]+$")


def build_argv(
    *,
    verb: str,
    kind: str,
    name: str | None,
    namespace: str,
    tail: int = 100,
    output: str | None = None,
) -> list[str]:
    if verb not in READ_VERBS:
        raise PolicyViolation(f"kubectl verb is not allowed: {verb}")
    for label, value in (("kind", kind), ("namespace", namespace)):
        if not TOKEN.fullmatch(value):
            raise PolicyViolation(f"invalid {label}: {value}")
    if name is not None and not TOKEN.fullmatch(name):
        raise PolicyViolation(f"invalid name: {name}")
    if verb == "logs":
        if not name:
            raise PolicyViolation("logs requires a pod name")
        if not 1 <= tail <= 500:
            raise PolicyViolation("log tail must be between 1 and 500")
        argv = ["kubectl", "logs", name, "-n", namespace, "--tail", str(tail)]
    elif name:
        argv = ["kubectl", verb, kind, name, "-n", namespace]
    else:
        argv = ["kubectl", verb, kind, "-n", namespace]
    if output and verb == "get":
        argv.extend(["-o", output])
    assert_command_allowed(" ".join(argv))
    return argv

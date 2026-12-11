"""The fixed synthetic identities the workbench acts as (US-5.2a AC2).

There is no real authentication yet, so the page offers only these. A typed-in name was
rejected because anyone could then write a real person's name into the audit ledger.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class DemoUser:
    actor_id: str
    role: str
    display_name: str


# The coordinator comes first, so a search runs as the coordinator unless another is chosen.
DEMO_USERS = (
    DemoUser(actor_id="demo-coordinator", role="COORDINATOR", display_name="Demo Coordinator"),
    DemoUser(actor_id="demo-physician", role="PHYSICIAN", display_name="Demo Physician"),
)

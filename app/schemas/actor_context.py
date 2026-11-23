"""Who is performing a write, as recorded in the 21 CFR Part 11 audit ledger."""

from pydantic import BaseModel, ConfigDict


class ActorContext(BaseModel):
    model_config = ConfigDict(frozen=True)

    actor_id: str
    actor_role: str

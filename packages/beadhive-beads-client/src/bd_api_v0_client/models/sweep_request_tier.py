from enum import StrEnum


class SweepRequestTier(StrEnum):
    DURABLE = "durable"
    EPHEMERAL = "ephemeral"
    WISPS_PLANE = "wisps-plane"

    def __str__(self) -> str:
        return str(self.value)

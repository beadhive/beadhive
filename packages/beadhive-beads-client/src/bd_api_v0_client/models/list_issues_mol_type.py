from enum import StrEnum


class ListIssuesMolType(StrEnum):
    PATROL = "patrol"
    SWARM = "swarm"
    WORK = "work"

    def __str__(self) -> str:
        return str(self.value)

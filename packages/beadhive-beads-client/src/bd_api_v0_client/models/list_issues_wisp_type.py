from enum import StrEnum


class ListIssuesWispType(StrEnum):
    ERROR = "error"
    ESCALATION = "escalation"
    GC_REPORT = "gc_report"
    HEARTBEAT = "heartbeat"
    PATROL = "patrol"
    PING = "ping"
    RECOVERY = "recovery"

    def __str__(self) -> str:
        return str(self.value)

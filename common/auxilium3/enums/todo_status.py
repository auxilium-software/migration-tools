from enum import Enum


class TodoStatus(str, Enum):
    NEEDS_ACTION = "NeedsAction"
    IN_PROGRESS = "InProgress"
    COMPLETED = "Completed"
    CANCELLED = "Cancelled"

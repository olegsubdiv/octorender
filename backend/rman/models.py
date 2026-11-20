from enum import Enum


class JobStatus(str, Enum):
    ANALYZING = "ANALYZING"
    QUEUED = "QUEUED"
    RENDERING = "RENDERING"
    DONE = "DONE"
    ERROR = "ERROR"
    CANCELED = "CANCELED"


class FrameStatus(str, Enum):
    PENDING = "PENDING"
    RENDERING = "RENDERING"
    DONE = "DONE"
    FAILED = "FAILED"

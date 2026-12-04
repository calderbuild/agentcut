"""Data exchanged by the production agents. Provider JSON keeps its extra fields."""
from dataclasses import dataclass, field
import time
from typing import Callable, TypedDict


DEFAULT_DURATION = 30
DEFAULT_NUM_SHOTS = 3
DEFAULT_INCLUDE_MUSIC = True


class OutlineShot(TypedDict, total=False):
    """The writer receives the Director's raw shot; only mood is read locally."""
    shot_number: int
    duration: int
    visual_description: str
    narration: str
    mood: str


class _VideoMetadata(TypedDict):
    title: str
    style: str
    total_duration: int


class Outline(_VideoMetadata):
    shots: list[OutlineShot]


class _ShotOptions(TypedDict, total=False):
    duration: int
    mood: str
    subtitle: str


class ScriptShot(_ShotOptions):
    shot_number: int
    video_prompt: str
    narration: str


class ShotList(TypedDict):
    """Visual, Voice and Editor accept shots without the writer's video metadata."""
    shots: list[ScriptShot]


class ProductionScript(_VideoMetadata, ShotList):
    """The writer copies video metadata from the outline into the finished script."""


class VideoArtifact(TypedDict):
    shot_number: int
    video_path: str
    duration: int


class VoiceArtifact(TypedDict):
    shot_number: int
    audio_path: str


class PipelineResult(TypedDict):
    output_path: str
    stages: dict[str, object]


ProgressCallback = Callable[[str, int, int], None]


@dataclass
class PipelineEvent:
    stage: str
    message: str
    progress: float
    data: dict = field(default_factory=dict)
    timestamp: float = field(default_factory=time.time)

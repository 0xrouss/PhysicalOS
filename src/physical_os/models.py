"""Shared wire contracts for README §§6–11."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import (
    AfterValidator, AwareDatetime, BaseModel, BeforeValidator, ConfigDict, Field, JsonValue, TypeAdapter,
    ValidationInfo, field_validator, model_validator,
)


def version_one(value):
    if type(value) is not int or value != 1:
        raise ValueError("schema_version must be the integer 1")
    return value


SchemaVersion = Annotated[Literal[1], BeforeValidator(version_one)]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


Id = Annotated[str, Field(min_length=1, max_length=128)]
Text = Annotated[str, Field(min_length=1, max_length=500)]
Epoch = Annotated[int, Field(ge=1)]
Timestamp = Annotated[AwareDatetime, Field(strict=False)]
BootId = Annotated[str, AfterValidator(lambda value: str(UUID(value))), Field(json_schema_extra={"format": "uuid"})]
View = Literal["front", "side", "back"]
Mode = Literal["physical", "simulation"]
CapabilityName = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+\.v[1-9][0-9]*$", max_length=128)]
CAPTURE = "vision.capture.v1"
DETECT = "vision.detect.v1"
OCR = "vision.ocr.v1"
# Console live view: the camera pushes JPEG frames to the server while an operator watches.
PREVIEW = "vision.preview.v1"
# Served by PhysicalOS for every ready camera: a photo answered by a vision-language model (MiniCPM-V).
DESCRIBE = "vision.describe.v1"
INFERENCE = (DETECT, OCR)
DISPLAY = "ui.display.v1"
PROMPT = "ui.prompt.v1"
CLEAR = "ui.clear.v1"
BUILTIN_CAPABILITIES = {CAPTURE, PREVIEW, DESCRIBE, *INFERENCE, DISPLAY, PROMPT, CLEAR}
MissionState = Literal["active", "paused", "awaiting_approval", "completed", "cancelled"]
OperationState = Literal["accepted", "running", "succeeded", "failed", "unknown", "cancelled"]
InteractionState = Literal["pending", "responded", "cancelled", "expired"]
Properties = Annotated[dict[str, JsonValue], Field(max_length=64)]


class Capability(Contract):
    name: CapabilityName
    health: Literal["ready", "unavailable"]
    properties: Properties = Field(default_factory=dict)
    input_schema: dict[str, JsonValue] | bool | None = None
    output_schema: dict[str, JsonValue] | bool | None = None


class Capabilities(Contract):
    capabilities: Annotated[list[Capability], Field(max_length=64)]

    @model_validator(mode="after")
    def unique_names(self) -> Self:
        names = [item.name for item in self.capabilities]
        if len(names) != len(set(names)):
            raise ValueError("Capability names must be unique")
        return self


class Register(Capabilities):
    schema_version: SchemaVersion
    device_id: Id
    boot_id: BootId
    label: Text
    adapter_kind: Id
    metadata: Properties = Field(default_factory=dict)


class Session(Contract):
    boot_id: BootId
    connection_epoch: Epoch


class Heartbeat(Session, Capabilities):
    pass


class Device(Register, Session):
    status: Literal["online", "offline", "disabled"]
    last_seen_at: Timestamp
    simulated: bool
    virtual: bool
    busy_resources: list[str] = Field(default_factory=list)


class Registration(Session):
    schema_version: SchemaVersion = 1
    device_id: Id
    heartbeat_interval_ms: int
    poll_interval_ms: int
    offline_after_ms: int
    registry_revision: int
    simulated: bool
    virtual: bool


class Choice(Contract):
    id: Id
    label: Text


class CaptureArgs(Contract):
    """A plain photo by default. ``verify_view`` asks the server to check ``target_view`` against the mission fixture."""
    target_view: View | None = None
    verify_view: bool = False

    @model_validator(mode="after")
    def view_to_verify(self) -> Self:
        if self.verify_view and self.target_view is None:
            raise ValueError("verify_view requires target_view")
        return self


class PreviewArgs(Contract):
    """Open the camera's live view in the operator console. The camera streams while someone watches."""
    seconds: Annotated[int, Field(ge=1, le=120)] = 60


class PreviewResult(Contract):
    streaming: bool
    seconds: Annotated[int, Field(ge=0, le=120)]
    fps: Annotated[float, Field(ge=0, le=30)]


class FrameArgs(Contract):
    source: Literal["frame"]


class EvidenceArgs(Contract):
    source: Literal["evidence"]
    evidence_id: Id


InferenceArgs = Annotated[FrameArgs | EvidenceArgs, Field(discriminator="source")]


class DescribeArgs(Contract):
    """Answer an open question about what the camera sees, in the language of the question."""
    question: Annotated[str, Field(min_length=1, max_length=500,
                                   description="The speaker's question, e.g. «¿qué ves?», «¿qué tengo en la mano?», «what changed?»")] = "Describe what you see."
    source: Literal["camera", "evidence"] = Field("camera", description="camera takes a new photo; evidence reuses evidence_id")
    evidence_id: Id | None = Field(None, description="Stored photo to look at when source is evidence")
    compare_evidence_id: Id | None = Field(None, description="Earlier photo to compare with, for «¿y ahora qué ha cambiado?»")
    answer_format: Literal["text", "yes_no"] = "text"

    @model_validator(mode="after")
    def evidence_source(self) -> Self:
        if (self.source == "evidence") != (self.evidence_id is not None):
            raise ValueError("source=evidence requires evidence_id, and only then")
        return self


class DescribeResult(Contract):
    answer: Annotated[str, Field(min_length=1, max_length=1000)]
    model: Id
    evidence_id: Id
    compare_evidence_id: Id | None = None
    latency_ms: Annotated[float, Field(ge=0)]
    # True when MiniCPM-V was unreachable and the answer comes from the camera's local object detection.
    fallback: bool = False
    labels: list[str] = Field(default_factory=list)


class DisplayArgs(Contract):
    text: Text


class PromptArgs(Contract):
    prompt: Text
    choices: Annotated[list[Choice], Field(min_length=1, max_length=3)]

    @model_validator(mode="after")
    def unique_choices(self) -> Self:
        ids = [choice.id for choice in self.choices]
        if len(set(ids)) != len(ids):
            raise ValueError("Choice IDs must be unique")
        return self


class ClearArgs(Contract):
    interaction_id: Id


class ListInput(Contract):
    device_id: Id | None = None
    capability: CapabilityName | None = None
    online_only: bool = True
    detail: Literal["full", "summary"] = "full"


class StatusInput(Contract):
    mission_id: Id | None = None
    operation_id: Id | None = None
    after_event_id: Annotated[int, Field(ge=0)] | None = None
    wait_ms: Annotated[int, Field(ge=0, le=10_000)] = 0
    include_images: bool = False

    @model_validator(mode="after")
    def check_target(self) -> Self:
        if (self.mission_id is None) == (self.operation_id is None):
            raise ValueError("Supply exactly one of mission_id or operation_id")
        if self.include_images and self.operation_id is None:
            raise ValueError("Request images with an operation_id")
        return self


class Mutation(Contract):
    idempotency_key: Id


class CreateMission(Mutation):
    action: Literal["mission.create"]
    template_id: Literal["document_three_views"]
    fixture_id: Literal["three_faces_v1"]
    goal_text: Annotated[str, Field(min_length=1, max_length=4000)]
    mode: Mode


class MissionAction(Mutation):
    mission_id: Id


class Note(MissionAction):
    action: Literal["mission.note"]
    text: Annotated[str, Field(min_length=1, max_length=2000)]
    related_operation_ids: Annotated[list[Id], Field(max_length=100)] = Field(default_factory=list)


class Pause(MissionAction):
    action: Literal["mission.pause"]
    reason: Text


class Resume(MissionAction):
    action: Literal["mission.resume"]


class Cancel(MissionAction):
    action: Literal["mission.cancel"]
    reason: Text


class RequestApproval(MissionAction):
    action: Literal["mission.request_approval"]
    device_id: Id


class CancelInteraction(MissionAction):
    action: Literal["interaction.cancel"]
    interaction_id: Id
    reason: Text


class Invoke(MissionAction):
    action: Literal["capability.invoke"]
    device_id: Id
    connection_epoch: Epoch
    capability: CapabilityName
    arguments: dict[str, JsonValue]

    @field_validator("arguments")
    @classmethod
    def check_arguments(cls, arguments, info: ValidationInfo):
        # Validating here keeps argument errors under arguments.<field> instead of the action's top level.
        capability = info.data.get("capability")
        if capability == CLEAR:
            raise ValueError("ui.clear.v1 is internal")
        validate_command_arguments(capability, arguments)
        return arguments


COMMAND_ARGUMENTS = {
    CAPTURE: TypeAdapter(CaptureArgs), PREVIEW: TypeAdapter(PreviewArgs), DESCRIBE: TypeAdapter(DescribeArgs), DETECT: TypeAdapter(InferenceArgs), OCR: TypeAdapter(InferenceArgs),
    DISPLAY: TypeAdapter(DisplayArgs), PROMPT: TypeAdapter(PromptArgs), CLEAR: TypeAdapter(ClearArgs),
}


def validate_command_arguments(capability, arguments):
    if capability in COMMAND_ARGUMENTS:
        COMMAND_ARGUMENTS[capability].validate_python(arguments)


ExecuteInput = Annotated[
    CreateMission | Note | Pause | Resume | Cancel | RequestApproval | CancelInteraction | Invoke,
    Field(discriminator="action"),
]
execute_input = TypeAdapter(ExecuteInput)


class InteractionDelivery(Contract):
    interaction_id: Id
    kind: Literal["guidance", "approval"]
    result_revision: int | None


class Command(Session):
    schema_version: SchemaVersion = 1
    operation_id: Id
    mission_id: Id
    device_id: Id
    capability: CapabilityName
    arguments: dict[str, JsonValue]
    execution_timeout_ms: Annotated[int, Field(gt=0)]
    interaction: InteractionDelivery | None = None

    @model_validator(mode="after")
    def check_delivery(self) -> Self:
        validate_command_arguments(self.capability, self.arguments)
        if (self.capability == "ui.prompt.v1") != (self.interaction is not None):
            raise ValueError("Prompt commands require an interaction delivery")
        return self


class ImageMetadata(Session):
    schema_version: SchemaVersion
    frame_seq: Annotated[int, Field(ge=0)]
    captured_at_device: Timestamp | None = None
    width: Annotated[int, Field(ge=1, le=1280)]
    height: Annotated[int, Field(ge=1, le=960)]
    mime_type: Literal["image/jpeg"]


class DisplayResult(Contract):
    displayed: Literal[True]
    interaction_id: Id | None = None


class ClearResult(Contract):
    cleared: bool
    interaction_id: Id | None = None


Score = Annotated[float, Field(ge=0, le=1)]
Point = Annotated[list[int], Field(min_length=2, max_length=2)]


class Detection(Contract):
    label: Text
    score: Score
    x: int
    y: int
    w: Annotated[int, Field(ge=0)]
    h: Annotated[int, Field(ge=0)]


class OCRLine(Contract):
    text: Annotated[str, Field(max_length=256)]
    score: Score
    box: Annotated[list[Point], Field(min_length=4, max_length=4)]


class InferenceResult(Contract):
    model: Id
    width: Annotated[int, Field(ge=1, le=1280)]
    height: Annotated[int, Field(ge=1, le=960)]
    inference_ms: Annotated[float, Field(ge=0)]
    truncated: bool


class DetectionResult(InferenceResult):
    boxes: Annotated[list[Detection], Field(max_length=100)]


class OCRResult(InferenceResult):
    lines: Annotated[list[OCRLine], Field(max_length=40)]


INFERENCE_RESULTS = {DETECT: DetectionResult, OCR: OCRResult}
display_result = TypeAdapter(DisplayResult | ClearResult)


class ErrorDetail(Contract):
    code: Id
    message: Text
    retryable: bool


class DeviceResult(Session):
    result: JsonValue = None
    error: ErrorDetail | None = None

    @model_validator(mode="after")
    def one_outcome(self) -> Self:
        has_result = "result" in self.model_fields_set
        if (self.error is None and not has_result) or (self.error is not None and self.result is not None):
            raise ValueError("Supply exactly one of result or error")
        return self


class HumanResponse(Session):
    interaction_id: Id
    display_operation_id: Id
    result_revision: Annotated[int, Field(ge=0)] | None = None
    choice_id: Id


class FrameInspection(Contract):
    """Decoded image facts returned by the vision verifier to the runtime."""

    width: int
    height: int
    detected_markers: list[int]
    marker_dictionary: str | None = None


class ViewValidation(Contract):
    accepted: bool
    reason: str | None
    detected_markers: list[int] = Field(default_factory=list)
    matched_marker: int | None = None
    expected_marker: int | None = None


class Evidence(ImageMetadata):
    evidence_id: Id
    mission_id: Id
    operation_id: Id
    device_id: Id
    received_at: Timestamp
    sha256: str
    storage_path: str
    detected_markers: list[int]
    target_view: View | Literal["any"]
    validation: ViewValidation
    simulated: bool


class Interaction(InteractionDelivery):
    mission_id: Id
    target_device_id: Id
    display_operation_id: Id
    delivered_boot_id: BootId | None
    delivered_connection_epoch: Epoch | None
    prompt: Text
    choices: list[Choice]
    state: InteractionState
    created_at: Timestamp
    expires_at: Timestamp
    answered_at: Timestamp | None
    answer: str | None


class Operation(Session):
    operation_id: Id
    mission_id: Id
    device_id: Id
    capability: CapabilityName
    arguments: dict[str, JsonValue]
    idempotency_key: Id
    state: OperationState
    eligible_for_progress: bool
    created_at: Timestamp
    dispatched_at: Timestamp | None
    acknowledged_at: Timestamp | None
    finished_at: Timestamp | None
    deadline_at: Timestamp | None
    result: Properties | None
    error: ErrorDetail | None


class Mission(Contract):
    mission_id: Id
    template_id: Literal["document_three_views"]
    fixture_id: Literal["three_faces_v1"]
    object_id: Id
    goal_text: str
    mode: Mode
    status: MissionState
    result_revision: int
    created_at: Timestamp
    updated_at: Timestamp
    accepted_views: dict[View, Id]
    missing_views: list[View]
    blockers: list[str]
    pending_interactions: list[Interaction]
    last_agent_activity_at: Timestamp | None


class Event(Contract):
    event_id: int
    type: str
    mission_id: Id | None
    device_id: Id | None
    operation_id: Id | None
    created_at: Timestamp
    payload: Properties

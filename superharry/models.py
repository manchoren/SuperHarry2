import uuid
import secrets

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone


def telegram_challenge_expiration():
    return timezone.now() + timezone.timedelta(minutes=10)


def telegram_challenge_token():
    return secrets.token_urlsafe(32)


class UserProfile(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="profile")
    avatar = models.BinaryField(null=True, blank=True)
    must_change_password = models.BooleanField(default=False)
    deletion_pending = models.BooleanField(default=False)
    deletion_stop_confirmed = models.BooleanField(default=False)
    preferred_model = models.CharField(max_length=255, default="auto")
    interface_language = models.CharField(
        max_length=10,
        choices=(("en", "English"), ("es-419", "Español (Latinoamérica)")),
        default="en",
    )


class TelegramLinkChallenge(models.Model):
    account = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="telegram_link_challenges")
    token = models.CharField(max_length=64, unique=True, default=telegram_challenge_token)
    created_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField(default=telegram_challenge_expiration)
    consumed_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    telegram_user_id = models.BigIntegerField(null=True, blank=True)
    private_chat_id = models.BigIntegerField(null=True, blank=True)

    @property
    def used(self):
        return self.consumed_at is not None

    @property
    def revoked(self):
        return self.revoked_at is not None


class TelegramChatLink(models.Model):
    account = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="telegram_chat_link")
    telegram_user_id = models.BigIntegerField()
    private_chat_id = models.BigIntegerField()
    linked_at = models.DateTimeField(default=timezone.now)
    revoked_at = models.DateTimeField(null=True, blank=True)
    saved_model = models.CharField(max_length=255, default="auto")
    saved_memory_enabled = models.BooleanField(default=True)
    active_conversation = models.ForeignKey(
        "Conversation",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )


class TelegramFileRetrievalRequest(models.Model):
    account = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="telegram_file_retrieval_requests",
    )
    inbound_update_id = models.BigIntegerField(unique=True)
    original_intent = models.TextField()
    state = models.CharField(max_length=32, default="pending")
    matches = models.JSONField(default=list)
    matching_evidence = models.JSONField(default=dict)
    proposed_file = models.JSONField(default=dict)
    review_hold = models.JSONField(default=dict)
    selected_kind = models.CharField(max_length=16, blank=True, default="")
    selected_id = models.BigIntegerField(null=True, blank=True)
    conversation_id = models.BigIntegerField(null=True, blank=True)
    proposed_name = models.CharField(max_length=255, blank=True, default="")
    acknowledgement_sent_at = models.DateTimeField(null=True, blank=True)
    dispatch_started_at = models.DateTimeField(null=True, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    delivery_outcome = models.CharField(max_length=32, blank=True, default="")
    retry_count = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)


class TelegramInboundUpdate(models.Model):
    update_id = models.BigIntegerField(unique=True)
    request = models.ForeignKey(
        TelegramFileRetrievalRequest,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="inbound_updates",
    )
    chat_submission = models.OneToOneField(
        "ChatSubmission",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="telegram_inbound_update",
    )
    update_type = models.CharField(max_length=32)
    payload = models.JSONField(default=dict)
    processed_at = models.DateTimeField(default=timezone.now)

class TelegramReplyDelivery(models.Model):
    account = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="telegram_reply_deliveries",
    )
    chat_submission = models.OneToOneField(
        "ChatSubmission",
        on_delete=models.CASCADE,
        related_name="telegram_reply_delivery",
    )
    original_answer = models.TextField()
    state = models.CharField(max_length=32, default="pending")
    delivery_outcome = models.CharField(max_length=32, blank=True, default="")
    retry_count = models.PositiveSmallIntegerField(default=0)
    last_attempt_at = models.DateTimeField(null=True, blank=True)
    text_chunk_outcomes = models.JSONField(default=list, blank=True)
    file_delivery_outcomes = models.JSONField(default=list, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)



class ModelVisibility(models.Model):
    model_id = models.CharField(max_length=255, unique=True)
    enabled = models.BooleanField(default=True)

    class Meta:
        ordering = ("model_id",)

    @classmethod
    def is_enabled(cls, model_id):
        state = cls.objects.filter(model_id=model_id).values_list("enabled", flat=True).first()
        return state is not False


class ModelFavorite(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="model_favorites")
    model_id = models.CharField(max_length=255)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("user", "model_id"), name="unique_user_model_favorite")]


class Conversation(models.Model):
    full_access = models.BooleanField(default=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    title = models.CharField(max_length=100)
    memory_enabled = models.BooleanField(default=True)
    preferred_model = models.CharField(max_length=255, default="auto")
    reasoning_effort = models.CharField(max_length=16, default="none")
    telegram_managed = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now, null=True, blank=True)
    last_opened_at = models.DateTimeField(null=True, blank=True)
    seen_through = models.DateTimeField(null=True, blank=True)


class ConversationWorkspace(models.Model):
    conversation = models.OneToOneField(
        Conversation,
        on_delete=models.CASCADE,
        related_name="workspace",
    )
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    revision = models.PositiveBigIntegerField(default=0)
    byte_count = models.PositiveBigIntegerField(default=0)
    file_count = models.PositiveIntegerField(default=0)
    active_operation = models.CharField(max_length=64, blank=True, default="")
    admission_open = models.BooleanField(default=True)
    cleanup_pending = models.BooleanField(default=False)
    storage_key = models.CharField(max_length=255, unique=True)
    updated_at = models.DateTimeField(auto_now=True)
    published_output_versions = models.JSONField(default=dict)

    @property
    def storage_path(self):
        from .conversation_workspaces import workspace_storage_path

        return str(workspace_storage_path(self))

    @property
    def committed_root(self):
        from pathlib import Path

        return Path(self.storage_path) / "committed"

    def prepare_candidate(self):
        from .conversation_workspaces import prepare_workspace_candidate

        return prepare_workspace_candidate(self)

    def commit_candidate(self, owner, candidate, outcome):
        from .conversation_workspaces import commit_workspace_candidate

        return commit_workspace_candidate(self, owner, candidate, outcome)

    def commit_file_change(self, owner, relative_path, payload, outcome):
        from .conversation_workspaces import commit_file_change

        return commit_file_change(self, owner, relative_path, payload, outcome)

    def write_file(self, owner, relative_path, payload):
        from .conversation_workspaces import write_workspace_file

        return write_workspace_file(self, owner, relative_path, payload)

    def read_file(self, relative_path):
        from .conversation_workspaces import read_workspace_file

        return read_workspace_file(self, relative_path)

    def copy_imported_input(self, owner, name, payload):
        from .conversation_workspaces import copy_workspace_input

        return copy_workspace_input(self, owner, name, payload)

    def import_authorized_input(self, owner, chat_input):
        from .conversation_workspaces import import_authorized_workspace_input

        return import_authorized_workspace_input(self, owner, chat_input)


class ConversationWorkspaceInput(models.Model):
    workspace = models.ForeignKey(
        ConversationWorkspace,
        on_delete=models.CASCADE,
        related_name="input_links",
    )
    chat_input = models.ForeignKey(
        "ChatInput",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="workspace_links",
    )
    name = models.CharField(max_length=255)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("workspace", "name"),
                name="unique_workspace_input_name",
            ),
        ]


class ConversationEvent(models.Model):
    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE, related_name="events")
    content = models.CharField(max_length=255)
    created_at = models.DateTimeField(default=timezone.now)


class CrossConversationFileChoice(models.Model):
    conversation = models.OneToOneField(
        Conversation,
        on_delete=models.CASCADE,
        related_name="cross_conversation_file_choices",
    )
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="cross_conversation_file_choices",
    )
    ordered_results = models.JSONField(default=list)
    updated_at = models.DateTimeField(auto_now=True)


class ConversationSummary(models.Model):
    conversation = models.OneToOneField(Conversation, on_delete=models.CASCADE, related_name="summary")
    content = models.TextField()
    covered_message_ids = models.JSONField(default=list)
    fingerprint = models.CharField(max_length=64)
    updated_at = models.DateTimeField(auto_now=True)


class ChatRoute(models.Model):
    route_id = models.CharField(max_length=255)

    @classmethod
    def active_id(cls):
        return (
            cls.objects.filter(pk=1).values_list("route_id", flat=True).first()
            or settings.AUTO_CHAT_MODEL
            or settings.CHAT_MODEL
        )

    @classmethod
    def select(cls, route_id):
        cls.objects.update_or_create(pk=1, defaults={"route_id": route_id})


class VisionPolicy(models.Model):
    auxiliary_model = models.CharField(
        max_length=255,
        default="qwen3.5:4b",
        help_text="Local auxiliary model used for image inspection.",
    )
    ocr_engine = models.CharField(
        max_length=32,
        default="paddleocr",
        choices=(("paddleocr", "CPU PaddleOCR"),),
    )
    ocr_device = models.CharField(
        max_length=16,
        default="cpu",
        choices=(("cpu", "CPU"),),
    )
    placement = models.CharField(
        max_length=16,
        default="adaptive",
        choices=(("adaptive", "Adaptive"),),
    )
    automatic_preparation = models.BooleanField(default=True)
    max_active_inspections = models.PositiveSmallIntegerField(
        default=1,
        validators=(MinValueValidator(1), MaxValueValidator(16)),
    )
    idle_seconds = models.PositiveIntegerField(
        default=300,
        validators=(MinValueValidator(1), MaxValueValidator(86400)),
    )
    remote_opt_in = models.BooleanField(default=False)
    remote_destination = models.CharField(
        max_length=255,
        blank=True,
        default="",
        help_text="Concrete OmniRoute model ID. Routing aliases are not allowed.",
    )

    class Meta:
        verbose_name = "vision and auxiliary model policy"
        verbose_name_plural = "vision and auxiliary model policy"

    def as_dict(self):
        return {
            "auxiliary_model": self.auxiliary_model,
            "ocr_engine": self.ocr_engine,
            "ocr_device": self.ocr_device,
            "placement": self.placement,
            "automatic_preparation": self.automatic_preparation,
            "max_active_inspections": self.max_active_inspections,
            "idle_seconds": self.idle_seconds,
            "remote_opt_in": self.remote_opt_in,
            "remote_destination": self.remote_destination,
        }



class ChatLimits(models.Model):
    local_startup_model = models.CharField(
        max_length=8, default="large",
        choices=[("large", "Qwen4"), ("small", "Qwen 3.5"), ("none", "No preload")],
        help_text="Load this model at startup if the local router is empty. Only one model stays loaded.",
    )
    local_idle_minutes = models.PositiveSmallIntegerField(
        default=15, choices=[(0, "Never")] + [(n, f"{n} minutes") for n in (5, 10, 15, 30, 60)],
        verbose_name="Unload local model after inactivity",
        help_text="Shared across all users. Changes take effect at the next local router start.",
    )
    daily_messages = models.PositiveIntegerField(default=50)
    max_active_schedules = models.PositiveIntegerField(default=10)
    max_response_characters = models.PositiveIntegerField(
        default=12000, validators=[MinValueValidator(1)]
    )
    response_reservation_tokens = models.PositiveIntegerField(default=2048, validators=[MinValueValidator(1)])
    auto_context_window_tokens = models.PositiveIntegerField(default=8192, validators=[MinValueValidator(1)])
    unknown_context_window_tokens = models.PositiveIntegerField(null=True, blank=True, validators=[MinValueValidator(1)])
    preserve_first_messages = models.PositiveSmallIntegerField(default=1)
    preserve_recent_messages = models.PositiveSmallIntegerField(default=3)
    workspace_conversation_bytes = models.PositiveBigIntegerField(
        default=64 * 1024 * 1024,
        validators=[MinValueValidator(1)],
    )
    workspace_conversation_files = models.PositiveIntegerField(
        default=1000,
        validators=[MinValueValidator(1)],
    )
    workspace_account_bytes = models.PositiveBigIntegerField(
        default=512 * 1024 * 1024,
        validators=[MinValueValidator(1)],
    )
    workspace_account_files = models.PositiveIntegerField(
        default=8000,
        validators=[MinValueValidator(1)],
    )

    class Meta:
        verbose_name_plural = "chat limits"


class UserChatLimits(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    daily_messages = models.PositiveIntegerField(null=True, blank=True, help_text="Blank inherits the global limit.")
    max_response_characters = models.PositiveIntegerField(
        null=True, blank=True, validators=[MinValueValidator(1)],
        help_text="Blank inherits the global limit.",
    )

    class Meta:
        verbose_name_plural = "user chat limits"


class SavedMemory(models.Model):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    content = models.TextField()

    class Meta:
        ordering = ("-pk",)


class VmSkill(models.Model):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    name = models.SlugField(max_length=48, unique=True)
    purpose = models.CharField(max_length=255)
    instructions = models.TextField()
    files = models.JSONField(default=dict, blank=True)
    dependencies = models.JSONField(default=list, blank=True)
    operations = models.JSONField(default=list, blank=True)
    references = models.JSONField(default=dict, blank=True)


class SkillPreparation(models.Model):
    skill = models.OneToOneField(VmSkill, on_delete=models.CASCADE, related_name="preparation")
    job_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    fingerprint = models.CharField(max_length=64)
    payload = models.JSONField()
    lifecycle = models.CharField(max_length=16, blank=True, default="")
    lifecycle_generation = models.PositiveIntegerField(default=0)
    lifecycle_uncertain = models.BooleanField(default=False)


class SkillRun(models.Model):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    skill = models.ForeignKey(VmSkill, null=True, on_delete=models.SET_NULL)
    skill_name = models.CharField(max_length=48)
    repository_skill = models.BooleanField(default=False)
    operation = models.CharField(max_length=64, blank=True, default="")
    reply = models.ForeignKey("Message", null=True, blank=True, on_delete=models.CASCADE, related_name="skill_runs")
    retry_of = models.OneToOneField(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="retry_run",
    )
    job_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    lifecycle = models.CharField(max_length=16, blank=True, default="")
    lifecycle_generation = models.PositiveIntegerField(default=0)
    lifecycle_uncertain = models.BooleanField(default=False)
    execution_payload = models.JSONField(default=dict)
    artifacts_imported = models.BooleanField(default=False)
    selected_input_ids = models.JSONField(default=list)
    selected_artifact_ids = models.JSONField(default=list)


class ArtifactGroup(models.Model):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE, related_name="artifact_groups")
    name = models.CharField(max_length=255)
    automatic_key = models.CharField(max_length=255, blank=True, default="")

    class Meta:
        constraints = [models.UniqueConstraint(fields=("conversation", "automatic_key"), condition=~models.Q(automatic_key=""), name="unique_automatic_artifact_group")]


class SkillArtifact(models.Model):
    run = models.ForeignKey(SkillRun, on_delete=models.CASCADE, related_name="artifacts")
    group = models.ForeignKey(ArtifactGroup, null=True, blank=True, on_delete=models.SET_NULL, related_name="artifacts")
    name = models.CharField(max_length=255)
    payload = models.BinaryField()
    partial = models.BooleanField(default=False)
    updated_at = models.DateTimeField(default=timezone.now, null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("run", "name"), name="unique_skill_artifact_name")]


class ArtifactDelivery(models.Model):
    run = models.ForeignKey(SkillRun, on_delete=models.CASCADE, related_name="artifact_deliveries")
    artifact = models.ForeignKey(SkillArtifact, null=True, blank=True, on_delete=models.SET_NULL, related_name="deliveries")
    name = models.CharField(max_length=255)
    partial = models.BooleanField(default=False)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("run", "name"), name="unique_artifact_delivery_name")]


class WorkspaceArtifactDelivery(models.Model):
    workspace = models.ForeignKey(
        ConversationWorkspace,
        on_delete=models.CASCADE,
        related_name="artifact_deliveries",
    )
    reply = models.ForeignKey(
        "Message",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="workspace_artifact_deliveries",
    )
    run = models.ForeignKey(
        SkillRun,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="workspace_artifact_deliveries",
    )
    artifact = models.ForeignKey(
        SkillArtifact,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="workspace_delivery",
    )
    relative_path = models.CharField(max_length=255)
    md5 = models.CharField(max_length=32)
    revision = models.PositiveBigIntegerField()
    payload = models.BinaryField()
    state = models.CharField(max_length=16, default="pending")

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("workspace", "relative_path", "md5", "revision"),
                name="unique_workspace_output_delivery",
            ),
        ]


class FileAccessAudit(models.Model):
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="file_audit_actions")
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="file_audit_subjects")
    actor_id_snapshot = models.PositiveBigIntegerField(null=True, blank=True)
    actor_username = models.CharField(max_length=150, blank=True, default="")
    actor_is_privileged = models.BooleanField(default=False)
    owner_id_snapshot = models.PositiveBigIntegerField(null=True, blank=True)
    owner_username = models.CharField(max_length=150, blank=True, default="")
    owner_is_privileged = models.BooleanField(default=False)
    action = models.CharField(max_length=16)
    file_kind = models.CharField(max_length=16)
    file_id = models.PositiveBigIntegerField()
    file_name = models.CharField(max_length=255)
    occurred_at = models.DateTimeField(default=timezone.now)


class ChatProcessingAudit(models.Model):
    class Stage(models.TextChoices):
        ADMISSION = "admission", "Admission"
        VALIDATION = "validation", "Validation"
        MODEL_GATEWAY = "model_gateway", "Model gateway"
        TOOL_DISPATCH = "tool_dispatch", "Tool dispatch"
        SKILL_EXECUTION = "skill_execution", "Skill execution"
        FINALIZATION = "finalization", "Finalization"

    class Outcome(models.TextChoices):
        SUCCESS = "success", "Success"
        VALIDATION_REJECTED = "validation_rejected", "Validation rejected"
        GATEWAY_FAILURE = "gateway_failure", "Gateway failure"
        SKILL_FAILURE = "skill_failure", "Skill failure"
        INTERRUPTED = "interrupted", "Interrupted"
        CANCELLED = "cancelled", "Cancelled"
        TIMEOUT = "timeout", "Timeout"

    class State(models.TextChoices):
        PROCESSING = "processing", "Processing"
        TERMINAL = "terminal", "Terminal"

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="chat_processing_audits",
    )
    owner_id_snapshot = models.PositiveBigIntegerField(null=True, blank=True)
    owner_username = models.CharField(max_length=150, blank=True, default="")
    owner_is_privileged = models.BooleanField(default=False)
    diagnostic_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    conversation = models.ForeignKey(
        Conversation, on_delete=models.SET_NULL, null=True, blank=True
    )
    submission = models.ForeignKey(
        "ChatSubmission", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="processing_audits",
    )
    prompt_message = models.ForeignKey(
        "Message",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="chat_audit_prompts",
    )
    assistant_attempt = models.ForeignKey(
        "Message",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="chat_audit_attempts",
    )
    selected_model = models.CharField(max_length=255, blank=True, default="")
    selected_skill = models.CharField(max_length=48, blank=True, default="")
    operation = models.CharField(max_length=64, blank=True, default="")
    stage = models.CharField(max_length=24, choices=Stage)
    selected_inputs = models.JSONField(default=list, blank=True)
    selected_input_count = models.PositiveIntegerField(default=0)
    outcome = models.CharField(max_length=24, choices=Outcome)
    error_code = models.CharField(max_length=64, blank=True, default="")
    exception_class = models.CharField(max_length=64, blank=True, default="")
    explanation = models.CharField(max_length=240, blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)
    terminal_at = models.DateTimeField(null=True, blank=True)
    state = models.CharField(max_length=16, choices=State, default=State.PROCESSING, db_index=True)
    request_key = models.UUIDField(null=True, blank=True, db_index=True)


class AccountAudit(models.Model):
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="account_audit_actions",
    )
    target = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="account_audit_events",
    )
    actor_id_snapshot = models.PositiveBigIntegerField(null=True, blank=True)
    actor_username = models.CharField(max_length=150, blank=True, default="")
    actor_is_privileged = models.BooleanField(default=False)
    target_id_snapshot = models.PositiveBigIntegerField(null=True, blank=True)
    target_username = models.CharField(max_length=150)
    target_is_privileged = models.BooleanField(default=False)
    action = models.CharField(max_length=24)
    occurred_at = models.DateTimeField(default=timezone.now)


class ChatAuditAccess(models.Model):
    viewer = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    viewer_id_snapshot = models.PositiveBigIntegerField(null=True, blank=True)
    viewer_username = models.CharField(max_length=150, blank=True, default="")
    viewer_is_superuser = models.BooleanField(default=False)
    target_owner_id_snapshot = models.PositiveBigIntegerField(null=True, blank=True)
    target_owner_username = models.CharField(max_length=150, blank=True, default="")
    audit_record_id = models.PositiveBigIntegerField()
    occurred_at = models.DateTimeField(default=timezone.now, db_index=True)


class SkillOutbox(models.Model):
    job_id = models.UUIDField(primary_key=True, editable=False)
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    payload = models.JSONField()
    state = models.CharField(max_length=16, default="pending")
    preparation = models.OneToOneField(SkillPreparation, null=True, on_delete=models.CASCADE, related_name="outbox")
    execution = models.OneToOneField(SkillRun, null=True, on_delete=models.CASCADE, related_name="outbox")

    class Meta:
        constraints = [models.CheckConstraint(
            condition=(models.Q(preparation__isnull=False, execution__isnull=True) |
                       models.Q(preparation__isnull=True, execution__isnull=False)),
            name="skill_outbox_exactly_one_owner",
        )]


class CsvFile(models.Model):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    name = models.CharField(max_length=255)
    payload = models.BinaryField()


class CsvSummary(models.Model):
    file = models.OneToOneField(CsvFile, on_delete=models.CASCADE, related_name="summary")
    job_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)


class ChatInput(models.Model):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    message = models.ForeignKey("Message", null=True, blank=True, on_delete=models.CASCADE, related_name="attachments")
    conversation = models.ForeignKey(
        "Conversation",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="direct_sources",
    )
    name = models.CharField(max_length=255)
    media_type = models.CharField(max_length=32)
    payload = models.BinaryField()
    created_at = models.DateTimeField(default=timezone.now, null=True, blank=True)
    revision = models.PositiveBigIntegerField(default=1)


class OcrResult(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        RUNNING = "running", "Running"
        COMPLETE = "complete", "Complete"
        BLANK = "blank", "Blank"
        FAILED = "failed", "Failed"

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    conversation = models.ForeignKey(
        "Conversation",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="ocr_results",
    )
    source = models.ForeignKey(
        ChatInput,
        on_delete=models.CASCADE,
        related_name="ocr_results",
    )
    source_revision = models.PositiveBigIntegerField(default=1)
    source_payload_digest = models.CharField(max_length=64, blank=True, default="")
    operation = models.CharField(max_length=32, default="extract-text")
    engine_version = models.CharField(max_length=64, default="paddleocr-3.3.2-paddlepaddle-3.1.1-pp-ocrv5-en-es-419")
    parameters = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=32, choices=Status.choices, default=Status.PENDING)
    reason = models.CharField(max_length=100, blank=True, default="")
    text = models.TextField(blank=True, default="")
    blocks = models.JSONField(default=list, blank=True)
    claimed_at = models.DateTimeField(null=True, blank=True)
    storage_bytes = models.PositiveBigIntegerField(default=0)
    diagnostic_id = models.UUIDField(default=uuid.uuid4, editable=False)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("owner", "conversation", "source", "source_revision", "source_payload_digest", "operation", "engine_version", "parameters"),
                name="unique_owner_conversation_ocr_source",
            ),
        ]


class Message(models.Model):
    class Role(models.TextChoices):
        USER = "user", "User"
        ASSISTANT = "assistant", "Assistant"

    conversation = models.ForeignKey(
        Conversation, on_delete=models.CASCADE, related_name="messages"
    )
    prompt = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.CASCADE, related_name="replies"
    )
    role = models.CharField(max_length=9, choices=Role)
    content = models.TextField()
    selected_skill = models.CharField(max_length=48, blank=True, default="")
    selected_skills = models.JSONField(default=list, blank=True)
    auto_tool_discovery = models.BooleanField(default=True)
    auto_accept_browsing = models.BooleanField(default=False)
    full_access = models.BooleanField(default=False)
    activity = models.JSONField(default=list, blank=True)
    complete = models.BooleanField(default=True)
    in_progress = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now, null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("pk",)
        constraints = [
            models.UniqueConstraint(
                fields=("prompt",),
                condition=models.Q(complete=True) | models.Q(in_progress=True),
                name="one_active_or_complete_reply_per_prompt",
            ),
        ]


class RemovedChatInput(models.Model):
    message = models.ForeignKey(Message, on_delete=models.CASCADE, related_name="removed_attachments")
    name = models.CharField(max_length=255)


class ChatSubmission(models.Model):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    conversation = models.ForeignKey(Conversation, null=True, on_delete=models.CASCADE, related_name="submissions")
    reply = models.OneToOneField(Message, null=True, on_delete=models.CASCADE)
    key = models.UUIDField(default=uuid.uuid4)
    fingerprint = models.CharField(max_length=64)
    active = models.BooleanField(default=True)
    submitted_day = models.DateField(null=True)
    cancel_requested_at = models.DateTimeField(null=True, blank=True)
    cancellation_confirmed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=("owner", "submitted_day"))]
        constraints = [
            models.UniqueConstraint(
                fields=("conversation",), condition=models.Q(active=True), name="one_active_reply_per_conversation"
            ),
            models.UniqueConstraint(fields=("owner", "key"), name="unique_chat_submission_key"),
        ]

    def mark_submitted(self):
        if self.submitted_day is None:
            self.submitted_day = timezone.localdate()
            self.save(update_fields=("submitted_day",))


class Schedule(models.Model):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE)
    prompt = models.TextField()
    next_run = models.DateTimeField(null=True)
    timezone = models.CharField(max_length=64)
    repetition = models.CharField(max_length=8)
    wall_time = models.TimeField(null=True, blank=True)
    weekday = models.PositiveSmallIntegerField(null=True, blank=True)
    input_ids = models.JSONField(default=list, blank=True)
    created_by = models.ForeignKey("ScheduleOccurrence", null=True, blank=True, on_delete=models.SET_NULL, related_name="children")
    preferred_model = models.CharField(max_length=255, blank=True)
    canceled = models.BooleanField(default=False)
    paused_at = models.DateTimeField(null=True, blank=True)
    paused_next_run = models.DateTimeField(null=True, blank=True)

    @property
    def local_next_run(self):
        from zoneinfo import ZoneInfo
        return self.next_run.astimezone(ZoneInfo(self.timezone)) if self.next_run else None


class ScheduleOccurrence(models.Model):
    schedule = models.ForeignKey(Schedule, on_delete=models.CASCADE, related_name="occurrences")
    due_at = models.DateTimeField()
    status = models.CharField(max_length=24, default="claimed")
    reply = models.ForeignKey(Message, null=True, on_delete=models.SET_NULL)
    approval_file = models.ForeignKey(CsvFile, null=True, blank=True, on_delete=models.SET_NULL)
    user_request = models.TextField(blank=True)
    failure_reason = models.TextField(blank=True)
    skill_run = models.ForeignKey(SkillRun, null=True, blank=True, on_delete=models.SET_NULL)
    preparation_job = models.UUIDField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("schedule", "due_at"), name="unique_schedule_occurrence")]

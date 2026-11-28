"""Typed errors (COMPONENT_DESIGN C1). Every error has a `code` and context fields."""


class ContextProofError(Exception):
    code = "CONTEXTPROOF_ERROR"

    def __init__(self, message: str = "", **context: object) -> None:
        super().__init__(message or self.code)
        self.context = context


class ConfigError(ContextProofError):
    code = "CONFIG_ERROR"

    def __init__(self, variable: str, message: str) -> None:
        super().__init__(f"{variable}: {message}", variable=variable)
        self.variable = variable


class ForgeError(ContextProofError):
    code = "FORGE_ERROR"

    def __init__(self, message: str = "", *, status: int | None = None, **context: object) -> None:
        super().__init__(message, status=status, **context)
        self.status = status


class ForgeRetryableError(ForgeError):
    code = "FORGE_RETRYABLE"

    def __init__(
        self, message: str = "", *, status: int | None = None, retry_after_s: float | None = None
    ) -> None:
        super().__init__(message, status=status, retry_after_s=retry_after_s)
        self.retry_after_s = retry_after_s


class ForgePermanentError(ForgeError):
    code = "FORGE_PERMANENT"


class ForgeNotFound(ForgeError):
    code = "FORGE_NOT_FOUND"


class ModelError(ContextProofError):
    code = "MODEL_ERROR"


class ModelRetryableError(ModelError):
    code = "MODEL_RETRYABLE"


class ModelPermanentError(ModelError):
    code = "MODEL_PERMANENT"


class ModelRefusal(ModelError):
    code = "MODEL_REFUSED"

    def __init__(self, category: str | None = None) -> None:
        super().__init__(category=category)
        self.category = category


class ModelOutputTruncated(ModelError):
    code = "MODEL_OUTPUT_TRUNCATED"


class ModelSchemaError(ModelError):
    code = "SCHEMA_INVALID"

    def __init__(self, raw: str) -> None:
        super().__init__("model output did not match the wire schema", raw=raw)
        self.raw = raw


class ReplayMiss(ModelError):
    code = "REPLAY_MISS"

    def __init__(self, request_hash: str) -> None:
        super().__init__(f"no replay fixture for {request_hash}", request_hash=request_hash)
        self.request_hash = request_hash


class BudgetExceeded(ModelError):
    code = "BUDGET_EXCEEDED"


class ModelPriceUnknown(BudgetExceeded):
    """Raised before dispatch: a model without a price is never called."""

    code = "MODEL_PRICE_UNKNOWN"

    def __init__(self, model: str) -> None:
        super().__init__(f"model price unknown: {model}", model=model, scope="price")
        self.model = model


class PolicyViolation(ContextProofError):
    code = "POLICY_VIOLATION"


class EgressBlocked(ContextProofError):
    code = "EGRESS_BLOCKED"


class KillSwitchEngaged(ContextProofError):
    code = "KILL_SWITCH_ENGAGED"


class ActionCancelled(ContextProofError):
    code = "ACTION_CANCELLED"

    def __init__(self, kind: str, generation: int) -> None:
        super().__init__(f"{kind} cancelled", kind=kind, generation=generation)
        self.kind = kind
        self.generation = generation


class ShutdownCancelled(ActionCancelled):
    """Graceful shutdown: the job stays in its stage instead of becoming HALTED."""

    code = "SHUTDOWN_CANCELLED"


class AuditWriteError(ContextProofError):
    code = "AUDIT_WRITE_FAILED"


class InvalidTransition(ContextProofError):
    code = "INVALID_TRANSITION"

    def __init__(self, from_state: str | None, to_state: str, detail: str = "") -> None:
        message = f"{from_state} -> {to_state} {detail}".strip()
        super().__init__(message, from_state=from_state, to_state=to_state)
        self.from_state = from_state
        self.to_state = to_state


class BranchTampered(ContextProofError):
    code = "BRANCH_TAMPERED"

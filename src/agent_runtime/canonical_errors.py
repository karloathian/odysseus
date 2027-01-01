"""Public diagnostics shared by canonical admission and execution."""


class RunValidationError(ValueError):
    """A client-safe validation diagnostic. Never include request or stored values."""


class ContextWindowTooSmallForToolsError(RunValidationError):
    """Raised when a model's known context window cannot fit tool schemas and messages."""

    error_code = "context_window_too_small_for_tools"
    status_code = 400
    fallback_eligible = True

    def __init__(
        self,
        model: str,
        context_length: int,
        tool_schema_tokens: int,
        available_for_messages: int,
    ) -> None:
        self.model = str(model or "unknown")
        self.context_length = int(context_length)
        self.tool_schema_tokens = int(tool_schema_tokens)
        self.available_for_messages = int(available_for_messages)
        super().__init__(
            f"Model '{self.model}' context window ({self.context_length} tokens) is too small "
            f"for the estimated tool schemas ({self.tool_schema_tokens} tokens); "
            f"only {self.available_for_messages} tokens remain for messages. "
            "Disable unused tools, increase num_ctx, or switch to a model with a larger context window."
        )

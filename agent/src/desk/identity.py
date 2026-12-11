"""Inherit the original user's identity locks in independent Desk turns."""

from pathlib import Path

from src.agent.runtime import AgentRuntime
from src.config.accessor import get_env_config
from src.product.identity.ledger import IdentityLedger, agent_authored_request


def _run_identity(directory: Path, request: str) -> dict | None:
    if not request:
        return None
    return IdentityLedger(
        run_dir=directory, user_message=request,
        contextual_identity_constraints=get_env_config().agent_tuning.vibe_contextual_identity_constraints,
    ).export_state()


class _DeskRuntime(AgentRuntime):
    def __init__(self, *, run_identity: dict | None, **kwargs):
        super().__init__(**kwargs)
        self._run_identity = run_identity

    def _prepare_turn(self, user_message, history, session_id):
        # Keep the actual assignment in the thread and in the resolver context.
        # It may contain model-written text and must never add implicit locks.
        with agent_authored_request():
            state = super()._prepare_turn(user_message, history, session_id)
            if not isinstance(state, dict) and self._run_identity is not None:
                self.tool_env.identity = IdentityLedger(
                    run_dir=state.run_dir, user_message=user_message, restored_state=self._run_identity,
                    contextual_identity_constraints=get_env_config().agent_tuning.vibe_contextual_identity_constraints,
                    seed_prompt_symbols=False,
                )
                self._conversation.sync_state(self.tool_env)
        return state

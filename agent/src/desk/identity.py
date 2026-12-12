"""Inherit the original user's identity locks in independent Desk turns."""

from pathlib import Path

from src.agent.runtime import AgentRuntime
from src.config.accessor import get_env_config
from src.product.identity.ledger import IdentityLedger, agent_authored_request
from src.product.identity.normalize import _query_key


def _run_identity(directory: Path, request: str, *, restored_state: dict | None = None) -> dict | None:
    if not request and restored_state is None:
        return None
    return IdentityLedger(
        run_dir=directory, user_message=request, restored_state=restored_state,
        seed_prompt_symbols=restored_state is None,
        contextual_identity_constraints=get_env_config().agent_tuning.vibe_contextual_identity_constraints,
    ).export_state()


def _freeze_run_identity(directory: Path, request: str, host: dict | None) -> tuple[dict | None, list[str]]:
    direct = _run_identity(directory, request)
    if host is None or direct is None:
        return host if host is not None else direct, []

    # Direct input seeds canonical symbols, while the host can also store a
    # resolution under the query that produced it.
    host_keys = {record["key"] for record in host["records"]}
    host_instruments = {
        _query_key(value) for record in host["records"] for value in (record["query"], record.get("symbol"))
    }
    records = list(host["records"])
    conflicts = []
    for record in direct["records"]:
        if record["key"] in host_keys or _query_key(record["symbol"]) in host_instruments:
            conflicts.append(record["key"])
        else:
            records.append(record)
    return {
        **host,
        "identity_required": host["identity_required"] or direct["identity_required"],
        "records": records,
    }, conflicts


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

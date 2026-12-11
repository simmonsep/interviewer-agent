"""Persist the final decision between the model loop and the fenced SQL write."""

from collections.abc import Awaitable, Callable
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from interview_agent.billing.ledger import BillingUnavailable
from interview_agent.career.repository import digest

from .contracts import Decision


class State(TypedDict, total=False):
    fingerprint: str
    candidate: dict
    origin: str


async def decide(saver, repo, claim, scope, origin: str,
                 run_model: Callable[[], Awaitable[Decision]]):
    async def evaluate(_state: State):
        result = await run_model()
        return {'candidate': result.model_dump(mode='json'), 'origin': origin}

    graph = StateGraph(State)
    graph.add_node('evaluate', evaluate)
    graph.add_edge(START, 'evaluate')
    graph.add_edge('evaluate', END)
    compiled = graph.compile(checkpointer=saver)
    thread_id = f'interview:{claim.message.operation_id}:{claim.session_version}'
    config = {'configurable': {'thread_id': thread_id}}
    fingerprint = digest({'user': claim.user_id, 'scope': scope})
    snapshot = (await compiled.aget_state(config)).values
    if snapshot and snapshot.get('fingerprint') != fingerprint:
        raise BillingUnavailable('model_context_changed')
    if claim.attempt > 1:
        await repo.check_decision_recovery(claim, has_candidate='candidate' in snapshot)
    if 'candidate' in snapshot:
        return snapshot['candidate'], snapshot['origin'], True

    # Do not resume an incomplete model node. A new invocation is allowed only
    # when recovery admission found no request from the abandoned attempt.
    result = await compiled.ainvoke({'fingerprint': fingerprint}, config, durability='sync')
    return result['candidate'], result['origin'], False

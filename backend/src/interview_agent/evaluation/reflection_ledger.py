"""A GEPA reflection language model that spends through the project's ledger.

Every reflection call goes through the same ``BudgetedTransport`` the interview
uses, so it reserves a ``model_http_calls`` row on the given authorization,
settles it from the reported usage, and turns an unknown usage into an UNKNOWN
row plus a paused authorization. The only difference from an interview call is
that there is no stored interview operation to validate
(``BillingLedger.reserve(require_operation=False)``), so the authorization, the
HTTP count and the money fuses remain the whole gate.

No credential is printed and none is stored here: the caller passes the key.
"""
import asyncio
import json
from typing import Literal

import httpx
from pydantic import BaseModel

from interview_agent.billing.ledger import BillingLedger
from interview_agent.contracts.operations import QueueMessage
from interview_agent.runtime.deepseek import BudgetedTransport
from interview_agent.storage.operations import Claim

PILOT = 'gepa-pilot-v1'


class ReflectionContext(BaseModel):
    """The reserve-time context of one reflection call (hashed like any other)."""
    operation_id: str
    kind: Literal['gepa_reflection'] = 'gepa_reflection'
    pilot: str = PILOT


class ReflectionLedger(BillingLedger):
    """The interview ledger's fuses without an interview operation to validate."""

    async def reserve(self, claim, context, payload_hash, payload_bytes, **kwargs):
        return await super().reserve(claim, context, payload_hash, payload_bytes,
                                     require_operation=False)


class LedgeredReflection:
    """Callable ``reflection_lm`` for ``gepa.optimize``."""

    def __init__(self, pool, policy, authorization_id, key, *, operation_id: str, inner=None):
        self.pool, self.policy = pool, policy
        self.authorization_id, self.key = authorization_id, key
        self.operation_id = operation_id
        self.calls = 0
        # Test seam: a MockTransport replaces the real HTTP transport.
        self.inner = inner

    def __call__(self, prompt):
        # gepa calls the reflection synchronously; a fresh loop is therefore safe.
        return asyncio.run(self._acall(prompt), loop_factory=asyncio.SelectorEventLoop)

    async def _acall(self, prompt):
        # The callable may run in its own event loop (gepa calls it synchronously), so a
        # pool created elsewhere cannot be reused: a conninfo string opens one here.
        if isinstance(self.pool, str):
            from psycopg.rows import dict_row
            from psycopg_pool import AsyncConnectionPool
            pool = AsyncConnectionPool(self.pool, open=False, kwargs={'row_factory': dict_row})
            await pool.open(wait=True)
            try:
                return await self._run(prompt, pool)
            finally:
                await pool.close()
        return await self._run(prompt, self.pool)

    async def _run(self, prompt, pool):
        ledger = ReflectionLedger(pool, self.policy, self.authorization_id)
        claim = Claim(message=QueueMessage(operation_id=self.operation_id,
                                           job_id=self.operation_id, resource_version=1),
                      user_id=self.operation_id, resource_id=self.operation_id,
                      attempt=1, fencing_token=1, focus='reflection')
        context = ReflectionContext(operation_id=self.operation_id)
        transport = BudgetedTransport(self.inner or httpx.AsyncHTTPTransport(), ledger, claim, context)
        body = {'model': self.policy.model,
                'messages': [{'role': 'user', 'content': prompt if isinstance(prompt, str)
                              else json.dumps(prompt, ensure_ascii=False)}],
                'thinking': {'type': 'disabled'}, 'stream': False,
                'max_tokens': self.policy.max_output_tokens}
        async with httpx.AsyncClient(transport=transport,
                                     timeout=self.policy.timeout_seconds) as client:
            response = await client.post(self.policy.endpoint, json=body,
                                         headers={'Authorization': f'Bearer {self.key}'})
        self.calls += 1
        data = response.json()
        return data['choices'][0]['message']['content']

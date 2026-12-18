import argparse
import asyncio
from pathlib import Path
from uuid import uuid4
import httpx
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from interview_agent.api.__main__ import selector_loop
from interview_agent import observability
from interview_agent.worker.config import WorkerSettings
from interview_agent.worker.queue import QueueTransport,OutboxDispatcher,TaskWorker
from interview_agent.billing.config import DEFAULT_OPERATION_ATTEMPTS, load_key, read_model_settings
from interview_agent.billing.ledger import BillingUnavailable
from interview_agent.runtime.deepseek import BudgetedTransport,DeepSeekProvider
from .agent import interview,ScriptedInterviewer,InterviewFailure,system_prompt_for
from .decision_checkpoint import decide
from .repository import InterviewRepository
from .billing import InterviewPolicy,InterviewLedger,AUTHORIZATION_ID,default_interview_policy


def worker_for(repo,queue,*,provider='disabled',policy=None,authorization=AUTHORIZATION_ID,credentials=None,
               inner_factory=None,tracer=None,saver_factory=None):
    tracer=tracer if tracer is not None else observability.current()
    async def evaluate(claim, scope, lost):
        model=None
        prefill_scope = scope['policy'].get('profile') == 'full'
        max_rounds = DEFAULT_OPERATION_ATTEMPTS
        try:
            if provider=='scripted':model=ScriptedInterviewer(scope,lambda:repo.admit_scripted(claim),prefill_scope=prefill_scope)
            elif provider=='live':
                if policy is None:
                    effective=default_interview_policy()
                else:effective=policy
                max_rounds = effective.max_operation_attempts
                try:
                    if credentials=='vault':
                        # The desktop stores the key in Windows Credential Manager; no
                        # plaintext credential file is created for the frozen app.
                        from pydantic import SecretStr
                        from interview_agent.desktop import key_vault
                        raw=key_vault.load()
                        if not raw:raise ValueError('model_credentials_unavailable')
                        key=SecretStr(raw)
                    else:key=load_key(credentials)
                except (ValueError,TypeError):raise BillingUnavailable('model_credentials_unavailable') from None
                inner = inner_factory() if inner_factory else httpx.AsyncHTTPTransport(retries=0)
                ledger = InterviewLedger(repo.pool, effective, authorization)
                transport = BudgetedTransport(inner, ledger, claim, scope, tracer=tracer)
                prompt = system_prompt_for(scope, prefill_scope=prefill_scope, max_rounds=max_rounds)
                model = DeepSeekProvider(key.get_secret_value(), transport, system_prompt=prompt, tracer=tracer)
            else:raise BillingUnavailable('model_not_enabled')
            return await interview(scope,model,lost,tracer=tracer,prefill_scope=prefill_scope,max_rounds=max_rounds)
        finally:
            if model is not None and hasattr(model,'aclose'):await model.aclose()

    async def prepare(claim,lost):
        if await repo.cached(claim) is not None:return
        scope=await repo.context(claim)
        origin = 'real_model' if provider == 'live' else 'scripted_protocol'

        async def run_model():
            return await evaluate(claim, scope, lost)

        try:
            if saver_factory is not None and scope.get('answer'):
                async with saver_factory() as saver:
                    result, origin, recovered = await decide(saver, repo, claim, scope, origin, run_model)
                if recovered:
                    tracer.record('interview.decision_checkpoint_reused', stage='worker')
            else:
                result = await run_model()
            if not lost.is_set():await repo.save(claim,result,origin)
        except BillingUnavailable as error:
            await repo.fail_assessment(claim, waiting=error.code != 'model_payload_rejected', code=error.code)
        except InterviewFailure as error:await repo.fail_assessment(claim,code=error.code,diagnostic=error.diagnostic)
    return TaskWorker(repo,queue,f'interview-{uuid4().hex}',prepare=prepare,tracer=tracer)


async def run(args):
    settings=WorkerSettings.load(args.config)
    # F07Z-62: the desktop product runs the test database, so live is no longer restricted
    # to `development`. What gates spending is the explicit authorization with a cap plus the
    # user's own key, not the database name.
    if args.provider=='live' and args.credentials is None:raise ValueError('live_requires_credentials')
    pool=AsyncConnectionPool(settings.database.conninfo(),open=False,kwargs={'row_factory':dict_row});redis=settings.redis.connect()
    observability.configure('interview-worker',mode=settings.mode)
    observability.current().record('worker.started',stage='worker',provider=args.provider)
    try:
        await pool.open(wait=True)
        from .memory_store import MemoryProjector
        repo=InterviewRepository(pool,projector=MemoryProjector(settings.database))
        queue=QueueTransport(redis,settings.stream+':interviews')
        if args.provider=='live':
            policy=InterviewPolicy.load(args.policy) if args.policy else default_interview_policy()
        else:policy=None
        if policy is not None and args.model_config is not None:
            policy=policy.with_model_settings(read_model_settings(args.model_config))
        from interview_agent.interview_prep import checkpointer
        worker=worker_for(repo,queue,provider=args.provider,policy=policy,authorization=args.authorization,
                          credentials=args.credentials,saver_factory=lambda: checkpointer.saver(settings.database))
        dispatcher=OutboxDispatcher(repo,queue)
        while True:
            await dispatcher.dispatch()
            received=await worker.once()
            if args.once:return
            if not received:
                await asyncio.sleep(.5)
    finally:await redis.aclose();await pool.close()


def main():
    parser=argparse.ArgumentParser(description='Whole-session interview/coaching Worker; disabled by default.')
    parser.add_argument('--config',type=Path,required=True);parser.add_argument('--provider',choices=['disabled','scripted','live'],default='disabled')
    parser.add_argument('--policy', type=Path, help='explicit policy JSON; defaults to the shared live interview policy')
    parser.add_argument('--authorization',default=AUTHORIZATION_ID)
    parser.add_argument('--credentials', help="'vault' or a key file path")
    parser.add_argument('--model-config',type=Path);parser.add_argument('--once',action='store_true')
    try:asyncio.run(run(parser.parse_args()),loop_factory=selector_loop)
    except KeyboardInterrupt:pass


if __name__=='__main__':
    main()

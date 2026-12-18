import asyncio
from copy import deepcopy
from uuid import uuid4
import pytest
from interview_agent.interviews.catalog import pack,topic
from interview_agent.interviews.contracts import Decision,validate_decision,question_payload,CreateInterview,adaptive_fallback_reason
from interview_agent.interviews.agent import interview,ScriptedInterviewer,InterviewFailure
from interview_agent.interviews.followups import ADAPTIVE_VERSION,EXPERIMENTAL_ADAPTIVE_VERSION,LEGACY_ADAPTIVE_VERSION
from interview_agent.interviews.generated_questions import question_topics
from interview_agent.runtime.types import AssistantResponse,ToolCall


def scope(mode='interview',answer=None):
    s={'policy':{'role':'java-backend','mode':mode,'version':'ja05-policy-v1','max_questions':3},'pack':pack('java-backend'),
       'target':{'kind':'direction','direction':'Java'},'facts':[],'prior_observations':[],'question_history':[],'current_question':None,'answer':None,'assisted_topics':[]}
    if answer is not None:
        q={'id':str(uuid4()),'topic_id':'java-concurrency','question_id':'java-concurrency-base','kind':'base','text':s['pack']['topics']['java-concurrency']['base'],'assisted':False,'fact_id':None}
        s.update(current_question=q,question_history=[q],answer={'id':str(uuid4()),'text':answer,'assisted':False})
    return s


def scripted(s):
    async def admit():pass
    return asyncio.run(interview(s,ScriptedInterviewer(s,admit),asyncio.Event()))


def observation(s):
    ref=topic(s,s['current_question']['topic_id'])['references'][0]
    return {'answer_id':s['answer']['id'],'label':'needs_probe','summary':'待通过情景追问核验。','answer_quote':s['answer']['text'],'evidence_id':ref['id'],'evidence_quote':ref['text'][:100]}


@pytest.mark.parametrize('role',['java-backend','ai-application'])
def test_role_packs_are_distinct_versioned_authored_and_not_scored(role):
    p=pack(role);assert len(p['topics'])==4 and len(p['sha256'])==64 and p['review']=='source_checked_draft' and p['semantic_scoring_eligible'] is False
    assert all(t['url'].startswith('https://') and all(t[k] for k in ('base','probe','retest','reference')) for t in p['topics'].values())
    assert ('java-concurrency' in p['topics'])==(role=='java-backend')


def test_no_material_first_question_and_actual_graph_sequence():
    s=scope();d=scripted(s);assert d.action=='ask_question' and d.question_id=='java-concurrency-base'
    assert [x['tool'] for x in d.tool_log]==['read_interview_scope','read_topics','submit_interview_action']
    assert question_payload(s,d)['assisted'] is False


def test_different_answer_evidence_selects_followup_or_next_topic():
    weak=scope(answer='只加volatile，我不清楚复合操作。');strong=scope(answer='count++是读改写，volatile只处理可见性，整体需要同步或原子类。')
    a=scripted(weak);b=scripted(strong)
    assert a.question_id=='java-concurrency-probe' and b.topic_id=='sql-isolation'
    assert a.observation.answer_quote==weak['answer']['text'] and b.observation.answer_quote==strong['answer']['text']


@pytest.mark.parametrize('response', ['我在项目里用过。', '不太了解。', None])
def test_bonus_familiarity_stays_on_the_graph_and_cannot_be_bypassed(response):
    from interview_agent.interviews.familiarity import VERSION
    from interview_agent.interviews.jd_coverage import project

    s = scope()
    s['policy'].update(profile='full', max_questions=5, bonus_familiarity=VERSION)
    s['jd_coverage'] = [{'id':'r1', 'quote':'有 Redis 经验优先', 'importance':'optional',
                         'candidates':{'redis-lock':'role_pack'}}]
    s['pack']['topic_order'] = ['redis-lock', *[key for key in s['pack']['topic_order'] if key!='redis-lock']]
    deep = {'action':'ask_question','topic_id':'redis-lock','question_id':'redis-lock-base'}
    with pytest.raises(ValueError, match='question_not_in_pack'):
        validate_decision(s, deep)
    check = {'id':str(uuid4()), **question_payload(s, scripted(s))}
    assert check['kind'] == 'familiarity'
    assert project(s['jd_coverage'], [check])[0]['asked_count'] == 0
    s.update(current_question=check, question_history=[check], answer=None if response is None else {
        'id':str(uuid4()), 'question_id':check['id'], 'text':response, 'assisted':False,
    })
    decision = scripted(s)
    assert decision.observation is None
    if response == '我在项目里用过。':
        assert decision.question_id == deep['question_id']
        assert question_payload(s, decision)['parent_question_id'] == check['id']
    else:
        with pytest.raises(ValueError, match='question_not_in_pack'):
            validate_decision(s, deep)
        assert decision.topic_id != check['topic_id']


@pytest.mark.parametrize('condition', [
    'valid', 'foreign_answer', 'false_quote', 'duplicate', 'registered', 'old_session', 'echo', 'legacy_echo',
    'strict_scope', 'closing', 'missing_project_coverage', 'malformed', 'stale_parent',
])
def test_adaptive_followup_anchors_to_latest_answer_or_uses_registered_fallback(condition):
    answer_text='我用两个线程同时读同一个旧值来复现问题。'
    s=scope(answer=answer_text)
    s['policy'].update(profile='full',adaptive_followup_version=ADAPTIVE_VERSION)
    s['answer']['question_id']=s['current_question']['id']
    fallback={'topic_id':'sql-isolation','question_id':'sql-isolation-base'}
    proposal={'answer_id':s['answer']['id'],'answer_quote':'同时读同一个旧值',
              'question':'怎样保证测试里两个线程确实先读到同一个值？'}
    if condition=='foreign_answer':proposal['answer_id']=str(uuid4())
    if condition=='false_quote':proposal['answer_quote']='我的生产环境发生了严重故障'
    if condition=='duplicate':s['current_question']['text']=proposal['question'].replace('？','?')
    if condition=='registered':s['pack']['topics']['java-concurrency']['probe']=proposal['question']
    if condition=='old_session':s['policy'].pop('adaptive_followup_version')
    if condition in ('echo','legacy_echo'):
        s['current_question']['text']='如果两个线程同时读同一个旧值，会怎样？'
        if condition=='legacy_echo':s['policy']['adaptive_followup_version']=LEGACY_ADAPTIVE_VERSION
    if condition=='strict_scope':s['experience_selection']={'scope':'only'}
    if condition=='closing':s['remaining_seconds']=180
    if condition=='malformed':proposal.pop('answer_id')
    if condition=='stale_parent':s['answer']['question_id']=str(uuid4())
    if condition=='missing_project_coverage':
        s['policy'].update(max_questions=2,coverage={'version':'project-technical-v1'})
        fact={'id':str(uuid4()),'quote':'我负责并发测试。'}
        s['facts']=[fact]
        fallback={'topic_id':'project','question_id':'project-contribution','fact_id':fact['id']}
    result=validate_decision(s,{'action':'ask_question',**fallback,'observation':observation(s),
                                'adaptive_followup':proposal})
    if condition in ('valid','legacy_echo'):
        payload=question_payload(s,result)
        assert payload['source']=='answer_followup' and payload['has_reference'] is False
        assert payload['parent_question_id']==s['current_question']['id']
        assert payload['topic_id']=='java-concurrency' and proposal['answer_quote'] in payload['text']
        recovered=validate_decision(s,result.model_dump(mode='json'))
        assert recovered.question_id==result.question_id and recovered.adaptive_followup is not None
    else:
        assert result.adaptive_followup is None and result.question_id==fallback['question_id']


def test_tool_trace_records_bounded_adaptive_fallback_reason():
    s = scope(answer='我用两个线程同时读同一个旧值来复现问题。')
    s['policy'].update(profile='full', adaptive_followup_version=ADAPTIVE_VERSION)
    s['answer']['question_id'] = s['current_question']['id']

    class Proposer:
        n = 0

        async def complete(self, messages, specs):
            self.n += 1
            choice = ScriptedInterviewer(s, None).decision.model_dump(exclude={'tool_log'})
            if self.n == 1:
                return AssistantResponse(tool_calls=[
                    ToolCall(id='1', name='read_topics', arguments={'topic_ids': [choice['topic_id']]})
                ])
            choice['adaptive_followup'] = {
                'answer_id': s['answer']['id'],
                'answer_quote': '我的生产环境发生了严重故障',
                'question': '你如何验证两个线程确实先读到同一个旧值？',
            }
            return AssistantResponse(tool_calls=[
                ToolCall(id=str(self.n), name='submit_interview_action', arguments=choice)
            ])

    result = asyncio.run(interview(s, Proposer(), asyncio.Event(), prefill_scope=True))
    entry = result.tool_log[-1]
    assert entry['status'] == 'ok' and entry['adaptive_followup'] == 'fallback'
    assert entry['adaptive_reason'] == 'quote_not_verbatim'
    assert '两个线程' not in entry['adaptive_reason'] and '生产环境' not in entry['adaptive_reason']
    assert result.adaptive_followup is None


def test_the_stage_goal_shapes_the_interviewer_prompt():
    from interview_agent.interviews.agent import system_prompt_for

    s = scope(answer='我用 CountDownLatch 在写入前阻塞两个线程。')
    assert '阶段目标' not in system_prompt_for(s)
    s['stage'] = {'stage_key': 'hr', 'assessment_type': 'hr', 'stage_goal': '动机与到岗'}
    prompt = system_prompt_for(s)
    assert '阶段目标' in prompt and 'HR 面' in prompt
    assert '不做技术测验' in prompt and '动机与到岗' in prompt
    s['stage'] = {'stage_key': 'tech-2', 'assessment_type': 'technical_depth'}
    assert '二面' in system_prompt_for(s)


def test_an_unresolved_prior_gap_is_stated_as_a_follow_up_priority():
    from interview_agent.interviews.agent import system_prompt_for

    s = scope(answer='不知道，只加volatile。')
    assert 'prior_observations 里有未解决的缺口' not in system_prompt_for(s)
    s['prior_observations'] = [{'topic_id': 'java-concurrency', 'label': 'needs_probe'}]
    prompt = system_prompt_for(s)
    assert 'prior_observations 里有未解决的缺口' in prompt
    assert '优先在原主题追问' in prompt
    s['prior_observations'] = [{'topic_id': 'java-concurrency', 'label': 'supported_in_this_answer'}]
    assert 'prior_observations 里有未解决的缺口' not in system_prompt_for(s)


def test_followup_comparison_points_to_an_unasked_probe_and_preserves_legacy_view():
    from interview_agent.interviews.agent import system_prompt_for
    from interview_agent.interviews.context import current_topic_view

    s=scope(answer='我用 CountDownLatch 在写入前阻塞两个线程。')
    s['answer']['question_id']=s['current_question']['id']
    s['policy'].update(profile='full',adaptive_followup_version=ADAPTIVE_VERSION)
    expected={'answer_id':s['answer']['id'],'registered_probe_id':'java-concurrency-probe'}
    assert current_topic_view(s)['followup_comparison']==expected
    assert 'current_topic.followup_comparison' in system_prompt_for(s)
    s['question_history'].append({**s['current_question'],'question_id':'java-concurrency-probe'})
    assert current_topic_view(s)['followup_comparison']=={**expected,'registered_probe_id':None}
    s['policy']['adaptive_followup_version']=LEGACY_ADAPTIVE_VERSION
    assert 'followup_comparison' not in current_topic_view(s)
    assert 'current_topic.followup_comparison' not in system_prompt_for(s)


def test_experimental_followup_guidance_preserves_registered_and_adaptive_choices():
    from interview_agent.interviews.agent import system_prompt_for
    from interview_agent.interviews.context import current_topic_view

    s = scope(answer='我用两个线程同时读同一个旧值来复现问题。')
    s['answer']['question_id'] = s['current_question']['id']
    s['policy'].update(profile='full', adaptive_followup_version=ADAPTIVE_VERSION)
    v2_view = current_topic_view(s)
    v3_cue = '问同一个主题不等于承接原答'
    assert v3_cue not in system_prompt_for(s)
    s['policy']['adaptive_followup_version'] = EXPERIMENTAL_ADAPTIVE_VERSION
    assert current_topic_view(s) == v2_view
    assert v3_cue in system_prompt_for(s)

    registered = {'action': 'ask_question', 'topic_id': 'java-concurrency',
                  'question_id': 'java-concurrency-probe', 'observation': observation(s)}
    proposal = {'answer_id': s['answer']['id'], 'answer_quote': '同时读同一个旧值',
                'question': '怎样保证测试里两个线程确实先读到同一个值？'}
    decision = validate_decision(s, {**registered, 'adaptive_followup': proposal})
    assert question_payload(s, decision)['source'] == 'answer_followup'
    fallback = validate_decision(s, {**registered, 'adaptive_followup': {
        **proposal, 'answer_quote': '两个线程依序完成写入',
    }})
    assert fallback.question_id == registered['question_id']

    s['answer']['text'] = '我考虑过并发，要防止两个操作一起写。'
    decision = validate_decision(s, {**registered, 'observation': observation(s)})
    assert decision.question_id == registered['question_id']
    assert validate_decision(s, {**registered, 'observation': observation(s),
                                'topic_id': 'sql-isolation', 'question_id': 'sql-isolation-base'}).topic_id == 'sql-isolation'


def test_adaptive_fallback_reason_is_bounded_and_never_echoes_text():
    s = scope(answer='我用两个线程同时读同一个旧值来复现问题。')
    s['policy'].update(profile='full', adaptive_followup_version=ADAPTIVE_VERSION)
    s['answer']['question_id'] = s['current_question']['id']
    fallback = {'topic_id': 'sql-isolation', 'question_id': 'sql-isolation-base'}
    base = {'action': 'ask_question', **fallback, 'observation': observation(s)}
    valid = {'answer_id': s['answer']['id'], 'answer_quote': '同时读同一个旧值',
             'question': '怎样保证测试里两个线程确实先读到同一个值？'}

    accepted = validate_decision(s, {**base, 'adaptive_followup': valid})
    assert accepted.adaptive_followup is not None
    assert adaptive_fallback_reason(s, valid, accepted) is None

    paraphrase = {**valid, 'answer_quote': '我的生产环境发生了严重故障'}
    fallback_decision = validate_decision(s, {**base, 'adaptive_followup': paraphrase})
    assert fallback_decision.adaptive_followup is None
    reason = adaptive_fallback_reason(s, paraphrase, fallback_decision)
    assert reason == 'quote_not_verbatim'
    assert '两个线程' not in reason and '生产环境' not in reason

    s['pack']['topics']['java-concurrency']['retest'] = '限流器只给计数加volatile为什么仍可能超限？'
    registered = {**valid, 'question': s['pack']['topics']['java-concurrency']['retest']}
    fallback_decision = validate_decision(s, {**base, 'adaptive_followup': registered})
    assert adaptive_fallback_reason(s, registered, fallback_decision) == 'registered_duplicate'

    malformed = {key: value for key, value in valid.items() if key != 'answer_id'}
    fallback_decision = validate_decision(s, {**base, 'adaptive_followup': malformed})
    assert adaptive_fallback_reason(s, malformed, fallback_decision) == 'schema_answer_id'

    two_marks = {**valid, 'question': '旧值会先变吗？还是继续读旧值？'}
    fallback_decision = validate_decision(s, {**base, 'adaptive_followup': two_marks})
    assert adaptive_fallback_reason(s, two_marks, fallback_decision) == 'question_not_single'


def test_project_comparison_only_lists_unused_directions_for_the_same_fact():
    from interview_agent.interviews.context import current_topic_view

    s=scope(answer='我写了一套并发测试。')
    fact={'id':str(uuid4()),'quote':'我负责订单服务并发测试。'}
    other={'id':str(uuid4()),'quote':'我审查了其他模块。'}
    s['facts']=[fact,other]
    current=s['current_question']
    current.update(topic_id='project',question_id='project-contribution',
                   fact_id=fact['id'],project_focus='contribution')
    s['question_history'].insert(0,{**current,'id':str(uuid4()),'fact_id':other['id'],'project_focus':'failure'})
    s['answer']['question_id']=current['id']
    s['policy'].update(profile='full',adaptive_followup_version=ADAPTIVE_VERSION)
    prepared=current_topic_view(s)
    assert [ref['id'] for ref in prepared['references']]==[fact['id']]
    assert prepared['followup_comparison']=={
        'answer_id':s['answer']['id'],'registered_probe_id':None,
        'available_project_focuses':['verification','failure','tradeoff'],
    }


def test_coaching_records_explanation_and_new_retest_with_assistance():
    s=scope('coaching','不知道，只有volatile。');d=scripted(s);q=question_payload(s,d)
    assert d.action=='teach_and_retest' and q['kind']=='retest' and q['assisted'] and q['parent_question_id']==s['current_question']['id']
    assert q['text']!=s['current_question']['text'] and d.explanation
    s['policy']['mode']='interview'
    with pytest.raises(ValueError,match='coaching_policy_violation'):validate_decision(s,d)


@pytest.mark.parametrize('field,value',[('answer_quote','不存在的回答'),('answer_id',str(uuid4())),('evidence_id','foreign'),('evidence_quote','凭空补造的标准答案')])
def test_observations_require_current_answer_and_registered_reference(field,value):
    s=scope(answer='我不清楚。');o=observation(s);o[field]=value
    d={'action':'ask_question','topic_id':'java-concurrency','question_id':'java-concurrency-probe','observation':o}
    with pytest.raises(ValueError):validate_decision(s,d)


def test_question_cap_requires_finish_and_finish_retains_evidence():
    s=scope(answer='需要原子更新。');s['policy']['max_questions']=1;d=scripted(s)
    assert d.action=='finish' and d.observation.answer_id==s['answer']['id']
    with pytest.raises(ValueError,match='question_limit_finish_required'):validate_decision(s,{'action':'ask_question','topic_id':'sql-isolation','question_id':'sql-isolation-base','observation':observation(s)})


def test_repeat_question_and_cross_topic_probe_are_rejected():
    s=scope(answer='未确定。')
    for qid,tid in [('java-concurrency-base','java-concurrency'),('sql-isolation-probe','sql-isolation')]:
        with pytest.raises(ValueError):validate_decision(s,{'action':'ask_question','topic_id':tid,'question_id':qid,'observation':observation(s)})


def test_project_question_uses_only_confirmed_fact_and_separates_team_contribution():
    s=scope();fid=str(uuid4());s['facts']=[{'id':fid,'quote':'我参与了团队的Redis通知模块。','verification':'user_confirmed_not_external_verified'}]
    d=scripted(s);q=question_payload(s,d)
    assert d.topic_id=='project' and d.fact_id==fid and s['facts'][0]['quote'] in q['text'] and '区分' in q['text']
    invalid=d.model_dump();invalid['fact_id']=str(uuid4())
    with pytest.raises(ValueError):validate_decision(s,invalid)


def test_assisted_topic_stays_marked_after_explanation():
    s=scope(answer='这是一次回答。');s['assisted_topics']=['java-concurrency']
    d=Decision(action='ask_question',topic_id='java-concurrency',question_id='java-concurrency-probe',observation=observation(s))
    assert question_payload(s,validate_decision(s,d))['assisted']


def test_model_must_read_actual_topic_before_submission_and_can_repair():
    s=scope();d=Decision(action='ask_question',topic_id='java-concurrency',question_id='java-concurrency-base')
    class Repair:
        n=0
        async def complete(self,messages,tools):
            self.n+=1
            name,args=[('read_interview_scope',{}),('submit_interview_action',d.model_dump()),('read_topics',{'topic_ids':['java-concurrency']}),('submit_interview_action',d.model_dump())][self.n-1]
            return AssistantResponse(tool_calls=[ToolCall(id=str(self.n),name=name,arguments=args)])
    value=asyncio.run(interview(s,Repair(),asyncio.Event()));assert value.tool_log[1]['status']=='error' and value.action=='ask_question'


def test_invalid_tools_are_bounded_and_diagnostics_do_not_store_arguments():
    class Invalid:
        n=0
        async def complete(self,messages,tools):
            self.n+=1;return AssistantResponse(tool_calls=[ToolCall(id=str(self.n),name='shell',arguments={'secret':'never-store-this'})])
    p=Invalid()
    with pytest.raises(InterviewFailure,match='interview_model_limit') as caught:asyncio.run(interview(scope(),p,asyncio.Event()))
    assert p.n==5 and 'never-store-this' not in str(caught.value.diagnostic)


def test_generated_question_with_no_answer_key_needs_no_model_citation():
    s=scope(answer='我会从任务状态和外部写入记录核对执行结果。')
    generated=question_topics([{'title':'执行核对','question':'如何验证工具确实完成了任务？',
                               'probe':'调用结果是超时时如何处理？','target_quote':'工具执行',
                               'kind':'scenario','difficulty':'intermediate'}],'jd')
    tid,item=next(iter(generated.items()))
    s['pack']['topics'].update(generated)
    s['pack']['topic_order'].insert(0,tid)
    q=s['current_question']
    q.update(topic_id=tid,question_id=tid+'-probe',kind='probe',text=item['probe'])
    calls=[]

    class Model:
        async def complete(self,messages,tools):
            choices=[('read_topics',{'topic_ids':['sql-isolation']}),
                     ('submit_interview_action',{'action':'ask_question','topic_id':'sql-isolation',
                                                 'question_id':'sql-isolation-base'})]
            name,args=choices[len(calls)];calls.append(name)
            return AssistantResponse(tool_calls=[ToolCall(id=str(len(calls)),name=name,arguments=args)])

    result=asyncio.run(interview(s,Model(),asyncio.Event(),prefill_scope=True))
    assert len(calls)==2 and result.topic_id=='sql-isolation'
    assert result.observation.answer_id==s['answer']['id']
    assert result.observation.answer_quote==s['answer']['text']
    assert result.observation.evidence_id==tid+'-reference'
    assert result.observation.evidence_quote==item['base']
    assert result.observation.label=='inconclusive'
    assert validate_decision(s,result.model_dump()).observation==result.observation


def test_cancel_before_start_sends_no_model_request():
    class Never:
        async def complete(self,*args):pytest.fail('cancelled before HTTP')
    event=asyncio.Event();event.set()
    with pytest.raises(InterviewFailure,match='interview_cancelled'):asyncio.run(interview(scope(),Never(),event))


@pytest.mark.parametrize('body',[{'mode':'written'},{'max_questions':13},{'duration_seconds':1},{'role':'random'}])
def test_policy_boundaries(body):
    with pytest.raises(ValueError):CreateInterview.model_validate({'expected_version':1,'role':'java-backend',**body})


def test_read_topics_receipt_trim_saves_bytes_in_the_real_sdk_request(project_root):
    """F07Z-193 Task 2B: the submission sample no longer repeats empty defaults."""
    import json
    import httpx
    from interview_agent.interviews.billing import InterviewPolicy
    from interview_agent.runtime.deepseek import BudgetedTransport, DeepSeekProvider
    from interview_agent.interviews.generated_questions import question_topics
    from interview_agent.interviews import agent as agent_module
    from interview_agent.interviews.agent import system_prompt_for
    from test_billing import reply

    topics = question_topics([
        {'title': 'SSE 断线重连与事件顺序', 'question': 'SSE 断线后怎样保证顺序？',
         'probe': '断线窗口内的事件怎样补齐？', 'target_quote': 'streaming protocols (SSE, webhooks)',
         'kind': 'scenario', 'difficulty': 'intermediate'},
        {'title': '工具参数与权限边界', 'question': '工具参数通过 Schema 后还要检查什么？',
         'probe': '格式合法但指向他人资源时怎样处理？', 'target_quote': 'tool-calling LLM systems',
         'kind': 'knowledge', 'difficulty': 'foundation'}], 'user_jd')
    identities = list(topics)
    s = {'policy': {'role': 'ai-application', 'mode': 'interview', 'version': 'v',
                    'max_questions': 3, 'minimum_questions': 2},
         'pack': {'topics': topics, 'topic_order': identities, 'version': 'v'},
         'facts': [], 'prior_observations': [], 'question_history': [],
         'current_question': None, 'answer': None, 'assisted_topics': [], 'target': {}}

    class Model:
        n = 0

        async def complete(self, messages, tools):
            self.n += 1
            name, args = [('read_interview_scope', {}),
                          ('read_topics', {'topic_ids': identities}),
                          ('submit_interview_action', {'action': 'ask_question',
                                                       'topic_id': identities[0],
                                                       'question_id': identities[0] + '-base'})][self.n - 1]
            return AssistantResponse(tool_calls=[ToolCall(id=str(self.n), name=name, arguments=args)])

    def run(legacy):
        sizes = []
        model = Model()
        original = agent_module.topic

        def legacy_topic(scope, identity):
            view = original(scope, identity)
            for question in view.get('questions', []):
                question.setdefault('submission', {}).update(
                    {'question_text': '', 'fact_id': None, 'explanation': '', 'summary': ''})
            return view

        class Ledger:
            policy = InterviewPolicy.load(project_root / 'configs/ja05-deepseek-flash.json')

            async def reserve(self, claim, context, payload_hash, payload_bytes):
                sizes.append(payload_bytes)
                return str(uuid4())

            async def settle(self, *args, **kwargs):
                return True

        async def scenario():
            async def handler(request):
                return httpx.Response(200, json=reply(await model.complete([], [])))

            provider = DeepSeekProvider('offline-not-real',
                                        BudgetedTransport(httpx.MockTransport(handler), Ledger(), None, s),
                                        system_prompt=system_prompt_for(s))
            if legacy:
                agent_module.topic = legacy_topic
            try:
                return await interview(s, provider, asyncio.Event()), sizes
            finally:
                agent_module.topic = original
                await provider.aclose()

        return asyncio.run(scenario())

    current, current_sizes = run(False)
    legacy, legacy_sizes = run(True)
    assert current.action == legacy.action == 'ask_question'
    assert len(current_sizes) == len(legacy_sizes) == 3
    # The third request carries the two-topic receipt; the trim must shrink exactly that one.
    assert current_sizes[2] < legacy_sizes[2]
    assert legacy_sizes[2] - current_sizes[2] >= 200
    assert max(current_sizes) <= 32768


def test_read_topics_receipt_keeps_one_copy_of_the_submission_note():
    """F07Z-193: repeated per-topic notes/policies move to the receipt top level."""
    import json
    from interview_agent.interviews.agent import topic_receipt
    from interview_agent.interviews.catalog import topic
    from interview_agent.interviews.generated_questions import question_topics
    topics = question_topics([
        {'title': 'SSE 断线重连', 'question': 'SSE 断线后怎样保证顺序？', 'probe': '断线窗口怎样补齐？',
         'target_quote': 'streaming protocols (SSE, webhooks)', 'kind': 'scenario',
         'difficulty': 'intermediate'},
        {'title': '工具参数与权限边界', 'question': '工具参数通过 Schema 后还要检查什么？',
         'probe': '格式合法但指向他人资源时怎样处理？', 'target_quote': 'tool-calling LLM systems',
         'kind': 'knowledge', 'difficulty': 'foundation'}], 'user_jd')
    identities = list(topics)
    scope = {'pack': {'topics': topics, 'topic_order': identities, 'version': 'v'}, 'facts': []}
    legacy = {'topics': [topic(scope, identity) for identity in identities]}
    receipt = topic_receipt(scope, identities)
    assert 'submission_note' in receipt and 'question_text_policy' in receipt
    assert all('submission_note' not in item and 'question_text_policy' not in item
               for item in receipt['topics'])
    # Every constraint is still present, just once.
    for item in legacy['topics']:
        assert item['submission_note'] in receipt['submission_note']
    assert len(json.dumps(receipt, ensure_ascii=False)) < len(json.dumps(legacy, ensure_ascii=False))


def test_supported_large_context_fits_actual_sdk_request_without_truncating_answer(project_root):
    import httpx,json
    from interview_agent.interviews.billing import InterviewPolicy
    from interview_agent.runtime.deepseek import BudgetedTransport,DeepSeekProvider
    from interview_agent.interviews.agent import system_prompt_for
    from test_billing import reply
    s=scope(answer='原回答'+('保留原始语句。'*180)[:1490]);s['policy']['max_questions']=6
    from interview_agent.skills.registry import as_dict,select
    s['skill']=as_dict(select('interview','interview'))
    s['question_history']=[{**s['current_question'],'id':str(uuid4()),'text':'历史题干。'*80,'question_id':f'question-{i}'} for i in range(6)]
    s['facts']=[{'id':str(uuid4()),'quote':'用户声明。'*60,'verification':'user_confirmed_not_external_verified'} for _ in range(6)]
    s['policy']['feedback_summary']={'version':'project-extractive-v1'}
    s['target']={'kind':'user_jd','text':'岗位说明。'*500}
    s['prior_observations']=[{'id':str(uuid4()),'summary':'历史观察。'*40,'answer_quote':'旧回答。'*75,'pack_version':'old-v1','origin':'prior_observation_to_retest'} for _ in range(12)]
    sizes=[];views=[]
    class Ledger:
        policy=InterviewPolicy.load(project_root/'configs/ja05-deepseek-flash.json')
        async def reserve(self,claim,context,payload_hash,payload_bytes):sizes.append(payload_bytes);return str(uuid4())
        async def settle(self,*args,**kwargs):return True
    async def scenario():
        async def noop():pass
        scripted_provider=ScriptedInterviewer(s,noop)
        async def handler(request):
            payload=json.loads(request.content)
            if len(sizes)==2:views.append(json.loads(payload['messages'][-1]['content']))
            value=await scripted_provider.complete([],[])
            return httpx.Response(200,json=reply(value))
        provider=DeepSeekProvider('offline-not-real',BudgetedTransport(httpx.MockTransport(handler),Ledger(),None,s),system_prompt=system_prompt_for(s))
        try:return await interview(s,provider,asyncio.Event())
        finally:await provider.aclose()
    result=asyncio.run(scenario())
    assert result.action=='finish' and len(sizes)==3 and max(sizes)<=32768
    assert views[0]['answer']['text']==s['answer']['text'] and views[0]['facts']==s['facts']
    assert views[0]['model_view_truncation'] and len(views[0]['prior_observations'])<=6

@pytest.mark.parametrize('outcome', ['success', 'required_too_large', 'unknown_usage'])
def test_interview_sdk_rebuilds_only_a_locally_rejected_body(project_root, outcome):
    import json
    import httpx
    from interview_agent.billing.ledger import BillingUnavailable
    from interview_agent.interviews.agent import system_prompt_for
    from interview_agent.interviews.billing import InterviewPolicy
    from interview_agent.runtime.deepseek import BudgetedTransport, DeepSeekProvider
    from test_billing import reply

    answer = ('我实现了去重。\nvalue = "订单\\\\记录"\n' * 100)[:1500]
    s = scope(answer=answer)
    s['policy']['max_questions'] = 1
    s['facts'] = [{'id': str(uuid4()), 'quote': '原始事实。'}]
    if outcome == 'required_too_large':
        s['facts'][0]['quote'] = '必须保留的精确证据' * 1800
    s['material_alignment'] = {'preview': ('冗余背景。"\n\\' * 1600)}
    measured, reserved, sent = [], [], []

    class Ledger:
        policy = InterviewPolicy.load(project_root / 'configs/ja05-deepseek-flash.json')

        async def reserve(self, claim, context, payload_hash, payload_bytes):
            reserved.append(payload_bytes)
            return str(uuid4())

        async def settle(self, *args, **kwargs):
            return outcome != 'unknown_usage' or len(sent) != 2

    class ObservedTransport(BudgetedTransport):
        async def handle_async_request(self, request):
            measured.append(len(await request.aread()))
            return await super().handle_async_request(request)

    async def scenario():
        decision = ScriptedInterviewer(s, None).decision
        actions = [
            ('read_interview_scope', {}),
            ('read_interview_scope', {}),
            ('read_topics', {'topic_ids': [s['current_question']['topic_id']]}),
            ('submit_interview_action', decision.model_dump()),
        ]

        def handler(request):
            name, arguments = actions[len(sent)]
            sent.append(json.loads(request.content))
            value = AssistantResponse(tool_calls=[
                ToolCall(id=f'probe-{len(sent)}', name=name, arguments=arguments)
            ])
            return httpx.Response(200, json=reply(value))

        transport = ObservedTransport(httpx.MockTransport(handler), Ledger(), None, s)
        provider = DeepSeekProvider('offline-not-real', transport, system_prompt=system_prompt_for(s))
        try:
            return await interview(s, provider, asyncio.Event())
        finally:
            await provider.aclose()

    if outcome == 'required_too_large':
        with pytest.raises(InterviewFailure, match='interview_context_too_large') as caught:
            asyncio.run(scenario())
        assert caught.value.diagnostic['request_bytes'] == measured[1]
        assert caught.value.diagnostic['limit_bytes'] == Ledger.policy.max_payload_bytes
        assert len(sent) == len(reserved) == 1
    elif outcome == 'unknown_usage':
        with pytest.raises(BillingUnavailable, match='model_usage_unknown'):
            asyncio.run(scenario())
        assert len(sent) == len(reserved) == 2
    else:
        assert asyncio.run(scenario()).action == 'finish'
        assert len(sent) == len(reserved) == 4

    assert len(measured) == len(sent) + 1
    assert measured[1] > Ledger.policy.max_payload_bytes
    assert reserved == [size for size in measured if size <= Ledger.policy.max_payload_bytes]
    if len(sent) >= 2:
        tool_result = json.loads(sent[1]['messages'][-1]['content'])
        assert tool_result['answer']['text'] == answer
        assert tool_result['facts'] == s['facts']
        assert tool_result['current_topic']['references'] == topic(s, s['current_question']['topic_id'])['references']
        assert tool_result['material_alignment'] is None
    if outcome == 'success':
        messages = sent[-1]['messages']
        results = {m['tool_call_id']: json.loads(m['content']) for m in messages if m['role'] == 'tool'}
        assert results['probe-2'] == {'same_result_as_tool_call_id': 'probe-1'}
        assert results['probe-3']['topics'][0]['references'] == tool_result['current_topic']['references']
        assert set(results) == {c['id'] for m in messages if m['role'] == 'assistant' for c in m['tool_calls']}

@pytest.mark.parametrize('kind,baseline_calls,prefilled_calls', [
    ('opening', 3, 2),
    ('probe', 3, 1),
    ('switch', 3, 2),
    ('finish', 3, 1),
])
def test_prefilled_scope_preserves_action_and_evidence_on_actual_sdk(project_root, kind, baseline_calls, prefilled_calls):
    import httpx
    import json
    from interview_agent.interviews.agent import system_prompt_for
    from interview_agent.interviews.billing import InterviewPolicy
    from interview_agent.runtime.deepseek import BudgetedTransport, DeepSeekProvider
    from test_billing import reply

    answer = None if kind == 'opening' else '只加volatile，我不清楚复合操作。'
    if kind == 'switch':
        answer = 'count++是读改写，volatile只处理可见性，整体需要同步或原子类。'
    s = scope(answer=answer)
    s['policy'].update(profile='full', max_questions=1 if kind == 'finish' else 12)
    s['facts'] = []

    class Ledger:
        policy = InterviewPolicy.load(project_root / 'configs/ja05-deepseek-flash.json')

        def __init__(self):
            self.reserved = []

        async def reserve(self, claim, context, payload_hash, payload_bytes):
            assert context is s
            self.reserved.append(payload_bytes)
            return str(uuid4())

        async def settle(self, *args, **kwargs):
            return True

    async def run(prefill):
        ledger = Ledger()
        requests = []

        async def noop():
            pass

        scripted_provider = ScriptedInterviewer(s, noop, prefill_scope=prefill)

        async def handle(request):
            requests.append(json.loads(request.content))
            value = await scripted_provider.complete([], [])
            return httpx.Response(200, json=reply(value))

        transport = BudgetedTransport(httpx.MockTransport(handle), ledger, None, s)
        provider = DeepSeekProvider(
            'offline-only', transport, system_prompt=system_prompt_for(s, prefill_scope=prefill)
        )
        try:
            result = await interview(s, provider, asyncio.Event(), prefill_scope=prefill)
        finally:
            await provider.aclose()
        assert len(ledger.reserved) == len(requests)
        return result, requests

    legacy, old_requests = asyncio.run(run(False))
    prefilled, new_requests = asyncio.run(run(True))
    assert len(old_requests) == baseline_calls and len(new_requests) == prefilled_calls
    assert legacy.model_dump(exclude={'tool_log'}) == prefilled.model_dump(exclude={'tool_log'})
    view = json.loads(new_requests[0]['messages'][1]['content'])
    assert view == json.loads(old_requests[1]['messages'][-1]['content'])
    assert view['answer'] == s['answer']
    if answer:
        assert view['current_topic']['references'] == topic(s, s['current_question']['topic_id'])['references']
        assert view['working_state']['asked_candidate_question_ids'] == [s['current_question']['question_id']]
    assert [tool['function']['name'] for tool in new_requests[0]['tools']] == [
        'read_topics', 'read_answer', 'submit_interview_action'
    ]
    assert all(entry['tool'] != 'read_interview_scope' for entry in prefilled.tool_log)


def test_prefilled_scope_does_not_count_unread_next_topic_as_evidence():
    s = scope(answer='count++是读改写，volatile只处理可见性，整体需要同步或原子类。')

    class Repair:
        n = 0

        async def complete(self, messages, specs):
            self.n += 1
            choice = ScriptedInterviewer(s, None).decision
            if self.n == 2:
                name, args = 'read_topics', {'topic_ids': [choice.topic_id]}
            else:
                name, args = 'submit_interview_action', choice.model_dump(exclude={'tool_log'})
            return AssistantResponse(tool_calls=[ToolCall(id=str(self.n), name=name, arguments=args)])

    result = asyncio.run(interview(s, Repair(), asyncio.Event(), prefill_scope=True))
    assert result.topic_id == 'sql-isolation'
    assert [entry['error_code'] for entry in result.tool_log if entry['status'] == 'error'] == [
        'read_topics_before_submission'
    ]
    assert result.tool_log[-1]['status'] == 'ok'

def test_the_second_stage_demands_an_unfamiliar_scenario_and_a_constraint():
    from interview_agent.interviews.agent import system_prompt_for

    s = scope(answer='不知道，只加volatile。')
    s['stage'] = {'stage_key': 'tech-2', 'assessment_type': 'technical_depth'}
    prompt = system_prompt_for(s)
    assert '陌生场景' in prompt and '明确约束' in prompt
    assert '模拟条件' in prompt and '不得虚构企业内部架构' in prompt
    s['stage'] = {'stage_key': 'hr', 'assessment_type': 'hr'}
    assert '陌生场景' not in system_prompt_for(s)
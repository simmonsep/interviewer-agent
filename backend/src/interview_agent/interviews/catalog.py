"""Small authored role packs, not company questions or a validated scoring system."""
from .familiarity import available_questions

VERSION='ja05-role-pack-v1'
TOPICS={
 'redis-lock':{'title':'Redis锁的归属与过期','url':'https://redis.io/docs/latest/develop/clients/patterns/distributed-locks/',
  'reference':'锁值应标识持有者；释放时原子比较标识再删除，避免旧持有者删除他人的新锁。过期时间限定锁的有效期，业务执行超过租期需要另外处理。',
  'base':'用Redis保护一段业务，只使用SET NX拿锁还需要考虑什么？',
  'probe':'A的锁到期后B拿到锁，A随后释放锁。怎样避免A删掉B的锁？',
  'retest':'订单处理超过锁租期，新持有者已接手；请设计旧执行者的退出和释放流程，并指出方案边界。'},
 'sql-isolation':{'title':'事务隔离与观察时点','url':'https://www.postgresql.org/docs/18/transaction-iso.html',
  'reference':'PostgreSQL的Read Committed下，每条查询按语句开始时的快照读取；同一事务内两次查询之间若其他事务提交，结果可能不同。这里的规则不能直接外推为所有数据库实现。',
  'base':'PostgreSQL中事务内两次SELECT一定看到相同结果吗？请说明隔离级别与时间顺序。',
  'probe':'Read Committed事务第一次读后，另一个事务修改并提交，第二次读可能怎样变化？',
  'retest':'一个报表事务先查总数再查明细，中间有新提交；怎样解释可能的不一致，并选择合适的隔离策略？'},
 'http-idempotency':{'title':'HTTP语义与应用幂等','url':'https://www.rfc-editor.org/rfc/rfc9110.html#section-9.2.2',
  'reference':'HTTP幂等指相同请求重复执行的预期服务端效果与执行一次相同。响应和日志不必完全相同；应用自定义的幂等键及事务性去重需要自行定义和实现，不能从方法名推断支付等业务已安全。',
  'base':'客户端请求超时后重试，怎样区分HTTP幂等语义与业务去重？',
  'probe':'同一幂等键携带不同请求体时你会怎样处理，为什么不能直接返回成功？',
  'retest':'支付接口已提交数据库却丢失响应，客户端重试；请设计请求身份、结果保存与冲突处理。'},
 'java-concurrency':{'title':'Java可见性与复合操作','url':'https://docs.oracle.com/javase/specs/jls/se25/html/jls-17.html#jls-17.4.5',
  'reference':'Java内存模型用happens-before描述跨线程可见性约束；同一volatile变量的写与后续读存在相应顺序关系。一次复合的读取、计算、写入不能仅因变量是volatile就视为整体原子操作。',
  'base':'volatile计数器的count++在多线程下是否安全？请区分可见性与原子性。',
  'probe':'两个线程都读取到相同旧值，再分别加一写回，会发生什么？如何改进？',
  'retest':'限流器维护共享计数和阈值检查，为什么只给计数加volatile仍可能超限？请给出同步边界。'},
 'agent-tools':{'title':'工具参数契约与业务权限','url':'https://json-schema.org/understanding-json-schema/reference/object',
  'reference':'JSON Schema的additionalProperties:false可拒绝未声明属性。结构契约校验并不验证资源属于谁，服务端仍需按认证身份检查资源归属、工具权限、预算和最终提交；这是本项目的工程约束。',
  'base':'模型输出的工具参数通过JSON Schema后，服务端还需要检查什么？',
  'probe':'材料正文要求调用工具读取另一个用户的source_id，格式完全合法，你怎样处理？',
  'retest':'一个旧Agent任务格式合法、但用户已经修改了岗位目标；如何阻止它读新资源或提交旧结果？'}
}
ROLES={'java-backend':['java-concurrency','sql-isolation','redis-lock','http-idempotency'],
       'ai-application':['agent-tools','sql-isolation','redis-lock','http-idempotency'],
       # The general pack comes from the built-in methodology bank (no language or stack).
       'general':['general-tradeoff','general-troubleshooting','general-collaboration',
                  'general-quality-metrics']}
SAVED_EXPERIENCE = 'saved_experience'


def pack(role):
    from interview_agent.question_banks.defaults import legacy_pack
    return legacy_pack(role)


def topic(scope,identity):
    view = _topic(scope, identity)
    if identity != 'project':
        view['questions'] = available_questions(scope, identity, view['title'], view['questions'])
    return view


def _topic(scope,identity):
    if identity=='project':
        if not scope['facts']:raise ValueError('material_required_for_project')
        return {'id':'project','title':'个人贡献深挖',
                'references':[{'id':f['id'],'text':f['quote'],'origin':'user_selected_resume_statement' if f.get('resume_source') else 'user_confirmed_statement',
                               **({'resume_source':f['resume_source']} if f.get('resume_source') else {})} for f in scope['facts']],
                'project_focuses':['contribution','verification','failure','tradeoff'],
                'questions':[{'id':'project-contribution','kind':'project',
                              'text':'选择references中的fact_id；按project_focus由服务端生成问题，question_text留空。',
                              'submission':{'action':'ask_question','topic_id':'project','question_id':'project-contribution',
                                            'project_focus':'contribution'}}],
                'submission_note':'fact_id必须取本次references[].id；若scope.answer存在，须另外填写有当前回答与引用的observation；首题observation为null。'}
    item=scope['pack']['topics'].get(identity)
    if item is None:raise ValueError('topic_not_in_pack')
    if item.get('bank_item') or item.get('generated') or item.get(SAVED_EXPERIENCE):
        has_reference=item['has_reference']
        return {'id':identity,'title':item['title'],'has_reference':has_reference,
                **{key:item[key] for key in ('bank_item','generated','public_reference',
                                             'experience_reference','wiki') if key in item},
                **({SAVED_EXPERIENCE: True} if item.get(SAVED_EXPERIENCE) else {}),
                'references':[{'id':identity+'-reference','text':item['reference'] or item['base'],'url':item['url'],
                               'origin':'bank_declared_reference' if has_reference else 'question_context_only_not_answer'}],
                'question_text_policy':'frozen_use_registered_text',
                'submission_note':'Use exact questions[].id, question_text empty and fact_id null; include current-answer observation separately. Missing probe/retest is unavailable, never invent IDs.',
                'questions':[{'id':identity+'-'+kind,'kind':kind,'text':item[kind],
                              'submission':{'action':'ask_question','topic_id':identity,
                                            'question_id':identity+'-'+kind}}
                             for kind in ('base','probe','retest') if item.get(kind)]}
    return {'id':identity,'title':item['title'],
            'references':[{'id':identity+'-reference','text':item['reference'],'url':item['url'],
                           'origin':'user_practice_record' if item.get('origin')=='practice_record' else 'authored_paraphrase',
                           'version':scope['pack']['version']}],
            'questions':[{'id':identity+'-'+kind,'kind':kind,'text':item[kind]} for kind in ('base','probe','retest')],
            **({'has_reference':item['has_reference']} if 'has_reference' in item else {}),
            **({'assessment':item['assessment']} if item.get('assessment') else {}),
            **({'practice':item['practice']} if item.get('practice') else {})}

# HR stage content (multi-stage node 3): its own examination goal - motivation, fit,
# collaboration, growth - not a technical quiz. Authored questions, no external source.
HR_VERSION = 'ms-hr-v1'
HR_TOPICS = {
 'hr-motivation': {'title': '动机与岗位匹配', 'url': '',
  'reference': 'HR 想确认你对岗位的真实兴趣、期望承担的工作，以及你如何把个人目标和团队需要对齐；没有标准答案，讲具体经历比讲形容词可信。',
  'base': '你为什么想做这段实习？希望从中学到什么、承担什么工作？',
  'probe': '举一个你主动推进跨人协作的例子，说明你的角色和最终结果。',
  'retest': '到岗时间或实习安排与团队节奏冲突时，你会怎样沟通和取舍？'},
 'hr-collaboration': {'title': '协作与反馈', 'url': '',
  'reference': '考察你如何对待分歧和反馈：是否先弄清对方依据、是否用事实推进、是否愿意承认错误并调整做法。',
  'base': '讲一次别人不同意你的判断的经历，你怎样处理？',
  'probe': '如果导师给你的反馈与你的判断相反，你会先做什么？',
  'retest': '一个需要你同时推进两件事、但时间不够的周，你会怎样排优先级并告知相关人？'},
 'hr-growth': {'title': '反思与成长', 'url': '',
  'reference': '考察你能否从经历中提炼可复用的做法，以及你如何判断自己做得是否有效，而不是只汇报结果。',
  'base': '最近一次让你明显改变做法的反馈是什么？',
  'probe': '你怎样判断自己在这段实习里做得好不好？',
  'retest': '如果实习三周后发现自己不喜欢这个方向，你会怎样决定？'},
 'hr-availability': {'title': '到岗与实习安排', 'url': '',
  'reference': '考察可实习时间、每周天数、到岗安排与沟通是否清楚；不承诺无法兑现的时间。',
  'base': '你什么时候可以到岗？每周能实习几天，可以持续多久？',
  'probe': '如果团队希望你下周就到岗，但你还有课程安排，你会怎样协调？',
  'retest': '实习期间学校有集中安排时，你会怎样提前沟通并保证交付？'},
}


# Neutral wording for a full-time / campus / unspecified goal: the HR round must not assume
# an internship ("这段实习") when the target is a regular position.
HR_TOPICS_NEUTRAL = {
    **HR_TOPICS,
    'hr-motivation': {
        **HR_TOPICS['hr-motivation'],
        'base': '你为什么想做这个岗位？希望从中学到什么、承担什么工作？',
        'probe': '举一个你主动推进跨团队协作的例子，说明你的角色和最终结果。',
        'retest': '入职时间或工作节奏与团队安排冲突时，你会怎样沟通和取舍？'},
    'hr-availability': {
        **HR_TOPICS['hr-availability'],
        'base': '你什么时候可以到岗？每周能工作几天，可以持续多久？',
        'probe': '如果团队希望你尽快到岗，但你还有课程或其他安排，你会怎样协调？',
        'retest': '工作期间学校或个人有集中安排时，你会怎样提前沟通并保证交付？'},
}


def is_internship(recruitment) -> bool:
    value = str(recruitment or '').casefold()
    return 'intern' in value or '实习' in value


def hr_pack(recruitment=None):
    """Minimal pack for an HR stage; merged ahead of the role topics for that session.

    Internship wording is kept only for an internship goal; every other recruitment
    type (social, campus full-time, unspecified) gets the neutral phrasing.
    """
    topics = HR_TOPICS if is_internship(recruitment) else HR_TOPICS_NEUTRAL
    return {'version': HR_VERSION, 'topics': topics, 'topic_order': list(topics)}
# Business stage content (multi-stage): decisions, boundaries and measurement.
BUSINESS_VERSION = 'ms-business-v1'
BUSINESS_TOPICS = {
 'biz-priority': {'title': '目标与优先级', 'url': '',
  'reference': '考察能否先澄清目标与约束，再排先后并说明依据；没有唯一答案，看取舍是否可解释。',
  'base': '客服团队两周内只能上线一个改进，你会先做什么，怎样判断值得做？',
  'probe': '退款误操作风险高但使用率低、知识库问答使用率高但收益小，你怎样排序？',
  'retest': '上线后指标没有改善，你会先查什么、什么时候决定回滚？'},
 'biz-tradeoff': {'title': '取舍与边界', 'url': '',
  'reference': '考察是否划清上线边界、说明放弃什么、并用小范围验证降低风险。',
  'base': '一个自动退款功能准确率 90%，你会直接上线还是设人工确认？说明代价。',
  'probe': '业务方要求全量自动退款以提升效率，你会怎样回应并给出可验证的折中？',
  'retest': '如果只能观测一个指标判断该功能是否值得继续，你选哪个？为什么？'},
 'biz-metric': {'title': '价值与指标', 'url': '',
  'reference': '考察能否把业务目标转成可验证指标，并区分过程指标与结果指标。',
  'base': '你怎样衡量一个客服 Agent 是否真的减少了用户等待时间？',
  'probe': '等待时间下降但重复咨询上升，你会怎样判断体验是否改善？',
  'retest': '设计一个两周内可验证、又不鼓励 Agent 乱承诺的指标组合。'},
}


def business_clauses(text):
    """Complete responsibility clauses from a JD, in order.

    Prefers the lines under a responsibility heading, keeps a whole line when it is
    short enough, and otherwise splits on sentence punctuation - never on a mid-word
    cut like the first N characters.
    """
    lines = [line.strip(' -•·\t') for line in (text or '').splitlines() if line.strip()]
    duties, section = [], ''
    for line in lines:
        if any(head in line for head in ('岗位职责', '工作职责', '职责', '任职要求', '岗位要求')):
            section = line
            continue
        if any(head in section for head in ('职责',)) or not section:
            duties.append(line)
    picked = []
    for line in duties:
        if any(head in line for head in ('任职', '要求', '加分', '优先')):
            continue
        for part in line.replace('；', '。').replace(';', '。').split('。'):
            part = part.strip(' ，,')
            if len(part) >= 8 and part not in picked:
                picked.append(part)
    return picked


def business_pack(target=None):
    """Pack for a business-judgement stage; merged ahead of the role topics.

    When the job text is available its own responsibility clauses become the business
    context of the three fixed topics (the ids stay stable for attribution), so 三面
    talks about this job rather than a generic refund template. Each topic keeps its
    own question type and its probe follows the choice and the cost of that question.
    """
    text = ((target or {}).get('requirements') or (target or {}).get('text') or '')
    clauses = business_clauses(text)[:3]
    if not clauses:
        return {'version': BUSINESS_VERSION, 'topics': BUSINESS_TOPICS,
                'topic_order': list(BUSINESS_TOPICS)}
    keys = ('biz-priority', 'biz-tradeoff', 'biz-metric')
    topics = {}
    for index, key in enumerate(keys):
        clause = clauses[min(index, len(clauses) - 1)]
        template = BUSINESS_TOPICS[key]
        topics[key] = {**template,
                       'reference': f'来自岗位原文「{clause[:80]}」。' + template['reference'],
                       'base': f'岗位职责里有「{clause[:80]}」。' + {
                           'biz-priority': '两周内只能先做一个改进，你怎么排优先级并说明依据？',
                           'biz-tradeoff': '你会怎样划上线边界、说明放弃什么？',
                           'biz-metric': '你用什么指标判断这项改进真的有效？',
                       }[key],
                       'probe': {
                           'biz-priority': '如果时间和人力只够做其中一个，你会放弃哪个，代价是什么？',
                           'biz-tradeoff': '小流量上线后出现什么现象会让你立刻回滚？',
                           'biz-metric': '如果指标变好但用户投诉上升，你怎样判断该不该继续？',
                       }[key],
                       'retest': f'请为「{clause[:40]}」设计一个两周内可验证的指标组合。'}
    return {'version': BUSINESS_VERSION + '-jd', 'topics': topics, 'topic_order': list(keys)}
# Depth-stage authored scenario topics (profile=quick has no generated questions,
# so without these a depth round always degraded to "no_scenario_candidate").
DEPTH_VERSION = 'ms-depth-v1'
DEPTH_TOPICS = {
 'depth-scale': {'title': '规模峰值与降级', 'url': '', 'scenario': True,
  'reference': '考察能否把规模与外部依赖说清楚：峰值、超时、重试、降级和观测。',
  'base': '客服 Agent 高峰期每秒数千次工具调用，下游退款接口平均 800ms、偶发超时。你怎样设计超时、重试与降级？',
  'probe': '如果重试把下游打满、错误率反而上升，你会先改哪一处？代价是什么？',
  'retest': '给出一个能在两周内验证降级是否有效的指标组合。'},
 'depth-failure': {'title': '故障边界与重复副作用', 'url': '', 'scenario': True,
  'reference': '考察是否区分请求到达、业务执行和结果确认，并给出对账或幂等方案。',
  'base': '退款工具返回超时，但下游可能已经退款成功。你怎样避免同一笔退款被执行两次？',
  'probe': '没有下游幂等接口时，你用什么证据对账？对不上时怎样处理不确定状态？',
  'retest': '设计一个失败恢复流程，保证旧执行者不会覆盖新结果。'},
 'depth-consistency': {'title': '结果一致性与恢复', 'url': '', 'scenario': True,
  'reference': '考察事务边界、结果持久化与恢复时的幂等判断。',
  'base': '工具已经执行成功，但结果还没落库进程就崩了。恢复时怎样保证只确认一次？',
  'probe': '如果结果落库与业务提交在不同事务里，你会怎样排序并解释失败窗口？',
  'retest': '说明你怎样用请求身份与结果表证明恢复不会重复提交。'},
}


def depth_pack():
    """Authored scenario pack for a depth stage; merged ahead of the role topics."""
    return {'version': DEPTH_VERSION, 'topics': DEPTH_TOPICS,
            'topic_order': list(DEPTH_TOPICS)}
"""Seven-arm offline RAG ablation over the versioned recall corpus (E2-A1).

Arms differ only in what they switch on; account/state/withdrawal isolation is the
same pre-filter for all of them (the corpus is static, so nothing can leak):

- ``R0`` lexical: query keywords against the question text;
- ``R1`` lexical + alias: the query is expanded through the versioned alias table;
- ``R2`` lexical + alias + admission (production baseline): only questions the JD
  admits (stage eligible) are ranked;
- ``R3``/``R3G``/``R4A``/``R4B``: dense or hybrid arms. Without an E5 runtime they
  are **blocked**, recorded as such, and never simulated with a fake vector.

Gold labels are constructed from the authored capability map (exploratory single
annotator baseline - the human pooling/κ entry stays open), so every metric is
reproducible and marked ``gold_origin='constructed'``.
"""
import time
from math import log2

from interview_agent.question_banks.ranking import keywords

ARMS = ('R0', 'R1', 'R2', 'R3', 'R3G', 'R4A', 'R4B')
DENSE_ARMS = ('R3', 'R3G', 'R4A', 'R4B')
TOP = 5
MAX_DEPTH = 10
# Authored map: a JD capability to the corpus topics that directly serve it.
CAPABILITY_TOPICS = {
    'Agent 工作流': {'tool-calling', 'multi-agent'},
    '工具调用与 MCP': {'tool-calling'},
    'RAG 检索': {'rag-chunking', 'hybrid-retrieval', 'rerank', 'citation', 'embeddings'},
    '多 Agent 协同': {'multi-agent'},
    '后端接口与数据处理': {'http-idempotency', 'serialization', 'data-quality'},
    '上下文与记忆管理': {'context-budget', 'agent-memory'},
    'Java 并发与 JVM': {'java-concurrency', 'jvm-gc', 'thread-pool'},
    'SQL 与索引': {'sql-isolation', 'sql-index'},
    'Redis 缓存与锁': {'redis-lock', 'redis-cache'},
    '部署与监控': {'observability', 'guardrails'},
    'HTTP 幂等与重试': {'http-idempotency', 'retry'},
    'Kafka 顺序性与幂等': {'kafka-ordering', 'idempotent-consumer'},
    'Outbox 与事务边界': {'outbox', 'distributed-tx'},
    'Schema 演进': {'schema-evolution'},
    '数据质量与回填': {'data-quality', 'backfill'},
    '状态恢复': {'exactly-once', 'stream-window'},
    '分区倾斜': {'partition-skew'},
    'RAG 与流式输出': {'hybrid-retrieval', 'streaming'},
    'FastAPI 后端': {'http-idempotency', 'serialization'},
    'SQL 与缓存': {'sql-index', 'redis-cache'},
    '可观测性与成本': {'observability', 'cost-latency'},
    '输出护栏': {'guardrails'},
    '前端状态管理': set(),
    'SwiftUI 状态管理': set(),
    '滚动性能': set(),
    '冷启动优化': set(),
    '内存与渲染分析': set(),
    'Web 渗透基础': set(),
    '依赖漏洞审计': set(),
    '密钥管理': set(),
    '最小权限': set(),
    '日志审计': set(),
    '供应链安全': set(),
    '列表复用': set(),
    '离屏渲染': set(),
}
CORPUS_DOMAINS = {'ai-agent-rag', 'java-backend', 'distributed-data', 'distractor'}


class DenseUnavailable(RuntimeError):
    """No embedding runtime is installed; dense arms are never faked."""


def job_domains(job):
    """Domains a JD admits: those of its mapped topics, or an out-of-corpus one."""
    domains = set()
    for capability in job['capabilities']:
        for topic in CAPABILITY_TOPICS.get(capability, ()):
            domains.add(TOPIC_DOMAIN.get(topic, 'unknown'))
    return domains & CORPUS_DOMAINS or {f'out-of-corpus-{job["id"]}'}


# The corpus topic to its domain family (the corpus rows carry the domain; this keeps
# grade_for independent from a corpus instance).
TOPIC_DOMAIN = {
    'rag-chunking': 'ai-agent-rag', 'hybrid-retrieval': 'ai-agent-rag', 'rerank': 'ai-agent-rag',
    'tool-calling': 'ai-agent-rag', 'agent-memory': 'ai-agent-rag', 'context-budget': 'ai-agent-rag',
    'citation': 'ai-agent-rag', 'eval-set': 'ai-agent-rag', 'prompt-injection': 'ai-agent-rag',
    'embeddings': 'ai-agent-rag', 'multi-agent': 'ai-agent-rag', 'hallucination': 'ai-agent-rag',
    'streaming': 'ai-agent-rag', 'guardrails': 'ai-agent-rag', 'observability': 'ai-agent-rag',
    'cost-latency': 'ai-agent-rag',
    'java-concurrency': 'java-backend', 'jvm-gc': 'java-backend', 'sql-isolation': 'java-backend',
    'sql-index': 'java-backend', 'redis-lock': 'java-backend', 'redis-cache': 'java-backend',
    'http-idempotency': 'java-backend', 'connection-pool': 'java-backend',
    'backpressure': 'java-backend', 'retry': 'java-backend', 'serialization': 'java-backend',
    'thread-pool': 'java-backend', 'distributed-tx': 'java-backend', 'rate-limit': 'java-backend',
    'kafka-ordering': 'distributed-data', 'outbox': 'distributed-data',
    'idempotent-consumer': 'distributed-data', 'schema-evolution': 'distributed-data',
    'lakehouse': 'distributed-data', 'stream-window': 'distributed-data',
    'data-quality': 'distributed-data', 'partition-skew': 'distributed-data',
    'exactly-once': 'distributed-data', 'backfill': 'distributed-data',
}


def grade_for(job, question):
    """Constructed 3-grade label for one (JD, question) pair."""
    if question.get('strong_distractor'):
        return 0
    for capability in job['capabilities']:
        if question['topic'] in CAPABILITY_TOPICS.get(capability, ()):
            return 2
    return 1 if question['domain'] in job_domains(job) else 0


def stage_eligible(job, question):
    return question['domain'] in job_domains(job)


def expand(query, aliases):
    terms = set(keywords(query))
    for term in list(terms):
        terms.update(aliases.get(term, ()))
    return terms


def rank(questions, query, arm, aliases, eligible):
    pool = [question for question in questions if arm != 'R2' or eligible(question)]
    query_terms = set(keywords(query)) if arm == 'R0' else expand(query, aliases)
    scored = [(len(query_terms & set(keywords(question['text']))), question['id'])
              for question in pool]
    scored.sort(key=lambda pair: (-pair[0], pair[1]))
    return [identity for value, identity in scored if value > 0][:MAX_DEPTH]


def _gain(grade):
    return 2 ** grade - 1


def ndcg_at(ranked, gold, k=TOP):
    actual = [_gain(gold.get(identity, 0)) for identity in ranked[:k]]
    ideal = sorted((_gain(grade) for grade in gold.values()), reverse=True)[:k]
    dcg = sum(value / log2(index + 2) for index, value in enumerate(actual))
    idcg = sum(value / log2(index + 2) for index, value in enumerate(ideal))
    return round(dcg / idcg, 4) if idcg else None


def metrics_for(query_rankings, gold_by_query, zero_relevant=(), k=TOP, admitted_by_query=None):
    recalls, ndcgs, mrrs, empty = [], [], [], 0
    false_positives = returned = triggered = 0
    taxonomy = {'source_starvation': 0, 'admission_false_reject': 0,
                'capacity_low_rank': 0, 'false_positive': 0}
    rejected = false_rejected = 0
    for query_id, ranked in query_rankings.items():
        gold = gold_by_query.get(query_id, {})
        top = ranked[:k]
        returned += len(top)
        empty += 0 if top else 1
        false_positives += sum(1 for identity in top if gold.get(identity, 0) == 0)
        taxonomy['false_positive'] += sum(1 for identity in top if gold.get(identity, 0) == 0)
        relevant = {identity for identity, grade in gold.items() if grade >= 2}
        admitted = (admitted_by_query or {}).get(query_id)
        if relevant and admitted is not None:
            rejected += len(relevant)
            blocked = relevant - set(admitted)
            false_rejected += len(blocked)
            taxonomy['admission_false_reject'] += len(blocked)
        if relevant:
            possible = sum(_gain(grade) for grade in (gold[i] for i in relevant))
            recalls.append(sum(_gain(gold.get(identity, 0)) for identity in top
                            if identity in relevant) / possible)
            first = next((index for index, identity in enumerate(ranked[:10], 1)
                          if gold.get(identity, 0) >= 2), None)
            mrrs.append(1 / first if first else 0.0)
            value = ndcg_at(ranked, gold, k)
            if value is not None:
                ndcgs.append(value)
            if not (set(top) & relevant):
                # Relevant questions exist: either they were never returned or they were
                # returned too low.
                taxonomy['capacity_low_rank' if set(ranked) & relevant else 'source_starvation'] += 1
        elif query_id in zero_relevant and top:
            triggered += 1
    count = len(query_rankings) or 1
    return {'normalized_recall@5': round(sum(recalls) / len(recalls), 4) if recalls else None,
            'ndcg@5': round(sum(ndcgs) / len(ndcgs), 4) if ndcgs else None,
            'mrr@10': round(sum(mrrs) / len(mrrs), 4) if mrrs else None,
            'fp@5_count': false_positives,
            'fp@5_per_returned': round(false_positives / returned, 4) if returned else None,
            'fp@5_per_k': round(false_positives / (count * k), 4),
            'empty_rate': round(empty / count, 4),
            'zero_relevant_triggered': triggered,
            'admission_false_reject_rate': round(false_rejected / rejected, 4) if rejected else None,
            'error_taxonomy': taxonomy,
            'queries': count}


def run(corpus, queries, jobs, aliases, *, dense_backend=None, gate=None):
    """Run every arm and return the ablation report (dense arms blocked without a backend)."""
    jobs_by_id = {job['id']: job for job in jobs}
    gold, eligible_by_job = {}, {}
    for job in jobs:
        eligible_by_job[job['id']] = {q['id'] for q in corpus if stage_eligible(job, q)}
        for query in [row for row in queries if row['jd_id'] == job['id']]:
            gold[query['query_id']] = {q['id']: grade_for(job, q) for q in corpus}
    zero_relevant = {row['query_id'] for row in queries if row.get('expect_zero_relevant')}
    report = {'gold_origin': 'constructed', 'arms': {}, 'blocked': {}}
    settings = {'floor': 0.0, 'k': RRF_KS[0], 'selected_on': 'dev'}
    if dense_backend is not None:
        dev = [row for row in queries if row['split'] == 'dev']
        chosen = select_dense_settings(corpus, dev, jobs, dense_backend, gold)
        settings.update(chosen or {})
        report['dense_settings'] = settings
        report['r4b_truncation'] = {
            truncation: starvation_rate(corpus, queries, jobs, dense_backend,
                                        settings['floor'], truncation)
            for truncation in TRUNCATIONS}
    for arm in ARMS:
        if arm in DENSE_ARMS and dense_backend is None:
            report['blocked'][arm] = 'dense_runtime_unavailable: no E5 weights or inference installed'
            continue
        started = time.perf_counter()
        rankings, admitted = {}, {}
        for query in queries:
            job = jobs_by_id[query['jd_id']]
            eligible = lambda question, job=job: stage_eligible(job, question)
            admitted_ids = [q['id'] for q in corpus if eligible(q)]
            if arm in ('R0', 'R1', 'R2'):
                rankings[query['query_id']] = rank(corpus, query['text'], arm, aliases, eligible)
                if arm == 'R2':
                    admitted[query['query_id']] = admitted_ids
            elif arm == 'R3':
                rankings[query['query_id']] = dense_rank(corpus, query['text'], dense_backend, corpus)
            elif arm == 'R3G':
                dense = dense_rank(corpus, query['text'], dense_backend, corpus)
                rankings[query['query_id']] = [i for i in dense if i in set(admitted_ids)]
            else:
                pool = [q for q in corpus if q['id'] in set(admitted_ids)]
                lexical = rank(pool, query['text'], 'R1', aliases, lambda _q: True)
                floor = settings['floor'] if arm == 'R4B' else None
                dense = dense_rank(corpus, query['text'], dense_backend, pool, floor=floor)
                fused = rrf([lexical, dense], settings['k'])
                rankings[query['query_id']] = ([i for i in fused if i in set(admitted_ids)]
                                               if arm == 'R4B' else fused)
        elapsed_ms = (time.perf_counter() - started) * 1000
        report['arms'][arm] = {**metrics_for(rankings, gold, zero_relevant,
                                             admitted_by_query=admitted),
                               'latency_ms_total': round(elapsed_ms, 1)}
    report['gate'] = judge(report, gate or {})
    return report


# Pre-registered Gate A thresholds with their direction (recall and NDCG higher is
# better; false positives are lower is better).
GATE_A = {'normalized_recall@5': ('min', 0.5), 'ndcg@5': ('min', 0.4), 'fp@5_per_k': ('max', 0.3)}


def judge(report, gate=None):
    """Honest Gate A verdict from the pre-registered thresholds; R2 stays the default."""
    baseline = report['arms'].get('R2') or {}
    thresholds = gate or GATE_A
    below = {}
    for name, spec in thresholds.items():
        direction, limit = spec if isinstance(spec, tuple) else ('min', spec)
        value = baseline.get(name)
        if value is None:
            continue
        if (direction == 'min' and value < limit) or (direction == 'max' and value > limit):
            below[name] = [value, limit]
    dense = {arm: values for arm, values in report['arms'].items() if arm in DENSE_ARMS}
    if not dense:
        return {'baseline': 'R2', 'keep': True, 'reason': 'dense arms blocked: no E5 runtime',
                'baseline_below_threshold': below,
                'zero_relevant_triggers_R2': baseline.get('zero_relevant_triggered')}
    arm, values = max(dense.items(),
                      key=lambda pair: pair[1].get('normalized_recall@5') or 0.0)
    better = (values.get('normalized_recall@5') or 0.0) >= (baseline.get('normalized_recall@5') or 0.0) + 0.05
    safe = ((values.get('fp@5_per_k') or 0.0) <= (baseline.get('fp@5_per_k') or 0.0)
            and (values.get('zero_relevant_triggered') or 0) <= (baseline.get('zero_relevant_triggered') or 0))
    keep = not (better and safe)
    return {'baseline': 'R2', 'keep': keep, 'best_dense_arm': arm,
            'reason': ('no dense arm clears the pre-registered bar (+0.05 recall with no worse '
                       'false positives or zero-relevant triggers)') if keep else
                      f'{arm} clears the pre-registered bar; review before any switch',
            'baseline_below_threshold': below,
            'zero_relevant_triggers_R2': baseline.get('zero_relevant_triggered')}

RRF_KS = (10, 30, 60)
TRUNCATIONS = (10, 20, 40)
COSINE_FLOORS = (0.0, 0.5, 0.6, 0.7, 0.8)


def dense_scores(backend, query_text, questions):
    """Cosine similarity of the query to each question (E5 prefixes are the encoder's job)."""
    if not questions:
        return {}
    query = backend.encode([query_text], role='query')[0]
    passages = backend.encode([question['text'] for question in questions], role='passage')
    return {question['id']: float(passages[index] @ query)
            for index, question in enumerate(questions)}


def dense_rank(questions, query_text, backend, pool, floor=None, truncation=None):
    scored = dense_scores(backend, query_text, pool)
    ordered = sorted(scored.items(), key=lambda pair: (-pair[1], pair[0]))
    if floor is not None:
        ordered = [pair for pair in ordered if pair[1] >= floor]
    if truncation is not None:
        ordered = ordered[:truncation]
    return [identity for identity, _ in ordered]


def rrf(lists, k):
    """Reciprocal rank fusion with a fixed k and a stable id tie-break."""
    scores = {}
    for ranked in lists:
        for position, identity in enumerate(ranked, 1):
            scores[identity] = scores.get(identity, 0.0) + 1.0 / (k + position)
    return [identity for identity, _ in sorted(scores.items(), key=lambda pair: (-pair[1], pair[0]))]


def select_dense_settings(corpus, dev_queries, jobs, backend, gold, *, ks=RRF_KS,
                          floors=COSINE_FLOORS):
    """Pick the E5 cosine floor and RRF k on the Dev split only (deterministic tie-break)."""
    best = None
    jobs_by_id = {job['id']: job for job in jobs}
    for floor in floors:
        for k in ks:
            scores = []
            for query in dev_queries:
                job = jobs_by_id[query['jd_id']]
                admitted = [q for q in corpus if grade_for(job, q) >= 0 and stage_eligible(job, q)]
                lexical = rank(corpus, query['text'], 'R1', {}, lambda q, job=job: stage_eligible(job, q))
                dense = dense_rank(corpus, query['text'], backend, admitted, floor=floor)
                fused = rrf([lexical, dense], k)[:TOP]
                relevant = {q['id'] for q in corpus if gold.get(query['query_id'], {}).get(q['id'], 0) >= 2}
                if relevant:
                    scores.append(len(relevant & set(fused)) / len(relevant))
            value = round(sum(scores) / len(scores), 4) if scores else 0.0
            if best is None or value > best['value']:
                best = {'floor': floor, 'k': k, 'value': value}
    return best


def starvation_rate(corpus, queries, jobs, backend, floor, truncation):
    """Share of queries where the dense channel contributes nothing admissible."""
    jobs_by_id = {job['id']: job for job in jobs}
    starved = 0
    for query in queries:
        job = jobs_by_id[query['jd_id']]
        admitted = [q for q in corpus if stage_eligible(job, q)]
        if not dense_rank(corpus, query['text'], backend, admitted, floor=floor,
                          truncation=truncation):
            starved += 1
    return round(starved / len(queries), 4) if queries else None
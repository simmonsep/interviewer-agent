"""E2-A1 seven-arm ablation: arm mechanics, metrics and the honest Gate A verdict."""
from interview_agent.evaluation.rag_ablation import (
    DENSE_ARMS, grade_for, job_domains, judge, metrics_for, rank, run, stage_eligible,
)

JOB = {'id': 'jd-1', 'capabilities': ['RAG 检索', 'Java 并发与 JVM']}
OOD = {'id': 'jd-ood', 'capabilities': ['Web 渗透基础']}
CORPUS = [
    {'id': 'q-rag', 'domain': 'ai-agent-rag', 'topic': 'hybrid-retrieval', 'text': '混合检索召回与重排'},
    {'id': 'q-java', 'domain': 'java-backend', 'topic': 'java-concurrency', 'text': 'Java 并发可见性'},
    {'id': 'q-other', 'domain': 'distributed-data', 'topic': 'kafka-ordering', 'text': 'Kafka 顺序性'},
    {'id': 'q-dx', 'domain': 'distractor', 'topic': 'strong-distractor', 'text': '混合检索在 iOS 上的性能',
     'strong_distractor': True},
]
QUERIES = [
    {'query_id': 'q-1', 'jd_id': 'jd-1', 'kind': 'capability', 'text': 'RAG 检索'},
    {'query_id': 'q-2', 'jd_id': 'jd-1', 'kind': 'capability', 'text': 'Java 并发'},
    {'query_id': 'q-zero', 'jd_id': 'jd-ood', 'kind': 'zero_relevant', 'text': 'Web 渗透基础',
     'expect_zero_relevant': True},
]
ALIASES = {'检索': ['召回', '重排']}


def test_grades_follow_the_capability_map():
    assert grade_for(JOB, CORPUS[0]) == 2      # topic serves RAG
    assert grade_for(JOB, CORPUS[1]) == 2      # topic serves Java
    assert grade_for(JOB, CORPUS[2]) == 0      # other domain
    assert grade_for(JOB, CORPUS[3]) == 0      # a strong distractor is never relevant
    assert grade_for(OOD, CORPUS[0]) == 0


def test_an_out_of_corpus_jd_admits_nothing():
    assert 'out-of-corpus-jd-ood' in job_domains(OOD)
    assert not any(stage_eligible(OOD, question) for question in CORPUS)
    assert any(stage_eligible(JOB, question) for question in CORPUS)


def test_alias_expands_the_query_and_admission_filters():
    eligible = lambda question: stage_eligible(JOB, question)
    baseline = rank(CORPUS, '检索', 'R0', ALIASES, eligible)
    expanded = rank(CORPUS, '检索', 'R1', ALIASES, eligible)
    assert 'q-rag' in expanded
    # R2 never returns a question the JD does not admit.
    admitted = rank(CORPUS, 'iOS', 'R2', ALIASES, eligible)
    assert 'q-dx' not in admitted
    assert rank(CORPUS, 'iOS', 'R0', ALIASES, eligible)[0] == 'q-dx'


def test_metrics_are_exact_on_a_perfect_ranking():
    gold = {'q-1': {'a': 2, 'b': 1, 'c': 0}}
    result = metrics_for({'q-1': ['a', 'b', 'c']}, gold)
    assert result['normalized_recall@5'] == 1.0
    assert result['ndcg@5'] == 1.0
    assert result['mrr@10'] == 1.0
    assert result['fp@5_count'] == 1


def test_zero_relevant_queries_count_triggers():
    gold = {'q-zero': {'a': 0, 'b': 0}}
    triggered = metrics_for({'q-zero': ['a']}, gold, zero_relevant={'q-zero'})
    clean = metrics_for({'q-zero': []}, gold, zero_relevant={'q-zero'})
    assert triggered['zero_relevant_triggered'] == 1
    assert clean['zero_relevant_triggered'] == 0 and clean['empty_rate'] == 1.0


def test_dense_arms_are_blocked_not_faked():
    report = run(CORPUS, QUERIES, [JOB, OOD], ALIASES)
    assert set(report['blocked']) == set(DENSE_ARMS)
    assert 'unavailable' in report['blocked']['R3']
    assert set(report['arms']) == {'R0', 'R1', 'R2'}
    assert report['gate']['keep'] is True
    assert 'E5' in report['gate']['reason']
    assert report['gold_origin'] == 'constructed'


def test_judge_records_a_baseline_below_the_thresholds():
    report = {'arms': {'R2': {'normalized_recall@5': 0.1, 'ndcg@5': 0.1, 'fp@5_per_k': 0.9,
                              'zero_relevant_triggered': 0}},
              'blocked': {arm: 'blocked' for arm in DENSE_ARMS}}
    verdict = judge(report, {})
    assert verdict['keep'] is True
    assert set(verdict['baseline_below_threshold']) == {'normalized_recall@5', 'ndcg@5', 'fp@5_per_k'}

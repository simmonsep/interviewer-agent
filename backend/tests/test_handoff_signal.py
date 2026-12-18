"""Item 4: only high-signal unresolved gaps enter the next stage, one per topic, capped."""
from interview_agent.interviews.repository import select_handoff


def row(topic, label, summary='s', identity='o-1'):
    return {'id': identity, 'topic_id': topic, 'label': label, 'summary': summary}


def test_only_unresolved_gaps_one_per_topic_and_capped():
    # SQL returns newest first, so the newest of a topic is its first occurrence.
    rows = [row('java-concurrency', 'needs_probe', summary='newer', identity='o-2'),
            row('java-concurrency', 'needs_probe', identity='o-1'),
            row('sql-isolation', 'inconclusive', identity='o-3'),
            row('redis-lock', 'supported_in_this_answer', identity='o-4'),
            row('http-idempotency', 'needs_probe', identity='o-5'),
            row('agent-tools', 'needs_probe', identity='o-6')]
    selected = select_handoff(rows)
    assert len(selected) == 3
    topics = [item['topic_id'] for item in selected]
    assert len(set(topics)) == 3
    # The newest entry of a topic wins and a supported answer is never handed over.
    assert selected[0]['id'] == 'o-2'
    assert 'o-4' not in {item['id'] for item in selected}


def test_nothing_unresolved_means_no_handoff():
    assert select_handoff([row('x', 'supported_in_this_answer')]) == []
    assert select_handoff([]) == []

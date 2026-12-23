"""I-08: generic-word filtering in scoring and a minimal English inflection normalizer."""
from interview_agent.question_banks.ranking import GENERIC, keywords, score, score_topic


def test_inflected_forms_share_a_root():
    assert {'cache', 'cach'} <= keywords('caches') & keywords('caching') & keywords('cached')
    assert 'index' in keywords('indexes') & keywords('indexing')
    assert 'retry' in keywords('retries') & keywords('retrying')
    # The original token is always kept.
    assert 'caches' in keywords('caches') and 'retrying' in keywords('retrying')


def test_short_and_proprietary_terms_are_never_stemmed():
    for word in ('redis', 'postgres', 'kubernetes', 'css', 'aws', 'ios', 'nextjs',
                 'pandas', 'keras', 'sql', 'http', 'kafka'):
        assert keywords(word) == {word}, word
    assert keywords('go') == {'go'}


def test_generic_words_do_not_create_overlap_in_scores():
    item = {'title': '熟悉 Java', 'question': '了解 Redis 并负责相关经验', 'tags': ['熟悉']}
    # Each generic word alone must contribute nothing (a multi-word query also makes
    # cross-word bigrams, which are not generic words and are out of this test's scope).
    for word in ('熟悉', '了解', '负责', '经验'):
        assert score(item, keywords(word), None) == 0, word
        assert score_topic(item, keywords(word)) == 0, word
    assert GENERIC >= {'熟悉', '了解', '负责', '经验'}
    # A real technical term in the same haystack still scores.
    assert score(item, keywords('Java'), None) > 0
    assert score_topic({'title': 'Redis 锁', 'base': 'SET NX 之后就够了吗？', 'tags': []},
                       keywords('Redis')) > 0

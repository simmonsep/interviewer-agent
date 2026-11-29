"""Account-scoped, reviewed interview knowledge."""

MAX_PREPARATION_QUESTIONS = 2


def frozen_questions(snapshot):
    if 'wiki_questions' in snapshot:
        return snapshot['wiki_questions']
    return [snapshot['wiki_question']] if snapshot.get('wiki_question') else []


def frozen_version_ids(snapshot):
    if 'wiki_version_ids' in snapshot:
        return snapshot['wiki_version_ids']
    return [snapshot['wiki_version_id']] if snapshot.get('wiki_version_id') else []

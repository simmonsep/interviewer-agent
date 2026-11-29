"""Bound the job requirements and link frozen candidates to what was actually asked."""
import re

from interview_agent.connectors.public_reference import ReferenceTarget, explicit_topic, matching_topics, reference_anchor
from interview_agent.question_banks.ranking import GENERIC, keywords

from .generated_questions import question_topics
from .familiarity import is_familiarity

JD_INPUT_CHAR_LIMIT = 2500
MAX_REQUIREMENT_PREVIEWS = 12
MAX_QUOTE_PREVIEW = 120
_BOUNDARIES = re.compile(r'[\r\n。；;]+|(?<=\.)[ \t]+(?=[A-Z])')
_COMMAS = re.compile(r'[,，]\s*')
_LIST_PREFIX = re.compile(r'^(?:#{1,6}\s+|[-*•]\s*|\d+[.)、]\s*)')
_HEADINGS = {
    'duties': 'responsibility', 'responsibilities': 'responsibility', 'job responsibilities': 'responsibility',
    "what you'll do": 'responsibility', '岗位职责': 'responsibility', '工作职责': 'responsibility', '职责': 'responsibility',
    '任职要求': 'required', '岗位要求': 'required', '任职资格': 'required', '必备条件': 'required',
    'requirements': 'required', 'required qualifications': 'required', 'minimum qualifications': 'required',
    'what you bring': 'required', 'qualifications': 'required',
    'nice to have': 'preferred', 'nice-to-have': 'preferred', 'preferred qualifications': 'preferred',
    'preferred': 'preferred', '加分项': 'preferred', '加分条件': 'preferred', '优先条件': 'preferred',
}
_EXPLICIT_REQUIRED_HEADINGS = {'必备条件', 'required qualifications', 'minimum qualifications'}
_REQUIRED_CUE = re.compile(
    r'(?:必须|必备|硬性要求|熟练|精通|熟悉|掌握|负责|具备|能(?:够)?独立|至少.{0,12}经验|'
    r'\b(?:must|required|proficien(?:t|cy)|hands-on experience|experience with|'
    r'strong (?:knowledge|understanding|skills)|solid (?:knowledge|understanding))\b)', re.I)
_OPTIONAL_CUE = re.compile(
    r'(?:加分(?:项)?|优先(?:考虑|录用|[）)]|\s*$)|非必(?:需|须)|不作硬性要求|不强制|不要求|无需|'
    r'\b(?:nice[ -]to[ -]have|preferred|a plus|optional|not required)\b)', re.I)
_BASIC_CUE = re.compile(r'(?:了解|接触过|familiarity with\b)', re.I)
_IMPORTANCE_ORDER = {'core': 0, 'standard': 1, 'optional': 2}
_SECTION_ORDER = {'responsibility': 0, 'required': 0, 'unspecified': 1, 'preferred': 2}
# F07Z-193: words that appear in many JDs (or in English prose around a salary line) and do not
# identify a teaching point. A match on these alone is an adjacent practice, never core coverage.
_JD_GENERIC = frozenset({
    'http', 'https', 'api', 'apis', 'python', 'experience', 'design', 'data', 'validation',
    'business', 'needs', 'market', 'demands', 'talent', 'availability', 'considerations',
    'range', 'salary', 'set', 'including', 'based', 'strong', 'skills', 'familiarity',
    'comfort', 'protocols', 'streaming', 'production', 'engineering', 'software', 'systems',
    'services', 'service', 'tools', 'tool', 'using', 'build', 'built', 'ship', 'work', 'role',
    'team', 'product', 'users', 'features', 'models', 'llm', 'llms', 'agents', 'agent',
    'is', 'are', 'be', 'to', 'of', 'in', 'on', 'at', 'as', 'an', 'or', 'and', 'the', 'with',
    'for', 'you', 'your', 'our', 'we', 'it', 'this', 'that', 'will', 'have', 'has', 'from',
    'by', 'not', 'but', 'can', 'may', 'all', 'any', 'more', 'most', 'such', 'than', 'then',
    'there', 'these', 'they', 'was', 'were', 'when', 'where', 'which', 'who', 'why', 'how',
})


def _specific(common):
    return set(common) - _JD_GENERIC


def _title_terms(topic):
    return keywords(topic['title']) - GENERIC - _JD_GENERIC


def _title_raw(topic):
    return keywords(topic['title']) - GENERIC


def _is_core(common, title_terms):
    """Require a discriminative term that is also the topic's own teaching point.

    A shared generic word (HTTP/API) or a generic schema word that is not in the topic title is
    not enough: the topic may mention it in one prompt while testing something else.
    """
    specific = _specific(common)
    if not specific:
        return False
    if specific & set(title_terms) and len(common) >= 2:
        return True
    return len(specific) >= 3


def _is_adjacent(common, title_terms):
    if len(common) >= 2:
        return True
    return bool(set(common) & set(title_terms)) and any(
        term.isascii() and len(term) >= 3 for term in common)


def _inline_clauses(quote):
    """Separate explicit requirement changes without breaking a comma-separated skill list."""
    commas = list(_COMMAS.finditer(quote))
    start = 0
    for index, comma in enumerate(commas):
        next_end = commas[index + 1].start() if index + 1 < len(commas) else len(quote)
        following = quote[comma.end():next_end].strip()
        bonus = _OPTIONAL_CUE.search(following) and not _OPTIONAL_CUE.fullmatch(following)
        if bonus or _REQUIRED_CUE.match(following) or _BASIC_CUE.match(following):
            yield quote[start:comma.start()].rstrip(), start
            start = comma.end()
    yield quote[start:], start


def _importance(quote, section, explicit_required):
    if section == 'preferred' or _OPTIONAL_CUE.search(quote):
        return 'optional'
    if section == 'responsibility' or explicit_required or _REQUIRED_CUE.search(quote):
        return 'core'
    return 'standard'


def _clauses(text):
    section, explicit_required, start = 'unspecified', False, 0
    for end, resume_at in [*(match.span() for match in _BOUNDARIES.finditer(text)), (len(text), len(text))]:
        raw = text[start:end]
        quote = _LIST_PREFIX.sub('', raw.strip()).strip()
        heading, *rest = re.split(r'[:：]', quote, maxsplit=1)
        heading = heading.casefold().replace('’', "'").strip(' *_')
        label = _HEADINGS.get(heading)
        if label:
            section = label
            explicit_required = heading in _EXPLICIT_REQUIRED_HEADINGS
            quote = rest[0].strip() if rest else ''
        if quote:
            offset = start + raw.rfind(quote)
            for clause, relative in _inline_clauses(quote):
                if keywords(clause) - GENERIC:
                    yield clause, section, _importance(clause, section, explicit_required), offset + relative
        start = resume_at


def priority(row):
    return _IMPORTANCE_ORDER.get(row.get('importance'), _SECTION_ORDER.get(row.get('section'), 1))


def job_description(target, snapshot):
    """Build a bounded model projection without changing the legacy target fingerprint."""
    text = (target.get('requirements') or target.get('text') or target.get('direction') or '').strip()
    if not snapshot or not snapshot.get('responsibilities') or not snapshot.get('requirements'):
        return text[:JD_INPUT_CHAR_LIMIT], bool(target.get('truncated')) or len(text) > JD_INPUT_CHAR_LIMIT
    duties = snapshot['responsibilities'].strip()
    requirements_text = snapshot['requirements'].strip()
    heading, separator = '岗位职责\n', '\n任职要求\n'
    budget = JD_INPUT_CHAR_LIMIT - len(heading) - len(separator)
    duties_chars = min(len(duties), max(budget // 2, budget - len(requirements_text)))
    requirements_chars = min(len(requirements_text), budget - duties_chars)
    return (f'{heading}{duties[:duties_chars]}{separator}{requirements_text[:requirements_chars]}',
            len(duties) > duties_chars or len(requirements_text) > requirements_chars)


def preference_matches(rows, topics):
    """Mark only clauses that contain the user preference. Return the unmatched terms."""
    unmatched = []
    for term in topics:
        escaped = re.escape(term.casefold())
        before = r'(?<![a-z0-9_])' if term[0].isascii() and term[0].isalnum() else ''
        after = r'(?![a-z0-9_])' if term[-1].isascii() and term[-1].isalnum() else ''
        pattern = re.compile(before + escaped + after)
        matched = [row for row in rows if pattern.search(row['quote'].casefold())]
        if not matched:
            unmatched.append(term)
        for row in matched:
            row['user_preferred'] = True
    return unmatched


def selection_priority(row):
    return priority(row), not row.get('user_preferred', False)


def official_reference_targets(rows, jd):
    """Yield qualified official topics and their JD anchors in priority order."""
    # Stable sorting keeps JD order within the same importance and coverage level.
    for row in sorted(rows, key=lambda row: (priority(row), bool(row['candidates']))):
        quote = row['quote']
        for topic in matching_topics(quote, framework_context=jd):
            yield ReferenceTarget(topic, reference_anchor(topic, quote), row['id'])
    if not rows:
        for topic in matching_topics(jd):
            yield ReferenceTarget(topic, reference_anchor(topic, jd))


def requirements(text, topics):
    rows, by_quote = [], {}
    for quote, section, importance, start in _clauses(text):
        existing = by_quote.get(quote)
        source = {'section': section, 'importance': importance, 'start': start, 'end': start + len(quote)}
        if existing:
            if _IMPORTANCE_ORDER[importance] < priority(existing):
                existing.update(source)
            continue
        row = {'id': f'r{len(rows) + 1}', 'quote': quote, **source, 'candidates': {}, 'adjacent': {}}
        by_quote[quote] = row
        rows.append(row)
    query = [(row, keywords(row['quote']) - GENERIC) for row in rows]
    for topic_id, topic in topics.items():
        terms = keywords(f"{topic['title']} {topic['base']}") - GENERIC
        if not terms:
            continue
        title_terms = _title_terms(topic)
        title_raw = _title_raw(topic)
        scored = [(row, terms & required) for row, required in query if terms & required]
        if not scored:
            continue
        origin = (topic.get('bank_item') or {}).get('origin')
        source = ('wiki' if topic.get('wiki')
                  else 'saved_experience' if topic.get('saved_experience')
                  else 'private_bank' if origin == 'private' else 'role_pack')
        core = [(row, common) for row, common in scored if _is_core(common, title_terms)]
        if core:
            best = max((len(_specific(common)), len(common)) for _, common in core)
            picks = [(row, common) for row, common in core
                     if (len(_specific(common)), len(common)) == best]
            if len(picks) == 1:
                picks[0][0]['candidates'][topic_id] = source
            continue
        adjacent = [(row, common) for row, common in scored if _is_adjacent(common, title_raw)]
        if not adjacent:
            continue
        best = max(len(common) for _, common in adjacent)
        picks = [(row, common) for row, common in adjacent if len(common) == best]
        if len(picks) == 1:
            picks[0][0]['adjacent'][topic_id] = source
    return rows


def include_generated(rows, questions, target_kind):
    """Join only unambiguous input anchors and keep older generated topics unchanged."""
    result = [{**row, 'candidates': dict(row['candidates'])} for row in rows]
    for topic_id, topic in question_topics(questions, target_kind).items():
        if wiki := topic.get('wiki'):
            from interview_agent.question_banks.public_sources import topic_key as public_topic_key
            anchor = topic['generated'].get('target_quote')
            requirement_id = topic['generated'].get('target_requirement_id')
            if topic.get('experience_reference'):
                matches = [row for row in result if public_topic_key(row['quote']) == wiki['topic_key']
                           and (not anchor or row['quote'] == anchor)]
            elif requirement_id:
                matches = [row for row in result if row['id'] == requirement_id and anchor
                           and anchor == reference_anchor(wiki['topic_key'], row['quote'])]
            else:
                # Plans frozen before official Wiki targets carried a current JD ID.
                matches = [row for row in result if explicit_topic(row['quote']) == wiki['topic_key']
                           and (not anchor or row['quote'] == anchor)]
            source = 'wiki'
        else:
            anchor = topic['generated']['target_quote']
            requirement_id = topic['generated'].get('target_requirement_id')
            if requirement_id:
                matches = [row for row in result if row['id'] == requirement_id and anchor and anchor in row['quote']]
            else:
                matches = [row for row in result if anchor and row['quote'] == anchor]
                if not matches:
                    matches = [row for row in result if anchor and anchor in row['quote']]
            # A generated question that cites a verified public experience is still a sourced
            # candidate; the wording may be model-organized, but the evidence is not original.
            source = 'public_experience' if topic.get('experience_reference') else 'jd_generated'
        if len(matches) == 1:
            matches[0]['candidates'][topic_id] = source
    return result


def project(rows, questions=()):
    asked = tuple(q for q in questions if not is_familiarity(q))
    return [{'id': row['id'], 'quote': row['quote'],
             **({'section': row['section']} if 'section' in row else {}),
             **({'importance': row['importance']} if 'importance' in row else {}),
             **({'user_preferred': True} if row.get('user_preferred') else {}),
             'planned_sources': list(dict.fromkeys(row['candidates'].values())),
             'adjacent_sources': list(dict.fromkeys((row.get('adjacent') or {}).values())),
             'asked_count': sum(question['topic_id'] in row['candidates'] for question in asked),
             'asked_adjacent_count': sum(question['topic_id'] in (row.get('adjacent') or {})
                                        for question in asked),
             'asked_topic_ids': [question['topic_id'] for question in asked
                                 if question['topic_id'] in row['candidates']],
             'followup_count': sum(question['topic_id'] in row['candidates'] and question.get('kind') == 'probe'
                                   for question in asked)}
            for row in rows]


def planning_requirements(rows):
    selected = sorted(rows, key=lambda row: (*selection_priority(row), bool(row['candidates'])))[:MAX_REQUIREMENT_PREVIEWS]
    remaining_chars = MAX_REQUIREMENT_PREVIEWS * MAX_QUOTE_PREVIEW
    preview = []
    for index, row in enumerate(selected):
        # Give complete shorter clauses to the planner while retaining the total preview budget.
        width = min(2 * MAX_QUOTE_PREVIEW, remaining_chars // (len(selected) - index))
        quote = row['quote'][:width]
        remaining_chars -= len(quote)
        preview.append({'id': row['id'], 'quote': quote,
                        **({'section': row['section']} if 'section' in row else {}),
                        **({'importance': row['importance']} if 'importance' in row else {}),
                        **({'user_preferred': True} if row.get('user_preferred') else {}),
                        'planned_sources': list(dict.fromkeys(row['candidates'].values())),
                        # F07Z-193 review: core clauses without any topic source need a generated
                        # question; preferred clauses stay optional. The planner gets an explicit
                        # flag instead of having to infer it from an empty list.
                        'must_cover': priority(row) == 0 and not row['candidates'],
                        'adjacent_sources': list(dict.fromkeys((row.get('adjacent') or {}).values()))})
    return preview


def next_topics(rows, questions):
    asked = {question['topic_id'] for question in questions}
    return sorted((row for row in rows if row['candidates'] and asked.isdisjoint(row['candidates'])), key=selection_priority)

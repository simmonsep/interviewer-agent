"""Anonymous paired review packets with a private truth mapping.

The two cases of a pair are shown as Left/Right in a seeded random order; the
mapping back to the arm lives only in the private file. The verdict scale is
win / tie / loss / uncertain, and a case whose answer could not be matched to its
question is marked missing and excluded instead of being scored with a fallback.
"""
import json
import random

from .multistage_review import RUBRIC

VERDICTS = ('win', 'tie', 'loss', 'uncertain')


def split_left_right(cases, seed):
    """Order two (or more) case ids as Left/Right deterministically from the seed."""
    items = list(cases)
    if len(items) < 2:
        raise ValueError('pair_needs_two_cases')
    order = list(items)
    random.Random(seed).shuffle(order)
    return {'Left': order[0], 'Right': order[1]}


def pair_sheet(left_right, private_truth, *, missing=(), rubric=None):
    """Blank paired sheet; the private mapping is written separately, never here."""
    positions = ('Left', 'Right')
    sheet = {'schema': 'multistage-pair-v1',
             'allowed_verdicts': list(VERDICTS),
             'cases': {position: {'case': position,
                                  'missing': left_right[position] in set(missing),
                                  'scores': {item: {'score': None, 'reason': ''}
                                             for item in (rubric or RUBRIC)}} for position in positions},
             'verdict': None,
             'note': ''}
    mapping = {'positions': dict(left_right), 'truth': dict(private_truth)}
    return sheet, mapping


def verdict(sheet, value, note=''):
    """Set the overall verdict; a missing case cannot be won or lost."""
    if value not in VERDICTS:
        raise ValueError('unknown_verdict')
    if value in ('win', 'loss') and any(case['missing'] for case in sheet['cases'].values()):
        raise ValueError('missing_case_cannot_be_scored')
    sheet['verdict'] = value
    sheet['note'] = note
    return sheet


def dump(sheet, mapping, directory):
    """Write the public sheet and the private mapping into separate files."""
    from pathlib import Path
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / 'pair-sheet.json').write_text(
        json.dumps(sheet, ensure_ascii=False, indent=2), encoding='utf-8')
    private = directory / 'private'
    private.mkdir(exist_ok=True)
    (private / 'mapping.json').write_text(
        json.dumps(mapping, ensure_ascii=False, indent=2), encoding='utf-8')
    return directory / 'pair-sheet.json', private / 'mapping.json'

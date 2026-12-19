"""Node 4 blind package for the style-profile contrast (off vs on).

Reuses the paired-review batch binding: the two runs are shown as Left/Right in a
seeded order, the truth mapping stays in the private directory, and the sheet
covers the six metrics of the plan's node 4. No model judges its own output.
"""
import json
from pathlib import Path

from interview_agent.evaluation.paired_review import pair_sheet, split_left_right

STYLE_RUBRIC = {
    'answer_continuation': '承接原答：追问是否接住候选人上一条回答的具体内容',
    'diagnostic_value': '诊断价值：题目能否区分会与不会',
    'switch_rationale': '换题合理性：换主题时是否有依据',
    'core_jd_coverage': '核心 JD 覆盖：本场是否覆盖核心要求',
    'repetition': '重复：是否重复已问内容',
    'false_premise': '虚假前提：题面是否把不存在的事实当既定',
}


def build_pair(left, right, *, seed, directory):
    """Write the anonymous pair and the private mapping; return their paths.

    ``left`` / ``right`` are ``{'name': ..., 'markdown': ...}`` of the two runs.
    """
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    order = split_left_right([left['name'], right['name']], seed=seed)
    truth = {left['name']: left['name'], right['name']: right['name']}
    sheet, mapping = pair_sheet(order, truth, rubric=STYLE_RUBRIC)
    by_name = {left['name']: left['markdown'], right['name']: right['markdown']}
    for position in ('Left', 'Right'):
        (directory / f'{position}.md').write_text(by_name[order[position]], encoding='utf-8')
    (directory / 'pair-sheet.json').write_text(
        json.dumps(sheet, ensure_ascii=False, indent=2), encoding='utf-8')
    private = directory / 'private'
    private.mkdir(exist_ok=True)
    (private / 'mapping.json').write_text(
        json.dumps(mapping, ensure_ascii=False, indent=2), encoding='utf-8')
    return {'sheet': directory / 'pair-sheet.json',
            'mapping': private / 'mapping.json',
            'positions': order}

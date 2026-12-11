"""Immutable registered instructions for the answer-to-next-action decision."""

from hashlib import sha256
from types import MappingProxyType

from .followups import ADAPTIVE_VERSION, EXPERIMENTAL_ADAPTIVE_VERSION


INSTRUCTIONS = MappingProxyType({
    ADAPTIVE_VERSION: (
        '\n答后先比较：current_topic.followup_comparison 指出本轮可用的登记追问 ID（题面在 current_topic.questions）'
        '或同一项目未问的方向。能核对 answer.text 里的细节或关键缺口就沿用。'
        '若登记题接不住回答新增的实现、取舍、验证或前提，才用 adaptive_followup 深挖。没有新增线索且不必澄清时，按覆盖换题。'
        '填写本轮 answer_id、逐字 answer_quote 和一句问句。原字段仍选合法备选。'
        '不把假设当经历，不提示答案；遵守覆盖、题量和时间。'
    ),
    EXPERIMENTAL_ADAPTIVE_VERSION: (
        '\n答后选题先看 answer.text 中一个可验证的新线索，例如实现选择、异常现象、矛盾或关键未知。'
        '对照 current_topic.followup_comparison 指向的登记题面或项目方向。'
        '问同一个主题不等于承接原答。登记题若只问通用概念或罗列指标，不能当作已追问具体线索。'
        '能用登记题核对该线索就沿用；否则用 adaptive_followup 问清一个与线索相关的实现、取舍或验证方法。'
        '填本轮 answer_id、逐字 answer_quote 和一句问句，原字段仍选合法备选。'
        '没有具体新线索时，可用登记题澄清必要前提或按覆盖换题。遵守题量、时间和覆盖约束，不提示答案。'
    ),
})


def instruction_sha256(version):
    return sha256(INSTRUCTIONS[version].encode('utf-8')).hexdigest()

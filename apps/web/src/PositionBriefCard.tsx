// F07Z-151: the full brief for the selected position. It renders only what `getPositionBrief`
// derived from the stored snapshot; every requirement keeps its JD quote visible.
import type {PositionBrief} from './positionBrief.ts';

export function PositionBriefCard({brief}: {brief: PositionBrief}) {
  const sourcePreview = brief.sources.slice(0, 2).map(s => `${s.label}：${s.value}`).join(' · ');
  return <div className="d-brief" data-testid="position-brief" aria-label="岗位简报">
    <div className="d-brief-target-bar">
      <div className="d-brief-target-title">
        <span className="tag brand">当前已选</span>
        <h3>{brief.title}</h3>
      </div>
      <div className="d-brief-facts">
        {brief.facts.map(fact => <span key={fact.label}><b>{fact.label}</b>{fact.value}</span>)}
      </div>
    </div>

    {brief.unknowns.length > 0 && <div className="d-brief-notice-strip" data-testid="brief-unknowns" role="note">
      <span className="tag warn">待核验提示</span>
      <span className="d-brief-notice-text">{brief.unknowns.join(' · ')}</span>
    </div>}

    <div className="d-brief-grid">
      <div className="d-sub-box d-brief-section" data-testid="brief-requirements">
        <h4>岗位要求</h4>
        {brief.mustHave.length === 0 && brief.niceToHave.length === 0 &&
          <p className="muted">原文没有可分类的必须项 / 加分项；请展开下方来源与原文查看。</p>}
        {brief.mustHave.length > 0 && <>
          <span className="eyebrow">必须项（你确认过的硬条件）</span>
          <ul>{brief.mustHave.map((line, index) => <li key={`must-${index}`}>
            {line.value}{line.quote && <q>{line.quote}</q>}</li>)}</ul>
        </>}
        {brief.niceToHave.length > 0 && <>
          <span className="eyebrow">原文提到、未声明为必须</span>
          <ul>{brief.niceToHave.map((line, index) => <li key={`nice-${index}`}>
            {line.value}{line.quote && <q>{line.quote}</q>}</li>)}</ul>
          <p className="fine-print">是否属于「必须」由你在目标条件里声明；系统不替你判定。</p>
        </>}
      </div>

      <div className="d-sub-box d-brief-section" data-testid="brief-skills">
        <h4>JD 中出现的技能词</h4>
        {brief.skills.length === 0
          ? <p className="muted">没有匹配到已知技能词；这不代表岗位没有技术要求。</p>
          : <div className="d-brief-chips">
            {brief.skills.map(hit => <span className="tag" key={hit.name} title={hit.quote}>{hit.name}</span>)}
          </div>}
        <p className="fine-print">只做原文词面匹配，不判断熟练度，也不代表你的能力。</p>
      </div>
    </div>

    <details className="d-sub-box d-brief-sources-disclosure" data-testid="brief-sources">
      <summary>
        <span>来源与完整原文</span>
        {sourcePreview && <span className="d-brief-summary-meta">{sourcePreview}</span>}
      </summary>
      <div className="d-brief-sources-body">
        <dl className="d-brief-meta-grid">{brief.sources.map(source => <div key={source.label}>
          <dt>{source.label}</dt><dd>{source.value}</dd></div>)}</dl>
        {(brief.responsibilities || brief.requirements) && <div className="d-brief-split">
          {brief.responsibilities && <div className="d-brief-orig-col"><span className="eyebrow">职责原文</span><p>{brief.responsibilities}</p></div>}
          {brief.requirements && <div className="d-brief-orig-col"><span className="eyebrow">要求原文</span><p>{brief.requirements}</p></div>}
        </div>}
        {brief.rawJd && <div className="d-brief-raw" data-testid="brief-raw-jd">
          <span className="eyebrow">完整 JD 原文</span>
          <p>{brief.rawJd}</p>
        </div>}
        {brief.warnings.length > 0 && <p className="fine-print">原文提示：{brief.warnings.join('；')}</p>}
      </div>
    </details>
  </div>;
}

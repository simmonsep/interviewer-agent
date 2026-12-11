import {useEffect, useRef, useState} from 'react';
import {QuestionBanksPanel} from './QuestionBanksPanel.tsx';
import {ExperiencePreviewPanel} from './ExperiencePreviewPanel.tsx';
import {PublicSourcesPanel} from './PublicSourcesPanel.tsx';
import {InterviewWikiSection} from './InterviewWikiSection.tsx';
import {ConnectorsSection} from './ConnectorsSection.tsx';

export type MaterialsSection = 'banks' | 'wiki' | 'sources';

const EXPERIENCE_CONNECTOR = 'preparation-interview-experiences';

const sourceCards: {id: string; name: string; summary: string; tags: string[]; url: string}[] = [
  {
    id: 'mianstack', name: '面栈',
    summary: '匿名公开目录与游客题块；不需要账号、密码或 Cookie。目录命中后还要读回可见题面才算证据。',
    tags: ['公开预览', '可打开原文'], url: 'https://mianstack.com/interview/',
  },
  {
    id: 'nowcoder', name: '牛客',
    summary: '通过已配置的搜索服务查找公开帖子；只发送岗位类别、招聘类型和技术关键词。',
    tags: ['公开帖子', '需配置搜索 Key'], url: 'https://www.nowcoder.com/interview/center',
  },
  {
    id: 'open-source', name: '开源资料',
    summary: '仅链接或导入明确许可的内容；第三方面经和题集仍适用原出处版权，不随代码仓库改许可。',
    tags: ['仅许可内容'], url: 'https://github.com/didilili/mianstack/blob/main/USAGE.md',
  },
];

/**
 * One mounted surface for question banks, experiences/Wiki and public sources.
 *
 * The rail shortcut and the review Wiki link both land here; only this page keeps the
 * QuestionBanksPanel instance, so bank versions and in-progress training are not mirrored.
 */
export function InterviewMaterialsPanel({onAuthLost, goalId, goalVersion, onPracticeExperience,
  onStarted, focusSection, focusVisit}: {
  onAuthLost: () => void;
  goalId?: string;
  goalVersion?: number;
  onPracticeExperience?: (id: string, scope?: 'prefer' | 'only') => void;
  onStarted?: (sessionId: string) => void;
  focusSection: MaterialsSection;
  focusVisit: number;
}) {
  const [bankRefresh, setBankRefresh] = useState(0);
  const bankSection = useRef<HTMLElement | null>(null);
  const wikiSection = useRef<HTMLElement | null>(null);
  const sourceSection = useRef<HTMLElement | null>(null);
  const bankHeading = useRef<HTMLHeadingElement | null>(null);
  const wikiHeading = useRef<HTMLHeadingElement | null>(null);
  const sourceHeading = useRef<HTMLHeadingElement | null>(null);
  const refs = {banks: [bankSection, bankHeading], wiki: [wikiSection, wikiHeading],
    sources: [sourceSection, sourceHeading]} as const;

  function reveal(section: MaterialsSection, moveFocus = true) {
    const [container, heading] = refs[section];
    container.current?.scrollIntoView({block: 'start'});
    if (moveFocus) heading.current?.focus({preventScroll: true});
  }

  useEffect(() => {
    if (!focusVisit) return;
    const frame = window.requestAnimationFrame(() => {
      // The Wiki section owns its summary focus (and opens the native disclosure).
      reveal(focusSection, focusSection !== 'wiki');
    });
    return () => window.cancelAnimationFrame(frame);
  }, [focusSection, focusVisit]);

  return <div className="d-interview-materials" data-testid="interview-materials">
    <nav className="d-materials-jump" aria-label="面试资料分区">
      <button type="button" onClick={() => reveal('banks')}>题库</button>
      <button type="button" onClick={() => reveal('wiki')}>面经与 Wiki</button>
      <button type="button" onClick={() => reveal('sources')}>外部来源</button>
    </nav>

    <section className="d-materials-section" ref={bankSection} data-testid="banks-pane"
      data-materials-section="banks" aria-labelledby="materials-banks-title">
      <div className="d-materials-head">
        <h2 id="materials-banks-title" tabIndex={-1} ref={bankHeading}>题库</h2>
        <span className="fine-print">内置与个人题库 · 版本锁定 · 导入历史</span>
      </div>
      <p className="hint">管理和导入题库不需要求职目标；「开始笔试」会沿用现有目标与笔试流程。</p>
      <QuestionBanksPanel onAuthLost={onAuthLost} goalId={goalId} goalVersion={goalVersion}
        onStarted={onStarted} refreshToken={bankRefresh}/>
    </section>

    <section className="d-materials-section" ref={wikiSection} data-testid="materials-experience"
      aria-labelledby="materials-experience-title">
      <div className="d-materials-head">
        <h2 id="materials-experience-title" tabIndex={-1} ref={wikiHeading}>面经与 Wiki</h2>
        <span className="fine-print">粘贴或上传个人面经 · 查看已保存来源 · 审阅 Wiki</span>
      </div>
      <p className="hint">面经保存在当前账号；「用这份练」会走现有准备与目标入口。公开片段撤回后不再进入新场。</p>
      <ExperiencePreviewPanel onAuthLost={onAuthLost} onPractice={onPracticeExperience}
        onImported={() => {
          setBankRefresh(value => value + 1);
          window.dispatchEvent(new CustomEvent('py-banks-changed'));
        }}/>
      <PublicSourcesPanel onAuthLost={onAuthLost}/>
      <InterviewWikiSection reveal={focusSection === 'wiki'} revealKey={focusVisit}/>
    </section>

    <section className="d-materials-section" ref={sourceSection} data-testid="materials-sources"
      aria-labelledby="materials-sources-title">
      <div className="d-materials-head">
        <h2 id="materials-sources-title" tabIndex={-1} ref={sourceHeading}>外部来源</h2>
        <span className="fine-print">能力与启用状态以本机配置为准</span>
      </div>
      <p className="hint">只展示真实可用的能力。面栈不提供账号、密码或 Cookie 输入；开源资料只链接明确许可内容。</p>
      <div className="d-source-cards" data-testid="source-cards">
        {sourceCards.map(item => <article className="d-source-card" key={item.id} data-testid={`source-${item.id}`}>
          <div className="d-source-card-head">
            <strong>{item.name}</strong>
            {item.tags.map(tag => <span className="tag" key={tag}>{tag}</span>)}
            <a href={item.url} target="_blank" rel="noopener noreferrer">打开入口 ↗</a>
          </div>
          <p>{item.summary}</p>
        </article>)}
      </div>
      <ConnectorsSection only={[EXPERIENCE_CONNECTOR]}/>
    </section>
  </div>;
}

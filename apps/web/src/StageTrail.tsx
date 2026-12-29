// Multi-stage node 4: the stage trail on the workbench.
//
// Reads the process the account already owns (404 means "no staged practice" and renders
// nothing). Preparing a stage reuses the existing preparation pipeline; skip/retest are the
// only stage mutations. The component never decides the order - the server owns it.
import {useEffect,useState} from 'react';
import {api,post,ApiError} from './api.ts';
import {InfoTip} from './InfoTip.tsx';
import {copyMarkdown,downloadMarkdown,stageReviewMarkdown} from './reviewExport.ts';

export type StageItem={id:string;stage_key:string;ordinal:number;display_name:string;
  assessment_type:string;status:string;stage_goal?:string|null;version:number;
  attempt_count:number;current_attempt?:number|null;preparation_id?:string|null;session_id?:string|null};
export type ProcessItem={id:string;goal_id:string;status:string;template_version:string;
  history_policy:string;version:number;current_stage_key?:string|null;stages:StageItem[]};
type AttemptItem={attempt_no:number;preparation_id?:string|null;session_id?:string|null;
  status:string;completed_at?:string|null;observations?:Record<string,number>;
  observation_items?:{id:string;label:string;summary:string}[];
  stage_dimensions?:Record<string,string>};
type ReviewStage={stage_key:string;ordinal:number;display_name:string;assessment_type:string;
  status:string;stage_goal?:string|null;attempts:AttemptItem[]};
type ProcessReview={id:string;goal_id:string;status:string;stages:ReviewStage[]};

// One line per stage result: what actually happened, never a score.
function reviewLine(stage:ReviewStage):{group:string;text:string}{
  const sessions=stage.attempts.filter(attempt=>attempt.session_id);
  const labels:Record<string,number>={};
  for(const attempt of sessions)for(const [label,count] of Object.entries(attempt.observations??{}))labels[label]=(labels[label]??0)+count;
  const parts=Object.entries(labels).map(([label,count])=>`${label}×${count}`).join('、');
  if(!sessions.length)return {group:'未覆盖',text:`${stage.display_name}：还没有面试记录`};
  if(sessions.length===1)return {group:'单场观察',text:`${stage.display_name}：1 场${parts?`（${parts}）`:''}`};
  return {group:'多场有证据',text:`${stage.display_name}：${sessions.length} 场${parts?`（${parts}）`:''}`};
}

const STATUS_LABEL:Record<string,string>={PENDING:'未开始',READY:'可准备',IN_PROGRESS:'进行中',
  COMPLETED:'已完成',SKIPPED:'已跳过',STOPPED:'已中止'};

export function StageTrail({goalId,onPrepareStage,disabled=false}:{goalId:string;
  /** The parent is busy: a click would be swallowed, so the actions wait instead. */
  disabled?:boolean;
  onPrepareStage?:(stage:StageItem,process:ProcessItem,profile?:'quick'|'full')=>void}){
  const [process,setProcess]=useState<ProcessItem|null>(null);
  const [error,setError]=useState('');
  const [busy,setBusy]=useState(false);
  const [review,setReview]=useState<ProcessReview|null>(null);
 // Default stays quick so a stray click cannot spend a full simulation.
 const [profile,setProfile]=useState<'quick'|'full'>('quick');
  const [reviewError,setReviewError]=useState('');
  const [reviewCopied,setReviewCopied]=useState(false);
  const load=async()=>{
    try{setProcess(await api<ProcessItem>(`/api/career-goals/${goalId}/interview-processes/current`));setError('');}
    catch(e){
      if(e instanceof ApiError&&e.status===404){setProcess(null);setError('');return;}
      setError(e instanceof Error?e.message:'');
    }
  };
  useEffect(()=>{setProcess(null);setError('');void load();},[goalId]);
  if(!process)return error?<p className="fine-print" data-testid="stage-trail-error">{error}</p>:null;
  const act=async(stage:StageItem,action:'skip'|'retest')=>{
    setBusy(true);
    try{
      setProcess(await post<ProcessItem>(
        `/api/career-goals/${goalId}/interview-processes/${stage.stage_key}/action`,
        {expected_version:process.version,action}));
      setError('');
    }catch(e){setError(e instanceof Error?e.message:'');}
    finally{setBusy(false);}
  };
  const done=process.stages.filter(stage=>stage.status==='COMPLETED').length;
  const loadReview=async()=>{
    if(review)return;
    try{setReview(await api<ProcessReview>(`/api/career-goals/${goalId}/interview-processes/current/review`));}
    catch(e){setReviewError(e instanceof Error?e.message:'');}
  };
  const lines=review?review.stages.map(reviewLine):[];
  const groups=['多场有证据','单场观察','未覆盖'];
  return <div className="d-stage-trail" data-testid="stage-trail" aria-label="多阶段练习">
    <div className="d-stage-trail-head">
      <span className="d-stage-trail-meta">
        <strong>多阶段练习</strong>
        <span className="fine-print">{done}/{process.stages.length} · {process.history_policy==='continuous'?'连续训练':'独立评价'}</span>
      </span>
      {/* Default stays quick; a full simulation (12 questions) must be chosen on purpose. */}
      <label className="fine-print d-stage-profile-select">题量
        <select aria-label="题量档位" data-testid="stage-profile" value={profile}
          disabled={busy} onChange={event=>setProfile(event.target.value as 'quick'|'full')}>
          <option value="quick">快速（4 题）</option>
          <option value="full">完整模拟（12 题）</option>
        </select>
      </label>
    </div>
    <ol className="d-stage-list">
      {process.stages.map(stage=><li key={stage.id} className={`d-stage is-${stage.status.toLowerCase()}`}
        data-testid={`stage-${stage.stage_key}`}>
        <span className="d-stage-index" aria-hidden="true">{stage.ordinal}</span>
        <div className="d-stage-body">
          <div className="d-stage-title"><strong>{stage.display_name}</strong>
            <span className={`tag ${stage.status==='COMPLETED'?'done':stage.status==='IN_PROGRESS'?'warn':''}`}>{STATUS_LABEL[stage.status]??stage.status}</span>
            {stage.attempt_count>1&&<span className="fine-print">第 {stage.attempt_count} 次</span>}
            {stage.stage_goal&&<InfoTip text={stage.stage_goal} label={`${stage.display_name} 考察目标`}/>}
          </div>
          <div className="d-stage-actions">
            {['READY','PENDING'].includes(stage.status)&&onPrepareStage&&
              <button type="button" className="primary" disabled={busy||disabled}
                onClick={()=>onPrepareStage(stage,process,profile)}>准备这一面</button>}
            {['READY','PENDING'].includes(stage.status)&&
              <button type="button" className="text-button" disabled={busy||disabled}
                onClick={()=>void act(stage,'skip')}>跳过</button>}
            {['COMPLETED','SKIPPED','STOPPED'].includes(stage.status)&&
              <button type="button" className="secondary" disabled={busy||disabled}
                onClick={()=>void act(stage,'retest')}>复测</button>}
          </div>
        </div>
      </li>)}
    </ol>
    <details className="d-stage-review" data-testid="stage-review" onToggle={event=>{if((event.target as HTMLDetailsElement).open)void loadReview();}}>
      <summary>综合复盘</summary>
      {review&&<div className="d-stage-review-actions">
        <button type="button" className="text-button" data-testid="stage-review-export"
          onClick={()=>downloadMarkdown('stage-review.md',stageReviewMarkdown(review))}>导出 Markdown</button>
        <button type="button" className="text-button" data-testid="stage-review-copy"
          onClick={()=>void copyMarkdown(stageReviewMarkdown(review)).then(ok=>setReviewCopied(ok))}>
          {reviewCopied?'已复制':'复制 Markdown'}</button>
      </div>}
      {reviewError&&<p className="fine-print" role="alert">{reviewError}</p>}
      {!review&&!reviewError&&<p className="fine-print">展开后读取本流程各场结果…</p>}
      {review&&groups.filter(group=>lines.some(line=>line.group===group)).map(group=><div key={group} className="d-stage-review-group">
        <strong>{group}</strong>
        {lines.filter(line=>line.group===group).map((line,index)=>
          <p className="fine-print" key={index}>{line.text}</p>)}
      </div>)}
      {review&&<div className="d-stage-review-evidence">
        {review.stages.map(stage=>stage.attempts.map(attempt=>
          (attempt.observation_items??[]).map(item=>
            <p className="fine-print" key={item.id} data-testid={`review-observation-${item.id}`}>
              {stage.display_name} · 第 {attempt.attempt_no} 次 · {item.label}：{item.summary}
            </p>)))}
        {review.stages.map(stage=>stage.attempts.map(attempt=>
          <p className="fine-print" key={`dims-${stage.stage_key}-${attempt.attempt_no}`}
            data-testid={`stage-dimensions-${stage.stage_key}`}>
            {stage.display_name} · 第 {attempt.attempt_no} 次：
            {Object.entries(attempt.stage_dimensions??{}).map(([name,state])=>
              <span className={`tag ${state==='supported'?'done':''}`} key={name}>
                {name}：{state==='supported'?'有证据':state==='asked_not_supported'?'已问待验证':'未问'}
              </span>)}
          </p>))}
      </div>}
      {review&&<p className="fine-print">按阶段与场次汇总已存观察，不做百分制打分；每条都能回到对应阶段与场次。</p>}
    </details>
    {error&&<p className="fine-print" role="alert">{error}</p>}
  </div>;
}

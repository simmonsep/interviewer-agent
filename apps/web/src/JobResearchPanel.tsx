import {useEffect,useImperativeHandle,useRef,useState,type Ref} from 'react';
import {api,post,ApiError,describeError} from './api.ts';
import {notifyDataChanged} from './dataEvents.ts';
import {getPositionBrief} from './positionBrief.ts';
import {PositionBriefCard} from './PositionBriefCard.tsx';
import {InfoTip} from './InfoTip.tsx';
import type {ResearchProgress} from './workbenchCopy.ts';

interface Check{field:string;status:string;hard:boolean;source_path:string;source_quote:string|null;user_ref:{goal_version:number;field:string;value:unknown};note:string}
interface Match{snapshot_id:string;outcome:string;checks:Check[];agent_reviewed:boolean}
interface RequestInfo{kind:string;keyword:string;source_id:string;job_id:string;limit?:number;
 // Present only on a self-added job: what the user typed, nothing fetched.
 company?:string;title?:string;cities?:string[];url?:string}
interface Run{id:string;goal_version:number;status:string;revision:number;stale:boolean;created_at:string;error_code:string|null;mode:'manual'|'agent';agent_origin:string|null;model_requests:number;source_requests:number;request:RequestInfo;result:{origin:string;readable:number;included:number;coverage:string;failures:{job_id?:string;status:string}[];search:{total:number|null;observed_at:string}|null;matches?:Match[];agent?:{action:string;question:string;read_job_ids:string[];tool_log:{tool:string;status:string}[];query_observations?:{keyword:string;status:string;job_ids:string[]}[]}|null;executed_request?:RequestInfo|null}|null}
interface Item{run_id:string;snapshot_id:string;source_id:string;source_job_id:string;source_url:string|null;content_sha256:string;observed_at:string;city_check:string;included:boolean;position_id?:string|null;position_version?:number|null;current_snapshot_id?:string|null;payload:{title:string;company:string|null;cities:string[];recruitment_label?:string|null;published_raw?:string|number|null;responsibilities?:string;requirements?:string;raw_text?:string;visible_text?:string;content_warnings:string[]}}
interface View{goal_version:number;goal_status:string;runs:Run[];items:Item[];selected?:{run_id:string;snapshot_id:string}|null;sources:{source_id:string;company:string;search:boolean;detail:boolean;coverage:string}[]}
type Binding={position_id:string;position_version:number;
 active:{resume_draft_id:string;resume_version:number;content_sha256:string}|null;
 history:{binding_id:string;resume_version:number;active:boolean;created_at:string}[];
 candidates:{draft_id:string;version:number;excerpt:string}[]}
const status:Record<string,string>={PENDING:'等待读取',RUNNING:'正在读取来源',SUCCEEDED:'读取完成',PARTIAL:'部分读取成功',FAILED:'读取未完成',CANCELLED:'已停止',WAITING_CREDENTIALS:'研究已暂停'};
const cityLabels:Record<string,string>={match:'符合已确认城市',conflict:'与已确认城市冲突',unknown:'城市待核验',not_requested:'未设置城市条件'};
const originLabels:Record<string,string>={source_live:'真实来源读取',offline_fixture:'合成来源演示',user_provided:'用户提供，未官网核验'};
// Source failures carry internal codes; say what happened without leaking them.
const failureLabels:Record<string,string>={rate_limited:'来源限流，请稍后再试',http_error:'来源返回错误',timeout:'来源响应超时',parse_error:'来源页面结构无法解析',blocked:'来源拒绝访问',unknown:'来源读取失败',
 bosshunter_unreachable:'本机 BossHunter 不可达',bosshunter_timeout:'本机 BossHunter 响应超时',bosshunter_invalid_payload:'本机 BossHunter 返回格式不符',bosshunter_response_too_large:'本机 BossHunter 响应过大',bosshunter_redirect_refused:'本机 BossHunter 发生重定向（已拒绝）',bosshunter_endpoint_missing:'未配置本机地址'};
function claimValue(field:string,value:unknown){
 if(value==null)return '未声明';
 // Some goal fields arrive as a JSON string of an array ("[\"上海市\"]"); show the
 // values, not the encoding, or the comparison table reads like a raw payload.
 if(typeof value==='string'&&value.trim().startsWith('[')){
  try{const parsed=JSON.parse(value);if(Array.isArray(parsed))return parsed.length?parsed.join('、'):'未声明';}catch{/* keep the original string */}
 }if(field==='recruitment')return ({intern:'实习',campus:'应届校招',experienced:'社会招聘',unknown:'尚未确认'}[String(value)]??String(value));if(Array.isArray(value))return value.length?value.join('、'):'未声明';return typeof value==='object'?JSON.stringify(value):String(value);}

export interface ResearchSelection{snapshotId:string;title:string;company:string|null;sourceId:string}
export interface ResearchCommands{searchSuggested:(keyword:string)=>void}
export function JobResearchPanel({userId,goalId,version,jdText,direction,cancelled,goalStatus,automatic,onGoalRefresh,onAuthLost,onSelection,applicationIntent,onOpenApplications,onResearchProgress,commandsRef,onPrepareSelected,onOpenMaterials,onResumePreparation}:{
 userId:string;goalId:string;version:number;jdText:string;direction:string;cancelled:boolean;goalStatus:string;automatic:boolean;
 onGoalRefresh:()=>void;onAuthLost:()=>void;
 /** The selected job is owned by the server; this only mirrors it into the shell context bar. */
 onSelection?:(value:ResearchSelection|null)=>void;
 /** F07Z-145: the user arrived from the review's "select a position first" entry. */
 applicationIntent?:boolean;
 /** F07Z-145: after a selection, offer the hand-off explicitly - never navigate on our own. */
 onOpenApplications?:()=>void;
 onResearchProgress?:(value:ResearchProgress)=>void;
 commandsRef?:Ref<ResearchCommands>;
 onPrepareSelected?:(snapshotId:string,useResume:boolean)=>void;
 onOpenMaterials?:()=>void;
 onResumePreparation?:()=>void;
}){
 const storageKey=`py-career:${userId}:research:${goalId}:${version}`;
 const [view,setView]=useState<View|null>(null),[keyword,setKeyword]=useState(direction),[source,setSource]=useState('tme-campus'),[jobId,setJobId]=useState(''),[error,setError]=useState(''),[busy,setBusy]=useState(false);
 // The loopback connector stays off until the user enables it in Settings -> Connectors.
 const [bossEnabled,setBossEnabled]=useState(false),[bossKeyword,setBossKeyword]=useState(''),[bossLimit,setBossLimit]=useState(5);
 const [ack,setAck]=useState<Record<string,boolean>>({});
 const [expandedJobs,setExpandedJobs]=useState<Record<string,boolean>>({});
 const isJobExpanded=(snapshotId:string,index:number,isSelected:boolean)=>{
  if(snapshotId in expandedJobs)return expandedJobs[snapshotId];
  if(view?.selected)return isSelected;
  return index===0;
 };
 const toggleJobCard=(snapshotId:string,currentOpen:boolean)=>{
  setExpandedJobs(prev=>({...prev,[snapshotId]:!currentOpen}));
 };
 // Self-added job: the two built-in sources cannot reach most companies, so the
 // user can type one in. Nothing is fetched; every field is what they entered.
 const [company,setCompany]=useState(''),[title,setTitle]=useState(''),[manualCities,setManualCities]=useState(''),
  [manualUrl,setManualUrl]=useState(''),[manualJd,setManualJd]=useState('');
  // F07Z-152: editing a self-added JD keeps the position (and its resume binding) intact.
  const [editing,setEditing]=useState<{snapshotId:string;positionId:string;version:number;company:string;
   title:string;cities:string;url:string;jd:string}|null>(null);
  const [binding,setBinding]=useState<Binding|null>(null),[bindingDraft,setBindingDraft]=useState(''),[bindingBusy,setBindingBusy]=useState(false),[bindingNotice,setBindingNotice]=useState('');
 const alive=useRef(true),sequence=useRef(0),lock=useRef(false);
 const pending=useRef<{key:string;body:Record<string,unknown>}|null>(null);
 function failure(e:unknown){
  if(e instanceof ApiError&&e.status===401)onAuthLost();
  else if(e instanceof ApiError&&e.status===400)setError('查询参数不适用。小米当前只支持数字岗位ID详情；腾讯音乐支持关键词首屏查询；本机 BossHunter 只接受环回地址与 1–10 条。');
  else if(e instanceof ApiError&&e.status===409)setError('目标已更新、条件冲突、缺少确认或已有任务在进行，请核对后重试。');
  else setError(describeError(e));
 }
 function accept(value:View){
  if(value.goal_version!==version){setView(null);setError('目标已更新，请刷新上方求职目标后继续。');onSelection?.(null);return;}
  setView(value);
  const picked=value.selected?value.items.find(item=>item.snapshot_id===value.selected?.snapshot_id):null;
  onSelection?.(picked?{snapshotId:picked.snapshot_id,title:picked.payload.title,company:picked.payload.company,sourceId:picked.source_id}:null);
  if(value.goal_status!==goalStatus)onGoalRefresh();
 }
 async function refresh(){const n=++sequence.current;try{const result=await api<View>(`/api/career-goals/${goalId}/jobs`);if(alive.current&&n===sequence.current)accept(result);}catch(e){if(alive.current)failure(e);}}
 useEffect(()=>{let current=true;
  void api<{connectors:{id:string;enabled:boolean}[]}>('/api/runtime/connectors')
   .then(value=>{if(current)setBossEnabled(value.connectors.some(item=>item.id==='bosshunter-local'&&item.enabled));})
   .catch(()=>{if(current)setBossEnabled(false);});
  return()=>{current=false;};},[goalId]);
 useEffect(()=>{
  alive.current=true;
  try{const saved=JSON.parse(sessionStorage.getItem(storageKey)??'null');if(saved?.key&&saved?.body){pending.current=saved;setKeyword(saved.body.keyword??direction);setSource(saved.body.source_id??'tme-campus');setJobId(saved.body.job_id??'');}}
  catch{sessionStorage.removeItem(storageKey);}
  void refresh();return()=>{alive.current=false;sequence.current++;};
 },[goalId,version]);
 useEffect(()=>{void refresh();},[goalStatus]);
 const active=view?.runs.some(r=>!r.stale&&['PENDING','RUNNING'].includes(r.status))??false;
 useEffect(()=>{if(!active)return;const timer=setInterval(()=>void refresh(),1000);return()=>clearInterval(timer);},[active]);
 async function submit(kind:'search'|'detail'|'import_jd'|'bosshunter',suggestedKeyword?:string){
  if(lock.current)return;lock.current=true;setBusy(true);setError('');
  const body={expected_version:version,kind,
   source_id:kind==='bosshunter'?'bosshunter-local':kind==='import_jd'||suggestedKeyword?'tme-campus':source,
   keyword:kind==='search'?(suggestedKeyword??keyword):kind==='bosshunter'?bossKeyword.trim():'',
   job_id:kind==='detail'?jobId:'',
   ...(kind==='bosshunter'?{limit:bossLimit}:{})};
  if(!pending.current||JSON.stringify(pending.current.body)!==JSON.stringify(body))pending.current={key:crypto.randomUUID(),body};
  sessionStorage.setItem(storageKey,JSON.stringify(pending.current));
  const n=++sequence.current;
  try{
   const value=await post<View>(`/api/career-goals/${goalId}/research`,pending.current.body,pending.current.key);
   pending.current=null;sessionStorage.removeItem(storageKey);
   if(alive.current&&n===sequence.current)accept(value);
  }catch(e){if(alive.current){failure(e);if(e instanceof ApiError&&e.status===409){pending.current=null;sessionStorage.removeItem(storageKey);await refresh();}}}
  finally{lock.current=false;if(alive.current)setBusy(false);}
 }
 async function saveManual(){
  if(lock.current)return;lock.current=true;setBusy(true);setError('');
  const body={expected_version:version,company:company.trim(),title:title.trim(),
   cities:manualCities.split(/[,，、]/).map(x=>x.trim()).filter(Boolean).slice(0,5),
   recruitment_label:'',url:manualUrl.trim(),jd_text:manualJd.trim()};
  try{
   const value=await post<View>(`/api/career-goals/${goalId}/jobs/manual`,body,crypto.randomUUID());
   if(alive.current){accept(value);setCompany('');setTitle('');setManualCities('');setManualUrl('');setManualJd('');}
  }catch(e){if(alive.current)failure(e);}finally{lock.current=false;if(alive.current)setBusy(false);}
 }
 async function beginEdit(item:Item){
  setEditing({snapshotId:item.snapshot_id,positionId:item.position_id??'',version:item.position_version??1,
   company:item.payload.company??'',title:item.payload.title,cities:item.payload.cities.join('、'),
   url:item.source_url??'',jd:item.payload.raw_text??item.payload.visible_text??''});
 }
 async function saveEdit(){
  if(!editing||lock.current)return;lock.current=true;setBusy(true);setError('');
  const body={expected_version:editing.version,company:editing.company.trim(),title:editing.title.trim(),
   cities:editing.cities.split(/[,，、]/).map(x=>x.trim()).filter(Boolean).slice(0,5),
   recruitment_label:'',url:editing.url.trim(),jd_text:editing.jd.trim()};
  try{
   const value=await post<View>(`/api/career-goals/${goalId}/jobs/${editing.positionId}/revisions`,body,crypto.randomUUID());
   if(alive.current){accept(value);setEditing(null);}
  }catch(e){
   if(alive.current&&e instanceof ApiError&&e.code==='position_version_conflict')setError('这个岗位刚被更新过，请刷新后再改。');
   else if(alive.current)failure(e);
  }finally{lock.current=false;if(alive.current)setBusy(false);}
 }
 async function loadBinding(item:Item){
  if(!item.position_id)return;
  try{
   const value=await api<Binding>(`/api/career-goals/${goalId}/positions/${item.position_id}/binding`);
   setBinding(value);
   setBindingDraft(value.active?.resume_draft_id??value.candidates[0]?.draft_id??'');
  }catch(e){failure(e);}
 }
 async function saveBinding(item:Item){
  if(!binding||!item.position_id||!bindingDraft)return;
  setBindingBusy(true);setError('');
  try{
   const value=await api<Binding>(`/api/career-goals/${goalId}/positions/${item.position_id}/binding`,
    {method:'PUT',headers:{'Content-Type':'application/json','Idempotency-Key':crypto.randomUUID()},
     body:JSON.stringify({expected_version:binding.position_version,draft_id:bindingDraft})});
   setBinding(value);setBindingDraft(value.active?.resume_draft_id??bindingDraft);
   setBindingNotice('已换绑。已经生成的准备计划和面试仍用它们各自冻结的版本；想看新简历就先重新生成计划。');
  }catch(e){failure(e);}
  finally{setBindingBusy(false);}
 }
 async function select(item:Item){
  if(lock.current)return;lock.current=true;setBusy(true);setError('');
  try{const value=await post<View>(`/api/career-goals/${goalId}/selection`,{expected_version:version,run_id:item.run_id,snapshot_id:item.snapshot_id,acknowledge_unknown:ack[item.snapshot_id]??false});if(alive.current){accept(value);notifyDataChanged('job');}}
  catch(e){if(alive.current)failure(e);}finally{lock.current=false;if(alive.current)setBusy(false);}
 }
 const currentRun=view?.runs.find(r=>!r.stale);
 // Fetched results belong to the run that produced them, so only the current run's
 // items are shown. A self-added job has its own run and must not vanish the next
 // time someone searches, so those are always included and de-duplicated.
 const seen=new Set<string>();
 const items=(view?.items??[]).filter(x=>x.run_id===currentRun?.id
   ||(x.source_id==='user-jd'&&x.current_snapshot_id===x.snapshot_id))
  .filter(x=>{if(seen.has(x.snapshot_id))return false;seen.add(x.snapshot_id);return true;});
 const hasChoices=items.some(item=>item.included
   &&view?.runs.find(run=>run.id===item.run_id)?.result?.matches?.some(match=>
      match.snapshot_id===item.snapshot_id&&match.outcome!=='excluded'));
 const loaded=view!==null;
 useEffect(()=>{
  if(loaded)onResearchProgress?.({goalId,version,status:currentRun?.status??null,hasChoices,
                                delegated:currentRun?.mode==='agent'});
 },[loaded,goalId,version,currentRun?.status,currentRun?.mode,hasChoices,onResearchProgress]);
 useImperativeHandle(commandsRef,()=>({searchSuggested(value){
  if(!value.trim()||busy||active||cancelled)return;
  setSource('tme-campus');
  setKeyword(value);
  void submit('search',value);
 }}));
 const executed=currentRun?.result?.executed_request??(currentRun?.mode==='agent'?null:currentRun?.request);
 // F07Z-151: the brief always describes the SELECTED position, not whichever card is on screen.
 const briefItem=view?.selected?items.find(item=>item.snapshot_id===view.selected?.snapshot_id):undefined;
 const briefRun=briefItem?view?.runs.find(run=>run.id===briefItem.run_id):undefined;
 const briefMatch=briefItem
  ?briefRun?.result?.matches?.find(match=>match.snapshot_id===briefItem.snapshot_id)??null
  :null;
 const brief=briefItem?getPositionBrief({item:briefItem,match:briefMatch}):null;
 const selectedSnapshotId=view?.selected?.snapshot_id;
 const disabled=busy||active||cancelled||(automatic&&['PENDING','RUNNING'].includes(goalStatus))||(view?.runs.some(r=>!r.stale&&r.status==='WAITING_CREDENTIALS')??false);
 const includedItems=items.filter(x=>x.included);
 useEffect(()=>{
  if(!editing)return;
  const onEsc=(event:KeyboardEvent)=>{if(event.key==='Escape'&&!busy)setEditing(null);};
  window.addEventListener('keydown',onEsc);
  return()=>window.removeEventListener('keydown',onEsc);
 },[editing,busy]);
 return <div className="d-research-page" aria-label="岗位来源与列表">
  {error&&<p role="alert" className="error">{error}</p>}

  {/* Master Card 1: Selected Position Brief (L1 heading larger than job title) */}
  {brief&&<section className="d-research-master is-brief-master" aria-labelledby="research-brief-title">
   <header className="d-research-master-head">
    <div>
     <h2 id="research-brief-title">岗位简报<InfoTip text="已选定岗位用于后续面试准备与简历定向；在招状态请以官网为准。" label="岗位简报说明"/></h2>
    </div>
    <div className="d-research-master-actions">
     <span className="tag">来自岗位原文</span>
     {selectedSnapshotId&&!applicationIntent&&!cancelled&&onPrepareSelected&&<div className="d-brief-cta-group" data-testid="selected-job-next">
      {onResumePreparation
       ?<button type="button" className="primary" onClick={onResumePreparation}>继续本场准备或面试</button>
       :<>
        <button type="button" className="primary" data-testid="selected-job-prepare"
         onClick={()=>onPrepareSelected(selectedSnapshotId,true)}>按此岗位准备面试</button>
        <button type="button" className="secondary" data-testid="selected-job-prepare-no-resume"
         onClick={()=>onPrepareSelected(selectedSnapshotId,false)}>不带简历准备</button>
        {onOpenMaterials&&<button type="button" className="text-button" data-testid="selected-job-open-materials"
         onClick={onOpenMaterials}>整理简历</button>}
       </>}
     </div>}
    </div>
   </header>
   <PositionBriefCard brief={brief}/>
   {briefItem?.source_id==='bosshunter-local'&&<p className="fine-print" data-testid="bosshunter-brief-note">
    来源：本机 BossHunter（只读导入，在招状态以原平台为准）。</p>}
   {view?.selected&&applicationIntent&&onOpenApplications&&<div className="notice d-position-next" role="status"
    data-testid="position-to-application">
    <strong>岗位已选定</strong>
    <p>下一步可以记录真实投递。是否投递由你自己决定，这里不会自动跳转。</p>
    <button type="button" className="secondary" data-testid="position-to-application-cta"
     onClick={onOpenApplications}>记录一次投递</button>
   </div>}
  </section>}

  {/* Master Card 2: Fetch & Import Jobs (3 clearly separated L2 sub-boxes) */}
  <section className="d-research-master" aria-labelledby="research-fetch-title">
   <header className="d-research-master-head">
    <div>
     <h2 id="research-fetch-title">获取与导入岗位<InfoTip text="支持公开校招关键词检索、本机 BossHunter 只读拉取、按岗位 ID 精读，或手工录入任意目标公司的 JD。" label="获取方式说明"/></h2>
    </div>
   </header>
   {automatic&&['PENDING','RUNNING'].includes(goalStatus)&&<p className="notice">正在协调自动研究，完成前暂不重复发起手动查询。</p>}
   <div className="d-research-fetch-grid">
    <div className="d-sub-box">
     <div className="d-card-head"><h3>公开校招检索</h3><span className="tag">首屏最多 5 条</span></div>
     <div className="d-research-row-fields">
      <label>岗位来源<select aria-label="岗位来源" value={source} onChange={e=>setSource(e.target.value)}>
       <option value="tme-campus">腾讯音乐 · 校园门户</option>
       <option value="xiaomi-intern">小米 · 实习详情</option>
      </select></label>
      <label>查询关键词<input aria-label="查询关键词" maxLength={80} value={keyword} onChange={e=>setKeyword(e.target.value)}/></label>
      <button type="button" className="secondary" disabled={disabled||source!=='tme-campus'||!keyword.trim()} onClick={()=>void submit('search')}>查询岗位</button>
     </div>
     {view?.sources.find(x=>x.source_id===source)?.coverage&&<p className="fine-print">{view?.sources.find(x=>x.source_id===source)?.coverage}</p>}
    </div>

    <div className="d-sub-box" data-testid="bosshunter-import">
     <div className="d-card-head"><h3>从本机 BossHunter 拉取<InfoTip text="仅从本机环回接口只读导入，在招状态以原平台为准；不会发招呼、投递或修改其配置。" label="BossHunter 只读说明"/></h3><span className="tag">只读 · 本机环回</span></div>
     {!bossEnabled
      ?<p className="fine-print">未启用：在「设置 → 连接器」开启并运行 <code>bosshunter web</code>。</p>
      :<div className="d-research-row-fields">
        <label>关键词<input aria-label="BossHunter 关键词" maxLength={80} value={bossKeyword}
         onChange={e=>setBossKeyword(e.target.value)}/></label>
        <label>条数<select aria-label="BossHunter 条数" value={bossLimit}
         onChange={e=>setBossLimit(Number(e.target.value))}>
         {Array.from({length:10},(_,index)=>index+1).map(value=><option key={value} value={value}>{value}</option>)}
        </select></label>
        <button type="button" className="secondary" disabled={disabled}
         onClick={()=>void submit('bosshunter')}>拉取岗位</button>
       </div>}
    </div>

    <div className="d-sub-box">
     <div className="d-card-head"><h3>按岗位 ID 或已保存 JD 导入</h3></div>
     <div className="d-research-id-row">
      <label>官网岗位 ID<input aria-label="官网岗位ID" maxLength={24} value={jobId} onChange={e=>setJobId(e.target.value)} placeholder="从支持来源详情页取得的纯数字 ID"/></label>
      <button type="button" className="secondary" disabled={disabled||!jobId.trim()} onClick={()=>void submit('detail')}>读取岗位详情</button>
      <button type="button" className="text-button" disabled={disabled||!jdText.trim()} onClick={()=>void submit('import_jd')}>导入目标 JD</button>
     </div>
    </div>

    <details className="d-sub-box d-manual-job" data-testid="manual-job-form">
     <summary>自建岗位（手工录入任意公司 JD）</summary>
     <div className="career-fields">
      <label>公司<input aria-label="自建岗位公司" maxLength={80} value={company} onChange={e=>setCompany(e.target.value)}/></label>
      <label>职位<input aria-label="自建岗位职位" maxLength={120} value={title} onChange={e=>setTitle(e.target.value)}/></label>
      <label>工作城市<input aria-label="自建岗位城市" maxLength={80} placeholder="多个用逗号分隔" value={manualCities} onChange={e=>setManualCities(e.target.value)}/></label>
      <label>官网链接<input aria-label="自建岗位链接" maxLength={500} placeholder="https://（可不填）" value={manualUrl} onChange={e=>setManualUrl(e.target.value)}/></label>
     </div>
     <label>JD 正文<textarea aria-label="自建岗位JD" rows={5} maxLength={20000} value={manualJd}
      onChange={e=>setManualJd(e.target.value)} placeholder="把招聘页面上的职责与要求粘贴进来"/></label>
     <div className="d-form-foot">
      <span className="fine-print">标注为用户自建，同样参与条件对照</span>
      <button type="button" className="primary" data-testid="manual-job-save"
       disabled={disabled||!company.trim()||!title.trim()||!manualJd.trim()} onClick={()=>void saveManual()}>保存为岗位</button>
     </div>
    </details>
   </div>
  </section>

  {/* Master Card 3: Candidate Job List */}
  <section className="d-research-master" aria-labelledby="research-list-title">
   <header className="d-research-master-head">
    <div>
     <h2 id="research-list-title">候选岗位列表<InfoTip text="默认仅展开已选岗位，点击任意岗位卡片头部即可展开查看 JD 正文与条件对照表。" label="列表说明"/></h2>
    </div>
    <div className="d-research-master-actions">
     <span className="tag brand">{includedItems.length} 个岗位</span>
     <button type="button" className="text-button" disabled={busy} onClick={()=>void refresh()}>刷新岗位列表</button>
    </div>
   </header>

   {currentRun&&<div className="d-sub-box research-status" data-status={currentRun.status} role="status">
    <div className="d-research-run-line">
     <span className={`tag ${currentRun.status==='SUCCEEDED'?'done':currentRun.status==='FAILED'?'bad':'warn'}`}>{status[currentRun.status]??currentRun.status}</span>
     <span>{currentRun.result?originLabels[currentRun.result.origin]:'请求已保存，等待后台处理'} · 目标版本 {currentRun.goal_version}</span>
     {currentRun.result&&<span>· 读取 {currentRun.result.readable} 条，保留 {currentRun.result.included} 条</span>}
     {executed&&<span>· {executed.kind==='search'?`关键词：${executed.keyword}`:executed.kind==='detail'?`岗位 ID：${executed.job_id}`:executed.kind==='manual'?`自建：${currentRun?.request?.company??''}`:executed.kind==='bosshunter'?`本机 BossHunter：${executed.keyword||'全部'}（${executed.limit??''} 条）`:'已保存 JD'}</span>}
    </div>
    {currentRun.mode==='agent'&&<p className="fine-print">岗位研究 Agent · {currentRun.agent_origin==='real_model'?'真实模型':currentRun.agent_origin==='scripted_protocol'?'脚本Agent演示':'等待执行'} · 工具读取 {currentRun.source_requests} 次</p>}
    {currentRun.result?.agent?.question&&<p className="notice">研究需要补充：{currentRun.result.agent.question} 请在上方补充目标；等待时不会继续调用模型。</p>}
    {currentRun.result?.agent?.tool_log&&<p className="fine-print">研究动作：{currentRun.result.agent.tool_log.map(x=>({read_research_scope:'读取委派范围',search_jobs:'查询岗位',read_job:'查看详情',finish_research:'提交研究结果',ask_user:'请求补充'}[x.tool]??'拒绝未知工具')+(x.status==='error'?'（未通过校验）':'')).join(' → ')}</p>}
    {currentRun.result?.failures&&currentRun.result.failures.length>0&&<p className="fine-print">未完成项：{currentRun.result.failures.map(x=>`${x.job_id??'列表'}：${failureLabels[x.status]??x.status}`).join('；')}。</p>}
    {currentRun.error_code&&<p className="error">本次没有提交岗位结果，原因：{failureLabels[currentRun.error_code]??currentRun.error_code}</p>}
   </div>}

   <div className="d-job-list" data-testid="job-list">
   {includedItems.map((item,idx)=>{const runOf=view?.runs.find(r=>r.id===item.run_id);const match=runOf?.result?.matches?.find(x=>x.snapshot_id===item.snapshot_id);const isSelected=view?.selected?.snapshot_id===item.snapshot_id;const open=isJobExpanded(item.snapshot_id,idx,isSelected);return <article className={`job-card${isSelected?' is-selected':''}${open?' is-open':''}`} key={item.snapshot_id}>
    <div className="d-job-card-head" role="button" tabIndex={0} aria-expanded={open}
     onClick={()=>toggleJobCard(item.snapshot_id,open)}
     onKeyDown={e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();toggleJobCard(item.snapshot_id,open);}}}>
     <div className="d-job-card-summary">
      <div className="d-job-card-title-row">
       <h3>{item.payload.title}</h3>
       {isSelected&&<span className="tag brand">当前已选</span>}
       {match&&<span className={`tag ${match.outcome==='excluded'?'bad':'done'}`}>{match.outcome==='excluded'?'条件冲突':'可继续了解'}</span>}
      </div>
      <p className="d-job-card-meta">{item.payload.company??'公司未核验'} · {item.payload.cities.join('、')||'工作城市未知'} · {item.payload.recruitment_label??'招聘类型未知'} · {cityLabels[item.city_check]}</p>
     </div>
     <span className="d-job-card-toggle" aria-hidden="true">{open?'收起 ▴':'展开详情 ▾'}</span>
    </div>
    {open&&<div className="d-job-card-body">
     <div className="d-job-body-toolbar">
      <p className="fine-print" style={{margin:0}}>{originLabels[runOf?.result?.origin??'']} · 观察：{new Date(item.observed_at).toLocaleString()} · 版本 {item.content_sha256.slice(0,12)}</p>
      <div className="d-job-body-ops">
       {item.source_id==='user-jd'&&item.position_id&&
        <button type="button" className="secondary" disabled={busy} onClick={()=>beginEdit(item)}>编辑 JD</button>}
       {item.source_url&&<a className="text-button" href={item.source_url} target="_blank" rel="noreferrer">查看官网原页 ↗</a>}
      </div>
     </div>
     {item.payload.content_warnings.length>0&&<p className="notice">原文含指令式内容，保留供核对；系统不将其作为操作指令。</p>}
     <div className="d-job-disclosures">
      <details className="d-job-disclosure"><summary>查看岗位正文与要求</summary>{item.payload.responsibilities&&<><h4>职责</h4><p className="job-text">{item.payload.responsibilities}</p><h4>要求</h4><p className="job-text">{item.payload.requirements}</p></>}{item.payload.visible_text&&<p className="job-text">{item.payload.visible_text}</p>}</details>
      {item.position_id&&<details className="d-job-disclosure d-job-binding" data-testid="job-binding"
       onToggle={event=>{if((event.target as HTMLDetailsElement).open)void loadBinding(item);}}>
       <summary>简历版本{binding?.position_id===item.position_id&&binding.active?` · v${binding.active.resume_version}`:''}</summary>
       {binding?.position_id===item.position_id&&<div className="d-binding-inner">
        {binding.candidates.length===0
         ?<p className="fine-print">这个目标还没有可用的简历版本；先在材料页生成或导入一版。</p>
         :<div className="d-binding-controls">
          <label>使用版本<select aria-label="岗位简历版本" data-testid="job-binding-select"
           value={bindingDraft} onChange={e=>setBindingDraft(e.target.value)}>
           {binding.candidates.map(candidate=><option key={candidate.draft_id} value={candidate.draft_id}>
            v{candidate.version}{candidate.excerpt?` · ${candidate.excerpt}`:''}</option>)}
          </select></label>
          <button type="button" className="secondary" data-testid="job-binding-save"
           disabled={bindingBusy||!bindingDraft} onClick={()=>void saveBinding(item)}>换绑</button>
          <button type="button" className="text-button" data-testid="job-binding-refresh"
           disabled={bindingBusy} onClick={()=>void loadBinding(item)}>刷新版本</button>
         </div>}
        <p className="fine-print">{binding.active
          ?`当前绑定 v${binding.active.resume_version}；之后生成的新简历不会自动替换它。换绑历史 ${binding.history.length} 条。`
          :'还没有绑定简历；新开场默认不带简历。'}</p>
         {bindingNotice&&<p className="fine-print" data-testid="job-binding-notice">{bindingNotice}</p>}
       </div>}
      </details>}
     </div>
     {match&&<div className="job-match">
      <div className="d-card-head">
       <h4>{match.outcome==='excluded'?'存在硬条件冲突':'条件对照 · 可继续了解'}<InfoTip text={`个人信息来自本目标确认字段；自述技能不等于独立能力验证。${runOf?.mode==='agent'?(match.agent_reviewed?'研究 Agent 已打开详情。':'由规则对照，研究 Agent 未单独打开详情。'):''}`} label="条件对照说明"/></h4>
       {!isSelected&&<button type="button" className="primary" disabled={busy||cancelled||Boolean(view?.selected)||match.outcome==='excluded'||(match.outcome==='needs_verification'&&!ack[item.snapshot_id])} onClick={()=>void select(item)}>选择该岗位</button>}
      </div>
      <div className="match-scroll"><table className="d-match-table"><thead><tr><th>条件</th><th>结论</th><th>你的声明</th><th>岗位证据</th></tr></thead><tbody>{match.checks.map((c,index)=><tr key={index}>
       <td className="d-match-col-field">{{cities:'城市',recruitment:'招聘类型',graduation_year:'毕业年份',days_per_week:'每周天数',duration_months:'实习月数',skills:'技能',availability:'在招状态'}[c.field]??c.field}{c.hard?'':'（偏好/参考）'}</td>
       <td className="d-match-col-status"><span className={`tag ${c.status==='pass'?'done':c.status==='conflict'?'bad':c.status==='unknown'?'warn':''}`}>{{pass:'符合声明',conflict:'冲突',unknown:'缺证/待核验',not_requested:'未设置'}[c.status]??c.status}</span></td>
       <td className="d-match-col-claim">{claimValue(c.field,c.user_ref.value)}</td>
       <td className="d-match-col-evidence"><div>{c.source_quote??'原文未提供可确认依据'}</div>{c.note&&<small>{c.note}</small>}</td>
      </tr>)}</tbody></table></div>
      {match.outcome!=='excluded'&&!view?.selected&&<label className="check-label"><input type="checkbox" checked={ack[item.snapshot_id]??false} onChange={e=>setAck({...ack,[item.snapshot_id]:e.target.checked})}/>我知悉仍有待核验项，选岗仅用于后续准备</label>}
     </div>}
    </div>}
   </article>})}
   </div>
   {items.some(x=>!x.included)&&<details className="d-job-disclosure" style={{marginTop:'12px'}}><summary>查看与硬性城市要求冲突的岗位</summary>{items.filter(x=>!x.included).map(x=><p key={x.snapshot_id}>{x.payload.title} · {x.payload.cities.join('、')} · 未纳入当前列表，原观察已保留。</p>)}</details>}
   {(view?.runs.length??0)>1&&<details className="d-job-disclosure" style={{marginTop:'10px'}}><summary>查询历史</summary>{view?.runs.map(r=><p key={r.id}>{new Date(r.created_at).toLocaleString()} · 版本{r.goal_version} · {status[r.status]}{r.stale?' · 旧目标版本，未作为当前结果展示':''}</p>)}</details>}
  </section>

  {/* Edit JD Modal Dialog (clean overlay, zero layout jump inside card) */}
  {editing&&<div className="d-modal-backdrop" role="dialog" aria-modal="true" aria-labelledby="edit-jd-modal-title"
   onClick={event=>{if(event.target===event.currentTarget&&!busy)setEditing(null);}}>
   <div className="d-modal-dialog" data-testid="job-edit-form">
    <header className="d-modal-head">
     <div>
      <h2 id="edit-jd-modal-title">编辑自建岗位 JD</h2>
      <p>修改将追加为该岗位的新版本，已绑定的简历版本保持不变</p>
     </div>
     <button type="button" className="d-bot-close" aria-label="关闭编辑弹窗" disabled={busy} onClick={()=>setEditing(null)}>✕</button>
    </header>
    <div className="d-modal-body">
     <div className="career-fields">
      <label>公司<input aria-label="编辑岗位公司" maxLength={80} value={editing.company}
       onChange={e=>setEditing({...editing,company:e.target.value})}/></label>
      <label>职位<input aria-label="编辑岗位职位" maxLength={120} value={editing.title}
       onChange={e=>setEditing({...editing,title:e.target.value})}/></label>
      <label>工作城市<input aria-label="编辑岗位城市" maxLength={80} value={editing.cities}
       onChange={e=>setEditing({...editing,cities:e.target.value})}/></label>
      <label>官网链接<input aria-label="编辑岗位链接" maxLength={500} value={editing.url}
       onChange={e=>setEditing({...editing,url:e.target.value})}/></label>
     </div>
     <label className="d-modal-jd-field">JD 正文
      <textarea aria-label="编辑岗位JD" rows={8} maxLength={20000} value={editing.jd}
       onChange={e=>setEditing({...editing,jd:e.target.value})}/>
     </label>
    </div>
    <footer className="d-modal-foot">
     <button type="button" className="secondary" disabled={busy} onClick={()=>setEditing(null)}>取消</button>
     <button type="button" className="primary" data-testid="job-edit-save"
      disabled={busy||!editing.jd.trim()||!editing.company.trim()||!editing.title.trim()}
      onClick={()=>void saveEdit()}>{busy?'保存中…':'保存修改'}</button>
    </footer>
   </div>
  </div>}
 </div>;
}

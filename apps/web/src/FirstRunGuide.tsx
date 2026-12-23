// First-run guide: three quiet steps while the workbench is empty.
// It hides as soon as a goal has an interview attempt, and the user can dismiss it
// for good; both states are kept out of the workbench's own layout and test ids.
import {useEffect,useState} from 'react';
import {api,ApiError} from './api.ts';

const DISMISS_KEY='py-career:first-run-guide-dismissed';

function dismissed():boolean{
 try{return localStorage.getItem(DISMISS_KEY)==='1';}catch{return false;}
}

export function FirstRunGuide({goalId,onOpenSettings,onOpenResearch,onOpenInterview}:{
 goalId?:string|null;
 onOpenSettings?:()=>void;onOpenResearch?:()=>void;onOpenInterview?:()=>void;
}){
 const [hidden,setHidden]=useState(dismissed);
 const [started,setStarted]=useState(false);
 useEffect(()=>{
  if(!goalId){setStarted(false);return;}
  let alive=true;
  void api<{stages:{status:string;attempts?:unknown[]}[]}>(
   `/api/career-goals/${goalId}/interview-processes/current`)
   .then(value=>{if(!alive)return;
    setStarted(value.stages.some(stage=>(stage.attempts?.length??0)>0
     ||['IN_PROGRESS','COMPLETED'].includes(stage.status)));})
   .catch(error=>{if(!alive)return;
    // 404 means "no staged practice yet": that is the empty state this card is for.
    setStarted(!(error instanceof ApiError&&error.status===404));});
  return()=>{alive=false;};
 },[goalId]);
 if(hidden||started)return null;
 const close=()=>{setHidden(true);try{localStorage.setItem(DISMISS_KEY,'1');}catch{/* storage may be blocked */}};
 return <section className="d-first-run" data-testid="first-run-guide" aria-label="第一次使用引导">
  <header className="d-first-run-head">
   <div><span className="eyebrow">第一次使用</span><h2>三步开始</h2></div>
   <button type="button" className="text-button" data-testid="first-run-dismiss"
    onClick={close}>以后再说</button>
  </header>
  <ol className="d-first-run-steps">
   <li>
    <strong>① 确认模型 / 演练模式</strong>
    <p>默认是演练模式，不调用大模型；需要真实模型时在设置里开启。</p>
    {onOpenSettings&&<button type="button" className="text-button" onClick={onOpenSettings}>打开设置</button>}
   </li>
   <li>
    <strong>② 选定或粘贴目标岗位与简历</strong>
    <p>在岗位研究里选一个岗位，或直接粘贴 JD；简历在材料页导入或生成。</p>
    {onOpenResearch&&<button type="button" className="text-button" onClick={onOpenResearch}>去岗位研究</button>}
   </li>
   <li>
    <strong>③ 开启 3 题快速体验</strong>
    <p>准备好后开场，先用 3 题快速体验走一遍完整流程。</p>
    {onOpenInterview&&<button type="button" className="text-button" onClick={onOpenInterview}>去准备 / 开场</button>}
   </li>
  </ol>
 </section>;
}

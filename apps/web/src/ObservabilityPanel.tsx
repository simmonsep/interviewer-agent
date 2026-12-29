import {useCallback,useEffect,useState} from 'react';
import {api,describeError} from './api.ts';
import {InfoTip} from './InfoTip.tsx';
import {
 abnormalShare,buildTimelineTicks,buildWaterfallRows,costFromNano,formatCostCny,
 formatDurationMs,formatTokens,type TraceDetail,type TraceList,type TraceSpan,type UsageView,
} from './observabilityView.ts';

// Settings -> 可观测性与用量. Everything is read-only and comes from the local
// observability API; nothing here calls a model or leaves this machine.
const spanLabel=(span:TraceSpan)=>span.event_name??span.tool_name??span.stage??'span';
const promptLabel=(span:TraceSpan)=>span.prompt_id
 ?`${span.prompt_id}@v${span.prompt_version??'?'}${span.prompt_sha256?` · ${span.prompt_sha256}`:''}`
 :'';

function Waterfall({detail}:{detail:TraceDetail}){
 const [expanded,setExpanded]=useState<Record<string,boolean>>({});
 const rows=buildWaterfallRows(detail.spans,detail.trace.duration_ms);
 const ticks=buildTimelineTicks(detail.trace.duration_ms);
 const tokens=detail.spans.reduce((sum,span)=>sum+(span.input_tokens??0)+(span.output_tokens??0),0);
 const toolCalls=detail.spans.filter(span=>span.tool_name).length;
 const repairs=detail.spans.reduce((sum,span)=>sum+(span.repair_attempt??0),0);
 const prompts=[...new Set(detail.spans.map(promptLabel).filter(Boolean))];
 return <div className="d-obs-waterfall" data-testid="obs-waterfall">
  <div className="d-obs-summary" data-testid="obs-trace-summary">
   <span>总耗时 <strong>{formatDurationMs(detail.trace.duration_ms)}</strong></span>
   <span>Token <strong>{formatTokens(tokens)}</strong></span>
   <span>工具调用 <strong>{toolCalls}</strong></span>
   <span>Repair <strong>{repairs}</strong></span>
   <span>Prompt 版本 <strong>{prompts.length?prompts.join(' · '):'未登记'}</strong></span>
  </div>
  <div className="d-obs-ticks" aria-hidden="true">
   {ticks.map(tick=><span key={tick.ms} style={{left:`${tick.pct}%`}}>{tick.label}</span>)}
  </div>
  <ol className="d-obs-rows">
   {rows.map(row=>{
    const span=row.span;const open=expanded[span.span_id]??false;
    return <li key={span.span_id} className="d-obs-row" data-status={span.status??'unset'}>
     <button type="button" className="d-obs-row-head" aria-expanded={open}
      onClick={()=>setExpanded(previous=>({...previous,[span.span_id]:!open}))}>
      <span className="d-obs-name" style={{paddingLeft:`${row.depth*14}px`}}>
       {row.depth>0&&<span aria-hidden="true">└ </span>}{spanLabel(span)}
       {span.tool_name&&<span className="tag">{span.tool_name}</span>}
       {span.status==='error'&&<span className="tag bad">错误</span>}
       {span.reason_code&&<span className="fine-print">{span.reason_code}</span>}
      </span>
      <span className="d-obs-time tabular">{formatDurationMs(span.duration_ms)} · +{formatDurationMs(span.offset_ms??0)}</span>
     </button>
     <div className="d-obs-track" aria-hidden="true">
      <span className={`d-obs-bar${span.status==='error'?' is-error':''}`}
       style={{left:`${row.leftPct}%`,width:`${row.widthPct}%`}}/>
     </div>
     {open&&<dl className="d-obs-detail">
      <dt>stage</dt><dd>{span.stage??'未记录'}</dd>
      <dt>tool_arg_keys</dt><dd>{span.tool_arg_keys?.length?span.tool_arg_keys.join(', '):'无'}</dd>
      <dt>context_bytes</dt><dd>{span.context_bytes??'未记录'}</dd>
      <dt>reason_code</dt><dd>{span.reason_code??'无'}</dd>
      <dt>model</dt><dd>{span.model??'未记录'}</dd>
      <dt>tokens</dt><dd>{formatTokens((span.input_tokens??0)+(span.output_tokens??0))}</dd>
     </dl>}
    </li>;
   })}
  </ol>
  {rows.length===0&&<p className="muted">这条 Trace 没有 Span。</p>}
 </div>;
}

export function ObservabilityPanel(){
 const [usage,setUsage]=useState<UsageView|null>(null);
 const [traces,setTraces]=useState<TraceList|null>(null);
 const [filter,setFilter]=useState<'all'|'error'>('all');
 const [detail,setDetail]=useState<TraceDetail|null>(null);
 const [error,setError]=useState('');
 const [busy,setBusy]=useState(false);

 const load=useCallback(async()=>{
  setBusy(true);setError('');
  try{
   const [usageValue,tracesValue]=await Promise.all([
    api<UsageView>('/api/observability/usage'),
    api<TraceList>(`/api/observability/traces?limit=30&status=${filter}`),
   ]);
   setUsage(usageValue);setTraces(tracesValue);
   if(tracesValue.items.length>0){
    const firstId=tracesValue.items[0].trace_id;
    setDetail(current=>current&&tracesValue.items.some(item=>item.trace_id===current.trace.trace_id)?current:null);
    api<TraceDetail>(`/api/observability/traces/${firstId}`).then(value=>{
     setDetail(current=>current??value);
    }).catch(()=>{});
   }else{setDetail(null);}
  }catch(e){setError(describeError(e));}
  finally{setBusy(false);}
 },[filter]);
 useEffect(()=>{void load();},[load]);

 async function openTrace(traceId:string){
  setBusy(true);setError('');
  try{setDetail(await api<TraceDetail>(`/api/observability/traces/${traceId}`));}
  catch(e){setError(describeError(e));setDetail(null);}
  finally{setBusy(false);}
 }
 const summary=usage?.summary;

 return <section className="d-set-group" data-testid="observability-panel" aria-label="可观测性与用量">
  <header className="d-card-head">
   <h3>可观测性与用量<InfoTip text="本地只读数据：聚合本机 Trace 文件与你自己的模型调用账本，不外发任何内容。" label="数据来源说明"/></h3>
   <button type="button" className="text-button" disabled={busy} onClick={()=>void load()}
    data-testid="obs-refresh">刷新</button>
  </header>
  {error&&<p className="error" role="alert" data-testid="obs-error">{error}</p>}

  <div className="d-obs-kpis" data-testid="obs-kpis">
   <div className="d-card"><span className="eyebrow">累计调用</span><strong className="d-num">{summary?formatTokens(summary.total_calls):'—'}</strong></div>
   <div className="d-card"><span className="eyebrow">累计 Token</span><strong className="d-num">{summary?formatTokens(summary.total_tokens):'—'}</strong></div>
   <div className="d-card"><span className="eyebrow">累计费用</span><strong className="d-num">{summary?formatCostCny(summary.total_cost_cny):'—'}</strong></div>
   <div className="d-card"><span className="eyebrow">异常 / 重试占比</span><strong className="d-num">{summary?abnormalShare(summary):'—'}</strong>
    {summary&&<small className="fine-print">失败 {summary.failed} · 未知 {summary.unknown_calls}</small>}</div>
  </div>

  <div className="d-card" data-testid="obs-traces">
   <div className="d-card-head"><h4>Agent 执行链路追踪</h4>
    <div className="d-obs-actions">
     <select aria-label="Trace 状态筛选" data-testid="obs-status-filter" value={filter}
      onChange={event=>{setFilter(event.target.value as 'all'|'error');setDetail(null);}}>
      <option value="all">全部</option>
      <option value="error">仅失败</option>
     </select>
     <button type="button" className="text-button" disabled={busy} onClick={()=>void load()}>刷新</button>
    </div>
   </div>
   {traces&&!traces.trace_enabled&&<p className="fine-print" data-testid="obs-trace-disabled">
    追踪文件未开启：设置 INTERVIEW_AGENTOPS=1 并启动服务后，这里会出现历史 Trace。</p>}
   {traces&&traces.items.length===0&&<p className="muted" data-testid="obs-empty">
    {filter==='error'?'没有失败的 Trace。':'还没有可显示的 Trace；先跑一场面试或练习。'}</p>}
   {traces&&traces.items.length>0&&<ul className="d-obs-trace-list">
    {traces.items.map(item=><li key={item.trace_id}>
     <button type="button" className={`d-obs-trace${detail?.trace.trace_id===item.trace_id?' is-active':''}`}
      onClick={()=>void openTrace(item.trace_id)}>
      <span className={`tag ${item.status==='error'?'bad':'done'}`}>{item.status==='error'?`失败 ${item.error_count}`:'成功'}</span>
      <span className="d-num d-num-sm">{item.trace_id.slice(0,12)}</span>
      <span>{new Date(item.start_ms).toLocaleString()}</span>
      <span className="fine-print">{formatDurationMs(item.duration_ms)} · {item.spans} spans · {item.stages.join(' → ')}</span>
     </button>
    </li>)}
   </ul>}
   {detail?<Waterfall detail={detail}/>
    :traces&&traces.items.length>0&&<p className="fine-print">点击一条 Trace 查看瀑布流甘特图。</p>}
  </div>

  <div className="d-card" data-testid="obs-models">
   <div className="d-card-head"><h4>多模型性能与成本对比</h4></div>
   {usage&&usage.by_model.length===0
    ?<p className="muted">还没有模型调用记录。</p>
    :<div className="match-scroll"><table className="d-match-table">
      <thead><tr><th>模型</th><th>调用数</th><th>成功率</th><th>平均延迟</th><th>P50</th><th>P95</th><th>平均 Token</th><th>总费用</th></tr></thead>
      <tbody>{(usage?.by_model??[]).map(item=><tr key={item.model}>
       <td>{item.model}</td><td>{item.calls}</td>
       <td>{item.calls?`${Math.round(item.succeeded/item.calls*100)}%`:'—'}</td>
       <td>{formatDurationMs(item.avg_latency_ms)}</td><td>{formatDurationMs(item.p50_latency_ms)}</td>
       <td>{formatDurationMs(item.p95_latency_ms)}</td><td>{formatTokens(item.avg_tokens)}</td>
       <td>{formatCostCny(costFromNano(item.total_cost_nano))}</td>
      </tr>)}</tbody></table></div>}
  </div>

  <div className="d-card" data-testid="obs-prompts">
   <div className="d-card-head"><h4>已注册 Prompt 版本</h4></div>
   <div className="match-scroll"><table className="d-match-table">
    <thead><tr><th>prompt_id</th><th>version</th><th>sha256</th><th>说明</th></tr></thead>
    <tbody>{(usage?.prompts??[]).map(item=><tr key={item.prompt_id}>
     <td>{item.prompt_id}</td><td>v{item.version}</td>
     <td className="d-num d-num-sm">{item.sha256}</td><td>{item.description}</td>
    </tr>)}</tbody></table></div>
  </div>
 </section>;
}

import {useCallback,useEffect,useState} from 'react';
import {ApiError,api,describeError} from './api.ts';

// Settings -> 连接器. Each read-only connector has an independent opt-in.
type Item={topic_id:string;title:string;url:string};
type SearchProvider={id:string;label:string;endpoint:string;key_source:'vault'|'environment'|'missing'};
type SearchSettings={provider:string;vault_available:boolean;providers:SearchProvider[]};
type SearchUpdate={provider:string;endpoint:string;api_key?:string;clear_key?:boolean};
type BaseUrlSettings={base_url:string;default_base_url:string;loopback_only:boolean;stores_credentials:boolean};
type StyleMode='off'|'shadow'|'on';
type PolicyView={style_profile_mode:StyleMode;style_profile_modes:{id:StyleMode;label:string}[];style_profile_note:string};
type Connector={id:string;label:string;description:string;data_scope:string;domains:string[];
 enabled:boolean;items?:Item[];search_settings?:SearchSettings;base_url_settings?:BaseUrlSettings};
type Listing={connectors:Connector[];storage:string};
type CheckResult={url:string;status:'ok'|'not_found'|'unreachable'|'error'|'blocked';
 http_status:number|null;final_url:string|null;title:string;reason:string|null;checked_at:string};

const connectorErrorText:Record<string,string>={
 connector_disabled:'这个连接器还没启用，先打开开关再核验。',
 reference_url_not_allowed:'只允许题库自带的官方网址（https + 白名单域名）。',
 connector_unknown:'未知的连接器。',
 experience_search_endpoint_not_allowed:'该搜索地址尚未在本机设置中授权。',
 experience_search_key_invalid:'搜索 Key 格式无效，请检查空格或换行。',
 experience_search_key_vault_unavailable:'系统凭据库不可写。请用本机进程环境配置搜索 Key。',
 bosshunter_endpoint_not_loopback:'只允许本机环回地址：http://127.0.0.1:<端口> 或 http://localhost:<端口>。',
 bosshunter_unreachable:'本机 BossHunter 不可达：请先在本机运行 bosshunter web。',
 bosshunter_timeout:'本机 BossHunter 响应超时，请确认它仍在运行。',
 bosshunter_invalid_payload:'本机 BossHunter 返回的不是约定 JSON，请核对版本与接口。',
 bosshunter_response_too_large:'本机 BossHunter 响应过大，已拒绝读取。',
 bosshunter_redirect_refused:'本机地址发生了重定向，出于安全已拒绝。',
 agent_policy_style_mode_invalid:'实验设置取值无效，请选择关闭、仅记录建议或启用。',
};
const statusText:Record<CheckResult['status'],string>={
 ok:'可以打开',not_found:'链接不存在（404/410）',unreachable:'网络不可达，未核验',
 error:'服务端返回错误，未核验',blocked:'地址不在白名单，已拒绝',
};

function explain(error:unknown):string{
 if(error instanceof ApiError&&connectorErrorText[error.code])return connectorErrorText[error.code];
 return describeError(error);
}

const keyLabels={vault:'已保存到系统凭据库',environment:'已由本机环境配置',missing:'未配置 Key'};

function ExperienceSearchSettings({config,disabled,onSave}:{
 config:SearchSettings;disabled:boolean;onSave:(value:SearchUpdate)=>void;
}){
 const [selected,setSelected]=useState(config.provider);
 const [key,setKey]=useState('');
 const choice=config.providers.find(item=>item.id===selected);
 function save(clear=false){
  if(!choice)return;
  onSave({provider:choice.id,endpoint:choice.endpoint,...(clear?{clear_key:true}:{api_key:key})});
  setKey('');
 }
 return <form className="d-connector-items" data-testid="connector-experience-settings"
  onSubmit={event=>{event.preventDefault();save();}}>
  <label className="d-set-row">
   <span>搜索服务</span>
   <select value={choice?.id??''} disabled={disabled} onChange={event=>{setSelected(event.target.value);setKey('');}}>
    {!choice&&<option value="">请选择可用服务</option>}
    {config.providers.map(item=><option key={item.id} value={item.id}>{item.label}</option>)}
   </select>
  </label>
  {choice&&<>
   <p className="fine-print">{choice.endpoint} · {keyLabels[choice.key_source]}</p>
   {config.vault_available?<label className="d-set-row">
    <span>搜索 API Key</span>
    <input type="password" value={key} autoComplete="off" maxLength={400} disabled={disabled}
     placeholder={choice.key_source==='missing'?'输入你的搜索 Key':'留空沿用已配置的 Key'}
     onChange={event=>setKey(event.target.value)}/>
   </label>:<p className="fine-print">请在运行工作台的本机环境中配置搜索 Key。</p>}
  </>}
  <div className="d-set-actions">
   <button type="submit" className="secondary" disabled={disabled||!choice}>保存搜索配置</button>
   {choice?.key_source==='vault'&&<button type="button" className="text-button" disabled={disabled}
    onClick={()=>save(true)}>清除已保存的 Key</button>}
  </div>
 </form>;
}

type BossCheck={base_url:string;status:string;version:string|null;observed_at:string};

function BossHunterSettings({config,disabled,onSave,onCheck,checked}:{
 config:BaseUrlSettings;disabled:boolean;onSave:(value:string)=>void;onCheck:()=>void;checked?:BossCheck;
}){
 const [value,setValue]=useState(config.base_url);
 return <form className="d-connector-items" data-testid="connector-bosshunter-settings"
  onSubmit={event=>{event.preventDefault();onSave(value.trim());}}>
  <label className="d-set-row">
   <span>本机地址</span>
   <input aria-label="BossHunter 本机地址" value={value} maxLength={200} disabled={disabled}
    placeholder={config.default_base_url} onChange={event=>setValue(event.target.value)}/>
  </label>
  <p className="fine-print">只接受 127.0.0.1 / localhost 的 http 地址；不保存 API Key 或 Cookie。</p>
  <div className="d-set-actions">
   <button type="submit" className="secondary" disabled={disabled} data-testid="bosshunter-save">保存地址</button>
   <button type="button" className="text-button" disabled={disabled} onClick={onCheck}
    data-testid="bosshunter-check">测试连接</button>
  </div>
  {checked&&<p className={checked.status==='ok'?'fine-print':'error'} role={checked.status==='ok'?undefined:'alert'}
   data-testid="bosshunter-check-result">
   {checked.status==='ok'?`连接正常${checked.version?` · 版本 ${checked.version}`:''}`:'连接失败'}</p>}
 </form>;
}

export function ConnectorsSection({only,exclude=[]}:{only?:string[];exclude?:string[]}={}){
 const [listing,setListing]=useState<Listing|null>(null);
 const [results,setResults]=useState<Record<string,CheckResult>>({});
 const [bossChecks,setBossChecks]=useState<Record<string,BossCheck>>({});
 const [policy,setPolicy]=useState<PolicyView|null>(null);
 const [styleMode,setStyleMode]=useState<StyleMode>('off');
 const [busy,setBusy]=useState<string>('');
 const [error,setError]=useState('');

 const load=useCallback(async()=>{
  try{setListing(await api<Listing>('/api/runtime/connectors'));}catch(e){setError(explain(e));}
 },[]);
 useEffect(()=>{void load();},[load]);
 useEffect(()=>{let current=true;
  void api<PolicyView>('/api/runtime/agent-policy')
   .then(value=>{if(current){setPolicy(value);setStyleMode(value.style_profile_mode);}})
   .catch(()=>{});
  return()=>{current=false;};
 },[]);

 async function toggle(connector:Connector){
  setBusy(connector.id);setError('');
  try{
   setListing(await api<Listing>(`/api/runtime/connectors/${connector.id}`,
    {method:'PUT',body:JSON.stringify({enabled:!connector.enabled})}));
  }catch(e){setError(explain(e));}
  finally{setBusy('');}
 }

 async function run(item:Item){
  setBusy(item.url);setError('');
  try{
   const value=await api<CheckResult>('/api/runtime/connectors/reference-check',
    {method:'POST',body:JSON.stringify({url:item.url})});
   setResults(previous=>({...previous,[item.url]:value}));
  }catch(e){setError(explain(e));}
  finally{setBusy('');}
 }

 async function saveSearch(value:SearchUpdate){
  setBusy('experience-search');setError('');
  try{
   setListing(await api<Listing>('/api/runtime/connectors/experience-search/settings',
    {method:'PUT',body:JSON.stringify(value)}));
  }catch(e){setError(explain(e));}
  finally{setBusy('');}
 }

 async function saveBossHunter(value:string){
  setBusy('bosshunter-local');setError('');
  try{
   setListing(await api<Listing>('/api/runtime/connectors/bosshunter/settings',
    {method:'PUT',body:JSON.stringify({base_url:value})}));
  }catch(e){setError(explain(e));}
  finally{setBusy('');}
 }

 async function checkBossHunter(){
  setBusy('bosshunter-local');setError('');
  try{
   const value=await api<BossCheck>('/api/runtime/connectors/bosshunter/check',{method:'POST'});
   setBossChecks(previous=>({...previous,'bosshunter-local':value}));
  }catch(e){setError(explain(e));}
  finally{setBusy('');}
 }

 async function saveStyleMode(){
  setBusy('style-profile');setError('');
  try{
   const value=await api<PolicyView>('/api/runtime/agent-policy',
    {method:'PUT',body:JSON.stringify({style_profile_mode:styleMode})});
   setPolicy(value);setStyleMode(value.style_profile_mode);
  }catch(e){setError(explain(e));}
  finally{setBusy('');}
 }
 const savedStyle=policy?.style_profile_mode??'off';
 const styleOptions=policy?.style_profile_modes??[
  {id:'off',label:'关闭'},{id:'shadow',label:'仅记录建议（shadow）'},{id:'on',label:'启用加权与模板（on）'}];

 const singleOnly=only?.length===1;
 return <section className={`d-set-group${singleOnly?' is-single-connector':''}`} data-testid="connectors-section">
  {!singleOnly&&<h2>连接器</h2>}
  {!only&&<div className="d-card" data-testid="style-profile-beta">
   <div className="d-card-head"><h3>面经出题形式参考（Beta）</h3>
    <span className={`tag ${savedStyle==='off'?'':'done'}`}>
     {savedStyle==='off'?'已关闭':savedStyle==='shadow'?'仅记录建议':'已启用'}</span></div>
   <p className="fine-print">
    {policy?.style_profile_note??'实验功能：按公开面经统计的常见问法小幅排序并提示追问模板，不携带任何第三方原帖正文，随时可关闭回退。'}
   </p>
   <label className="d-set-row"><span>模式</span>
    <select aria-label="面经出题形式参考模式" data-testid="style-profile-mode" disabled={busy!==''}
     value={styleMode} onChange={event=>setStyleMode(event.target.value as StyleMode)}>
     {styleOptions.map(item=><option key={item.id} value={item.id}>{item.label}</option>)}
    </select></label>
   <div className="d-set-actions">
    <button type="button" className="secondary" data-testid="style-profile-save"
     disabled={busy!==''||styleMode===savedStyle} onClick={()=>void saveStyleMode()}>保存实验设置</button>
   </div>
  </div>}
  {listing&&listing.connectors.filter(connector=>!exclude.includes(connector.id)&&(!only||only.includes(connector.id))).map(connector=><div key={connector.id} className="d-card"
    data-testid={`connector-${connector.id}`}>
   <div className="d-card-head">{singleOnly?<h2>{connector.label}</h2>:<h3>{connector.label}</h3>}
    <span className={`tag ${connector.enabled?'done':'bad'}`}>{connector.enabled?'已启用':'未启用'}</span></div>
   <p className="fine-print">{connector.description}</p>
   <p className="fine-print" data-testid="connector-data-scope">{connector.data_scope}</p>
   <div className="d-set-row"><span>允许的域名</span><span className="val d-num d-num-sm">
    {connector.domains.join(' · ')}</span></div>
   <div className="d-set-actions">
    <button type="button" className="secondary" disabled={busy!==''}
     onClick={()=>void toggle(connector)} data-testid={`connector-toggle-${connector.id}`}>
     {connector.enabled?'关闭连接器':'启用连接器'}</button>
   </div>
   {connector.search_settings&&<ExperienceSearchSettings key={connector.search_settings.provider}
    config={connector.search_settings} disabled={busy!==''} onSave={value=>void saveSearch(value)}/>}
   {connector.base_url_settings&&<BossHunterSettings key={connector.base_url_settings.base_url}
    config={connector.base_url_settings} disabled={busy!==''}
    onSave={value=>void saveBossHunter(value)} onCheck={()=>void checkBossHunter()}
    checked={bossChecks[connector.id]}/>}
   {connector.enabled&&connector.items&&connector.items.length>0&&
    <div className="d-connector-items" data-testid="connector-items">
     {connector.items.map(item=>{
      const result=results[item.url];
      return <div className="d-set-row" key={item.topic_id}>
       <span>{item.title}</span>
       <span className="val">
        {result&&<span className={`tag ${result.status==='ok'?'done':'bad'}`}
          data-testid={`connector-result-${item.topic_id}`}>{statusText[result.status]}
          {result.http_status?` (${result.http_status})`:''}</span>}
        <a href={item.url} target="_blank" rel="noopener noreferrer">官方文档 ↗</a>
        <button type="button" className="text-button" disabled={busy!==''}
         onClick={()=>void run(item)} data-testid={`connector-check-${item.topic_id}`}>核验</button>
       </span></div>;
     })}
    </div>}
  </div>)}
  {error&&<p className="error" role="alert" data-testid="connectors-error">{error}</p>}
 </section>;
}

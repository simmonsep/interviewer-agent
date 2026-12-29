import {useRef,useState} from 'react';
import {api,ApiError,describeError} from './api.ts';
import {notifyDataChanged} from './dataEvents.ts';
import {backupErrorText,buildBackupFilename,formatImportSummary,type ImportSummary} from './backupView.ts';

// Settings -> 数据与备份. Export downloads the 4A backup document; import merges it
// back (existing rows are skipped, never overwritten) and then reloads the workbench.
export function DataBackupPanel(){
 const fileInput=useRef<HTMLInputElement|null>(null);
 const [busy,setBusy]=useState(false);
 const [notice,setNotice]=useState('');
 const [error,setError]=useState('');

 function failure(e:unknown){
  if(e instanceof ApiError&&e.status===401){setError(backupErrorText({code:'authentication_required'}));return;}
  if(e instanceof ApiError&&['backup_too_large','backup_invalid_json','backup_schema_invalid'].includes(e.code)){
   setError(backupErrorText(e));return;
  }
  setError(describeError(e));
 }

 async function exportBackup(){
  if(busy)return;
  setBusy(true);setError('');setNotice('');
  try{
   const value=await api<Record<string,unknown>>('/api/account/backup/export');
   const blob=new Blob([JSON.stringify(value,null,2)],{type:'application/json;charset=utf-8'});
   const url=URL.createObjectURL(blob);
   const link=document.createElement('a');
   link.href=url;link.download=buildBackupFilename();
   document.body.appendChild(link);link.click();link.remove();
   URL.revokeObjectURL(url);
   setNotice('已导出备份文件：只含你的个人数据，不含任何 API Key 或账号密码。');
  }catch(e){failure(e);}
  finally{setBusy(false);}
 }

 async function importBackup(event:React.ChangeEvent<HTMLInputElement>){
  const file=event.target.files?.[0];event.target.value='';
  if(!file||busy)return;
  setBusy(true);setError('');setNotice('');
  try{
   let payload:unknown;
   try{payload=JSON.parse(await file.text());}
   catch{setError(backupErrorText(new SyntaxError('invalid')));return;}
   const result=await api<ImportSummary>('/api/account/backup/import',
    {method:'POST',body:JSON.stringify(payload)});
   setNotice(formatImportSummary(result));
   // The restored rows belong to this account now: let every panel re-read them.
   notifyDataChanged('goal');
  }catch(e){failure(e);}
  finally{setBusy(false);}
 }

 return <section className="d-set-group" data-testid="data-backup-panel">
  <h3>数据与备份</h3>
  <p className="hint">备份文件只包含你自己的求职目标、材料、题库、Wiki 和复盘记录；不含 API Key、账号密码或系统配置。</p>
  <div className="d-set-actions">
   <button type="button" className="secondary" data-testid="backup-export" disabled={busy}
    onClick={()=>void exportBackup()}>导出个人数据备份（JSON）</button>
   <button type="button" className="secondary" data-testid="backup-import" disabled={busy}
    onClick={()=>fileInput.current?.click()}>从备份文件恢复</button>
   <input ref={fileInput} type="file" accept=".json,application/json" hidden
    aria-label="选择备份文件" data-testid="backup-file" onChange={event=>void importBackup(event)}/>
  </div>
  <p className="fine-print">从备份恢复是安全合并：已存在的记录会自动跳过，不覆盖你现在的数据；最大 10 MiB。</p>
  {notice&&<p className="fine-print" role="status" data-testid="backup-notice">{notice}</p>}
  {error&&<p className="error" role="alert" data-testid="backup-error">{error}</p>}
 </section>;
}

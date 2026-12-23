import {useEffect, useRef, useState, type FormEvent} from 'react';
import {api, ApiError, describeError, post} from './api.ts';
import type {BankRole} from './qbankTemplate.ts';

interface ExperienceQuestion {question: string; quote: string; start: number; kind: 'explicit' | 'reported'}

interface ExperiencePreview {
  preview_id: string;
  source_sha256: string;
  source_text: string;
  questions: ExperienceQuestion[];
  overlong_questions: number;
  import_id: string | null;
  use_for_training: boolean;
}

interface ExperienceImport {
  import_id: string;
  banks: {bank_id: string; name: string; item_count: number}[];
  questions: ExperienceQuestion[];
}
interface ExperienceSource {import_id: string; label: string; role: BankRole; question_count: number}
interface SavedExperience {preview_id: string; label: string; question_count: number; use_for_training: boolean}

const endpoint = '/api/question-banks/experience-previews';
const importEndpoint = '/api/question-banks/experience-imports';
const maxCharacters = 20_000;
const maxImportQuestions = 400;

export function ExperiencePreviewPanel({onAuthLost, onImported, onPractice}: {
  onAuthLost: () => void;
  onImported: () => void;
  onPractice?: (id: string, scope?: 'prefer' | 'only') => void;
}) {
  const [text, setText] = useState('');
  const [preview, setPreview] = useState<ExperiencePreview | null>(null);
  const [imported, setImported] = useState<ExperienceImport | null>(null);
  const [sources, setSources] = useState<ExperienceSource[]>([]);
  const [saved, setSaved] = useState<SavedExperience[]>([]);
  const [role, setRole] = useState<BankRole>('ai-application');
  const [excluded, setExcluded] = useState<number[]>([]);
  const [edits, setEdits] = useState<Record<number, string>>({});
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [settingUse, setSettingUse] = useState(false);
  const [error, setError] = useState('');
  const pendingKey = useRef<string | null>(null);
  const confirmKey = useRef<string | null>(null);
  const length = Array.from(text).length;
  const tooLong = length > maxCharacters;
  const selection = (preview?.questions ?? []).filter(item => !excluded.includes(item.start));
  const invalidSelection = selection.some(item => {
    const question = (edits[item.start] ?? item.question).trim();
    return !question || Array.from(question).length > 1000;
  });

  useEffect(() => {
    const request = new AbortController();
    setLoading(true);
    Promise.all([
      api<ExperiencePreview | null>(`${endpoint}/latest`, {signal: request.signal}),
      api<{imports: ExperienceSource[]}>(importEndpoint, {signal: request.signal}),
      api<{items: SavedExperience[]}>(endpoint, {signal: request.signal}),
    ]).then(async ([preview, sources, saved]) => {
      const receipt = preview?.import_id
        ? await api<ExperienceImport>(`${importEndpoint}/${preview.import_id}`, {signal: request.signal})
        : null;
      if (!request.signal.aborted) {
        setPreview(preview);
        setImported(receipt);
        setSources(sources.imports);
        setSaved(saved.items);
      }
    }).catch(error => {
      if (request.signal.aborted) return;
      if (error instanceof ApiError && error.status === 401) onAuthLost();
      else setError(describeError(error));
    }).finally(() => {
      if (!request.signal.aborted) setLoading(false);
    });
    return () => request.abort();
  }, [onAuthLost]);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (saving || confirming || loading || tooLong || !text.trim()) return;
    setSaving(true);
    setError('');
    pendingKey.current ??= crypto.randomUUID();
    try {
      const result = await post<ExperiencePreview>(endpoint, {source_text: text, use_for_training: true}, pendingKey.current);
      setPreview(result);
      setImported(null);
      setExcluded([]);
      setEdits({});
      confirmKey.current = null;
      setText('');
      pendingKey.current = null;
      setSaved((await api<{items: SavedExperience[]}>(endpoint)).items);
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) onAuthLost();
      else if (error instanceof ApiError && error.code === 'experience_preview_limit') setError('已达到面经预览保存上限。');
      else if (error instanceof ApiError && (error.status === 400 || error.status === 413)) {
        setError('请检查面经是否为空、过长或含不可读字符。');
      }
      else setError(describeError(error));
    } finally {
      setSaving(false);
    }
  }

  async function setUse(id: string, enabled: boolean) {
    if (settingUse || saving || confirming) return;
    setSettingUse(true);
    setError('');
    try {
      const value = await api<ExperiencePreview>(`${endpoint}/${id}/training`, {
        method: 'PATCH', body: JSON.stringify({enabled}),
      });
      setPreview(current => current?.preview_id === id ? {...current, use_for_training: value.use_for_training} : current);
      setSaved(previous => previous.map(item => item.preview_id === id
        ? {...item, use_for_training: value.use_for_training} : item));
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) onAuthLost();
      else setError(describeError(error));
    } finally {
      setSettingUse(false);
    }
  }

  async function confirm(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!preview || imported || loading || saving || confirming || invalidSelection
        || !selection.length || selection.length > maxImportQuestions) return;
    setConfirming(true);
    setError('');
    confirmKey.current ??= crypto.randomUUID();
    try {
      const receipt = await post<ExperienceImport>(`${endpoint}/${preview.preview_id}/commit`, {
        source_sha256: preview.source_sha256, role,
        questions: selection.map(item => ({
          start: item.start,
          ...(edits[item.start] === undefined ? {} : {question: edits[item.start].trim()}),
        })),
      }, confirmKey.current);
      setImported(receipt);
      setSources(current => current.some(item => item.import_id === receipt.import_id) ? current : [
        {import_id: receipt.import_id, label: receipt.banks[0].name.split(' (', 1)[0],
          role, question_count: receipt.questions.length}, ...current,
      ]);
      onImported();
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) onAuthLost();
      else if (error instanceof ApiError && error.code === 'question_bank_limit') {
        setError('剩余题库名额不足。可以减少本次选中的题目后重试。');
      } else if (error instanceof ApiError && error.code === 'experience_preview_already_confirmed') {
        setError('这份预览已在其他页面确认。刷新后可以查看结果。');
      } else if (error instanceof ApiError && (error.status === 400 || error.status === 413)) {
        setError('请检查选题和修改内容。每道题需包含 1 到 1,000 字符。');
      } else setError(describeError(error));
    } finally {
      setConfirming(false);
    }
  }

  const previous = sources.filter(item => item.import_id !== imported?.import_id);
  return <>
    <form onSubmit={submit}>
      <label htmlFor="experience-text">粘贴面经</label>
      <textarea id="experience-text" className="d-json" value={text} disabled={saving || confirming}
        onChange={event => {setText(event.target.value); pendingKey.current = null;}} />
      {tooLong && <p role="alert">原文超过 20,000 字符，请选择要整理的段落。</p>}
      <div className="d-form-foot">
        <span className="muted">{length} / 20,000 字符</span>
        <button className="secondary" disabled={loading || saving || confirming || tooLong || !text.trim()}>
          {saving ? '正在整理…' : '保存并整理面经'}
        </button>
      </div>
    </form>
    <p className="fine-print">提交后保存在当前账号，相关问题可用于普通训练。</p>
    {error && <p role="alert">{error}</p>}
    {preview && <div className="d-preview" aria-label="面经整理预览">
      <p role="status">{imported
        ? `已导入 ${imported.questions.length} 道题，共 ${imported.banks.length} 个题库。`
        : `已保存，识别到 ${preview.questions.length} 道候选题。`}</p>
      <label><input type="checkbox" checked={preview.use_for_training} disabled={settingUse || saving || confirming}
        onChange={event => void setUse(preview.preview_id, event.target.checked)} />用于普通训练匹配</label>
      {preview.questions.length === 0 && <p>没有识别出明确的问题，可以核对下方原文。</p>}
      {preview.overlong_questions > 0 && <p>{preview.overlong_questions} 个过长问句保留在原文中。</p>}
      {imported ? <details>
        <summary>查看已入库题目与出处</summary>
        <ol>{imported.questions.map(item => <li key={item.start}>
          {item.question}<details><summary>出处</summary><p>{item.quote}</p></details>
        </li>)}</ol>
      </details> : preview.questions.length > 0 && <form onSubmit={confirm}>
        <label htmlFor="experience-role">适用训练角色</label>
        <select id="experience-role" value={role} disabled={saving || confirming} onChange={event => {
          setRole(event.target.value as BankRole);
          confirmKey.current = null;
        }}>
          <option value="ai-application">AI 应用 / Agent</option><option value="general">通用 / 自建岗位</option>
          <option value="java-backend">Java 后端</option>
        </select>
        <ol>{preview.questions.map((item, index) => {
          const removed = excluded.includes(item.start);
          return <li key={item.start}>
            {edits[item.start] ?? item.question}
            {item.kind === 'reported' && <small>（转述）</small>}
            {removed && <small>（已移除）</small>}
            <details>
              <summary>出处与修改</summary>
              <p>{item.quote}</p>
              <label><input type="checkbox" checked={!removed} disabled={saving || confirming} onChange={() => {
                setExcluded(current => removed ? current.filter(start => start !== item.start) : [...current, item.start]);
                confirmKey.current = null;
              }} />保留第 {index + 1} 题</label>
              <label>修改第 {index + 1} 题<textarea disabled={removed || saving || confirming}
                value={edits[item.start] ?? item.question} onChange={event => {
                  setEdits(current => ({...current, [item.start]: event.target.value}));
                  confirmKey.current = null;
                }} /></label>
            </details>
          </li>;
        })}</ol>
        {invalidSelection && <p role="alert">请检查所选题目，每道题需包含 1 到 1,000 字符。</p>}
        {selection.length > maxImportQuestions && <p role="alert">每次最多导入 400 道，请减少所选题目。</p>}
        <div className="d-form-foot">
          <span className="muted">已选 {selection.length} 道{selection.length > 20
            ? `，自动分成 ${Math.ceil(selection.length / 20)} 个题库` : ''}</span>
          <button className="primary" disabled={loading || saving || confirming || invalidSelection
            || !selection.length || selection.length > maxImportQuestions}>
            {confirming ? '正在整理…' : '整理为独立题库'}
          </button>
        </div>
      </form>}
      {imported && onPractice && <><button type="button" className="primary" data-testid="experience-practice"
        onClick={() => onPractice(imported.import_id)}>用这份面经练习</button>
        <button type="button" className="text-button" data-testid="experience-practice-only"
          onClick={() => onPractice(imported.import_id, 'only')}>只考这份（不补题）</button></>}
      <details><summary>粘贴的原文</summary><p style={{whiteSpace: 'pre-wrap'}}>{preview.source_text}</p></details>
    </div>}
    {saved.some(item => item.preview_id !== preview?.preview_id) && <details>
      <summary>管理已保存的面经</summary>
      <ul>{saved.filter(item => item.preview_id !== preview?.preview_id).map(item => <li key={item.preview_id}>
        <label><input type="checkbox" checked={item.use_for_training} disabled={settingUse || saving || confirming}
          onChange={event => void setUse(item.preview_id, event.target.checked)} />
          {item.label} · {item.question_count} 道候选题
        </label>
      </li>)}</ul>
    </details>}
    {previous.length > 0 && onPractice && <details>
      <summary>历史面经</summary>
      <ul>{previous.map(item => <li key={item.import_id}>
        {item.label} · {item.role === 'java-backend' ? 'Java 后端' : 'AI 应用 / Agent'} · {item.question_count} 道
        <button type="button" className="text-button" onClick={() => onPractice(item.import_id)}>用这份面经练习</button>
      </li>)}</ul>
    </details>}
  </>;
}

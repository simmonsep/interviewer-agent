import {useEffect, useState, type FormEvent} from 'react';
import {api, ApiError, describeError, post} from './api.ts';

interface PublicSource {
  id: string;
  title: string;
  url: string;
  excerpt: string;
  topic_key: string;
  fetched_at: string;
  withdrawn: boolean;
  catalog_id?: string;
  catalog_url?: string;
  read_url?: string;
}

interface WikiDraft {id: string; version: number; status: string}

const sourcesEndpoint = '/api/question-banks/public-sources';
const wikiDrafts = '/api/runtime/interview-wiki/drafts';
const emptyDraft = {title: '', question: '', probe: '', kind: 'scenario', difficulty: 'intermediate', quote: ''};

export function PublicSourcesPanel({onAuthLost}: {onAuthLost: () => void}) {
  const [items, setItems] = useState<PublicSource[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState('');
  const [editing, setEditing] = useState<string | null>(null);
  const [draft, setDraft] = useState(emptyDraft);
  const [notice, setNotice] = useState('');

  const load = () => {
    setLoading(true);
    api<{items: PublicSource[]}>(sourcesEndpoint)
      .then(value => setItems(value.items))
      .catch(error => {
        if (error instanceof ApiError && error.status === 401) onAuthLost();
        else setError(describeError(error));
      })
      .finally(() => setLoading(false));
  };

  useEffect(load, []);

  const withdraw = async (id: string) => {
    setBusy(id);
    setError('');
    try {
      await post(sourcesEndpoint + `/${id}/withdraw`, {});
      setItems(value => value.filter(item => item.id !== id));
      if (editing === id) setEditing(null);
      setNotice('已撤回；新场不再读取该片段。');
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) onAuthLost();
      else setError(describeError(error));
    } finally {
      setBusy('');
    }
  };

  const startEditing = (source: PublicSource) => {
    setEditing(source.id);
    setNotice('');
    setError('');
    setDraft({...emptyDraft, title: source.title.slice(0, 80),
      question: source.excerpt.slice(0, 120), quote: source.excerpt.slice(0, 240)});
  };

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!editing) return;
    setBusy(editing);
    setError('');
    try {
      const created = await post<WikiDraft>(wikiDrafts, {...draft, source_id: editing});
      setNotice(`已生成待审核 Wiki 草稿 v${created.version}；请在 Wiki 审核区发布。`);
      setEditing(null);
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) onAuthLost();
      else setError(describeError(error));
    } finally {
      setBusy('');
    }
  };

  return <details className="d-preview" data-testid="public-sources">
    <summary>已保存的公开面经（{items.length}）</summary>
    {loading && <p className="muted">正在读取…</p>}
    {error && <p role="alert">{error}</p>}
    {notice && <p role="status">{notice}</p>}
    {!loading && !items.length && <p className="muted">还没有已保存的公开片段。普通训练检索到并核验后会自动保存。</p>}
    <ul>{items.map(source => <li key={source.id} style={{marginBottom: 12}}>
      <div><strong>{source.title || source.url}</strong></div>
      <div className="muted" style={{wordBreak: 'break-all'}}>{source.url}</div>
      {source.catalog_url&&<div className="fine-print" style={{wordBreak: 'break-all'}}>
        面栈目录 · <a href={source.catalog_url} target="_blank" rel="noopener noreferrer">聚合页</a>
        {source.read_url&&<> · <a href={source.read_url} target="_blank" rel="noopener noreferrer">读取的游客题块</a></>}
        {' '}· 片段按候选人自述处理
      </div>}
      <p style={{whiteSpace: 'pre-wrap'}}>{source.excerpt}</p>
      <button type="button" className="text-button" disabled={busy === source.id}
        onClick={() => void withdraw(source.id)}>撤回</button>
      <button type="button" className="text-button" disabled={busy === source.id}
        onClick={() => startEditing(source)}>整理为 Wiki 草稿</button>
      {editing === source.id && <form onSubmit={submit} style={{marginTop: 8}}>
        <label>标题<input value={draft.title} maxLength={80} required
          onChange={event => setDraft({...draft, title: event.target.value})}/></label>
        <label>主问题<textarea value={draft.question} maxLength={400} required
          onChange={event => setDraft({...draft, question: event.target.value})}/></label>
        <label>追问<textarea value={draft.probe} maxLength={400}
          onChange={event => setDraft({...draft, probe: event.target.value})}/></label>
        <label>逐字引文<textarea value={draft.quote} maxLength={240} required
          onChange={event => setDraft({...draft, quote: event.target.value})}/></label>
        <label>题型<select value={draft.kind}
          onChange={event => setDraft({...draft, kind: event.target.value})}>
          <option value="scenario">场景</option><option value="knowledge">知识</option>
        </select></label>
        <label>难度<select value={draft.difficulty}
          onChange={event => setDraft({...draft, difficulty: event.target.value})}>
          <option value="foundation">基础</option><option value="intermediate">中等</option>
          <option value="advanced">进阶</option>
        </select></label>
        <button className="primary" disabled={busy === source.id}>生成待审核草稿</button>
      </form>}
    </li>)}</ul>
  </details>;
}

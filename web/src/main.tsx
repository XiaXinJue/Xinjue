import React, { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { Conversation, Logo, Modal } from "./Conversation";
import { api, sourceText, type Entry, type Job, type Mode, type Read, type Session } from "./api";
import { parseDocumentPath } from "./documentPath";
import {VoiceInput, uploadImage} from "./media";
import "./style.css";
import { CodingTasks } from "./CodingTasks";

type Source = { title: string; range: string; text?: string; error?: string };

function basename(path: string) { return path.split(/[\\/]/).filter(Boolean).pop() || path; }
function reason(e: unknown) { return e instanceof Error ? e.message : "连接失败"; }
const dateFormat = new Intl.DateTimeFormat("zh-CN", { month:"numeric",day:"numeric",hour:"2-digit",minute:"2-digit" });

function App() {
  const [entries, setEntries] = useState<Entry[]>([]);
  const [session, setSession] = useState<Session | null>(null);
  const [mode, setMode] = useState<Mode>("chat");
  const [webSearch, setWebSearch] = useState(false);
  const [thinking, setThinking] = useState(false);
  const [imageId,setImageId]=useState<string|null>(null);
  const picker=useRef<HTMLInputElement>(null);
  const [draft, setDraft] = useState("");
  const [wait, setWait] = useState(true);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState("");
  const [fileDialog, setFileDialog] = useState(false);
  const [file, setFile] = useState("");
  const [fileError, setFileError] = useState("");
  const [source, setSource] = useState<Source | null>(null);
  const [editing, setEditing] = useState<Entry | null>(null);
  const [name, setName] = useState("");
  const [trashRows, setTrashRows] = useState<Entry[] | null>(null);
  const [manageError, setManageError] = useState("");
  const [menu, setMenu] = useState(false);
  const [away, setAway] = useState(false);
  const scroll = useRef<HTMLDivElement>(null);
  const follow = useRef(true);
  const editor = useRef<HTMLTextAreaElement>(null);
  const lock = useRef(false);
  const viewRevision = useRef(0);
  const sourceRequest = useRef<AbortController | null>(null);
  const pending = !!session?.job && !session.job.done;
  const busy = wait || pending;
  const sid = session?.id;
  const jid = pending ? session?.job?.id : undefined;

  function accept(next: Session) {
    viewRevision.current++;
    setSession(next);
    sessionStorage.setItem("xinjue-session", next.id);
    localStorage.setItem("xinjue-session", next.id);
    const first = next.messages.find(m => m.role === "user");
    if (first) sessionStorage.setItem("title:"+next.id, first.text.trim().slice(0,32));
  }
  function chooseMode(value: Mode) {
    setMode(value);
    if (sid) sessionStorage.setItem("mode:"+sid, value);
  }
  function edit(value: string) {
    setDraft(value);
    if (sid) sessionStorage.setItem("draft:"+sid, value);
  }
  async function list() { const rows = await api<Entry[]>("sessions"); setEntries(rows); return rows; }
  async function act(action: () => Promise<void>, onError = setError) {
    if (lock.current) return;
    lock.current = true; setWait(true); onError("");
    try { await action(); } catch (e) { onError(reason(e)); }
    finally { lock.current = false; setWait(false); }
  }
  function closeSource() { sourceRequest.current?.abort(); setSource(null); }
  async function open(id?: string) {
    const next = await api<Session>(id ? "sessions/" + id : "sessions", id ? undefined : {});
    const savedMode = sessionStorage.getItem("mode:"+next.id);
    setMode(savedMode === "chat" || savedMode === "work" ? savedMode : next.mode);
    setImageId(sessionStorage.getItem("image:"+next.id));
    accept(next); follow.current = true; setAway(false); setMenu(false);
    setDraft(sessionStorage.getItem("draft:"+next.id) || "");
    closeSource(); setFileDialog(false);
    if (!id) await list();
  }
  function start() {
    void act(async () => {
      const rows = await list();
      const saved = sessionStorage.getItem("xinjue-session") || localStorage.getItem("xinjue-session");
      await open(rows.find(r => r.session_id === saved)?.session_id || rows[0]?.session_id);
    });
  }
  useEffect(() => { start(); }, []);
  useEffect(() => {
    if (!jid || !sid) return;
    const stream = new EventSource("/api/jobs/" + jid + "/events");
    let live = true;
    async function refresh(jobError = "") {
      const revision = viewRevision.current;
      try {
        const next = await api<Session>("sessions/" + sid);
        if (!live || viewRevision.current !== revision) return;
        accept(next); setError(jobError);
        if (!next.job || next.job.done) { stream.close(); await list(); }
      } catch (e) { if (live) setError(reason(e)); }
    }
    stream.onmessage = event => {
      const job: Job = JSON.parse(event.data);
      if (job.done) void refresh(job.error);
      else { setError(""); setSession(s => s?.id === sid && s?.job?.id === jid ? { ...s, job } : s); }
    };
    stream.onerror = () => { if (live) void refresh(); };
    return () => { live = false; stream.close(); };
  }, [jid, sid]);
  useLayoutEffect(() => {
    const node = scroll.current;
    if (node && follow.current) node.scrollTop = node.scrollHeight;
  }, [sid, session?.messages.length, session?.job?.partial, pending, sending]);
  useLayoutEffect(() => {
    const node = editor.current;
    if (node) { node.style.height = "auto"; node.style.height = Math.min(node.scrollHeight, 140) + "px"; }
  }, [draft]);
  useEffect(() => {
    if (!menu) return;
    const escape = (e: KeyboardEvent) => { if (e.key === "Escape") setMenu(false); };
    window.addEventListener("keydown",escape); return () => window.removeEventListener("keydown",escape);
  }, [menu]);
  const read = useCallback(async (i: number, j: number, ref: Read) => {
    if (!sid) return;
    sourceRequest.current?.abort();
    const controller = new AbortController(); sourceRequest.current = controller;
    const base = {title:ref.path,range:"第 "+ref.start_line+"–"+ref.end_line+" 行"};
    setSource(base);
    try {
      const turn = session?.messages[i]?.turn_id;
      const data = await sourceText(sid, turn, i, j, controller.signal);
      if (!controller.signal.aborted) setSource({...base,text:data.text});
    } catch (e) { if (!controller.signal.aborted) setSource({...base,error:reason(e)}); }
  }, [sid, session?.messages]);

  function imageDraft(key:string|null) {
    setImageId(key);
    if(sid){if(key)sessionStorage.setItem("image:"+sid,key);else sessionStorage.removeItem("image:"+sid);}
  }
  function attach(file?:File){
    if(sid && file && mode==="chat")void act(async()=>imageDraft(await uploadImage(sid,file)));
  }
  function send(input = draft, continueFrom?: string) {
    const image = mode==="chat" ? imageId : null;
    const text = input.trim() || (image ? "请描述这张图片。" : "");
    if (!session || wait || lock.current || !text) return;
    const initial = session;
    follow.current = true; setAway(false); setSending(true);
    setSession({...initial,messages:[...initial.messages,{role:"user",text,mode}]});
    edit("");
    void act(async () => {
      try {
        await api<Job>("sessions/"+sid+"/messages",{text,mode,image_id:image,continue_from:continueFrom,web_search:mode==="chat" && webSearch,thinking:mode==="chat" && thinking});
        if(image)imageDraft(null);
        accept(await api<Session>("sessions/"+sid));
      } catch (e) {
        // An interrupted POST response may already have started the task.
        const actual = await api<Session>("sessions/"+sid).catch(() => null);
        if (actual) accept(actual); else setSession(initial);
        const priorTurns = new Set(initial.messages.map(m => m.turn_id));
        if (actual?.messages.some(m => m.role === "user" && m.text === text && m.mode === mode && m.turn_id && !priorTurns.has(m.turn_id))) return;
        if (continueFrom) throw e;
        const restore = [text, sessionStorage.getItem("draft:"+sid)].filter(Boolean).join("\n");
        edit(restore); throw e;
      } finally { setSending(false); }
    });
  }
  async function changeFile(path: string | null) {
    accept(await api<Session>("sessions/"+sid+"/document",{path}));
    setFileDialog(false); setFile(""); setError("");
  }
  function showEditor(row: Entry) {
    setName(row.title || sessionStorage.getItem("title:"+row.session_id) || "");
    setManageError(""); setEditing(row);
  }
  async function manage(row: Entry, action: "rename" | "trash" | "restore") {
    await api("sessions/"+row.session_id+"/"+action, action === "rename" ? {title:name.trim()} : {});
    const rows = await list();
    if (action === "trash" && row.session_id === sid) {
      setSession(null);
      await open(rows[0]?.session_id);
    }
    if (action === "restore") setTrashRows(await api<Entry[]>("trash"));
    setEditing(null);
  }
  async function stopChat() {
    if (jid) await api<Job>("jobs/" + jid + "/stop", {});
  }
  const active = session?.job;
  const messages = session?.messages ?? [];
  const lastAnswer = messages.at(-1);
  const failedQuestion = messages.at(-2);
  const brief = !failedQuestion?.continue_from && lastAnswer?.document_issue === "output_limit" && failedQuestion?.role === "user" &&
    failedQuestion.document?.path === session?.document && failedQuestion.turn_id === lastAnswer.turn_id
    ? "请在 300 字以内简要回答以下问题，只保留核心要点。\n" + failedQuestion.text : "";
  const showPartial = active?.mode === "chat" && active.partial &&
    !messages.some(m => m.role === "assistant" && m.turn_id === active.id);
  const visible = showPartial ? messages.flatMap(m =>
    m.role === "user" && m.turn_id === active.id
      ? [m, {role:"assistant", text:active.partial, mode:active.mode, turn_id:active.id}]
      : [m]) : messages;
  const context = session?.document || session?.library;
  const empty = !!session && !session.messages.length;
  return <div className="app">
    {menu && <button className="menuBackdrop" aria-label="收起会话菜单" onClick={() => setMenu(false)}/>}
    <aside className={menu ? "open" : ""}>
      <div className="brand"><Logo/>Xinjue</div>
      <a href="?coding" className="codingLink">任务中心</a>
      <button className="new" disabled={wait} onClick={() => void act(() => open())}><span>＋</span>新建会话</button>
      <h2>会话记录</h2>
      <nav aria-label="会话记录">{entries.map(row => {
        const title = row.title || sessionStorage.getItem("title:"+row.session_id);
        return <div className="sessionRow" key={row.session_id}><button disabled={wait} aria-current={row.session_id === sid ? "page" : undefined}
          className={row.session_id === sid ? "current" : ""} onClick={() => void act(() => open(row.session_id))}>
          <i className="chatIcon" aria-hidden="true"/><span><strong>{title || (row.status === "new" ? "新会话" : "历史会话")}</strong>
          <small>{dateFormat.format(new Date(row.updated_at))}</small></span></button>
          <button className="rowMenu" aria-label={"管理会话 "+(title || row.session_id)} title="管理会话" disabled={busy}
            onClick={() => showEditor(row)}>⋯</button></div>;
      })}</nav><button className="bin" disabled={busy} onClick={() => void act(async () => {
        setManageError(""); setTrashRows(await api<Entry[]>("trash"));
      })}>回收站</button><div className="local"><i/>本机工作区</div>
    </aside>
    <main className={empty ? "welcome" : ""}>
      <header><button className="hamb iconButton" onClick={() => setMenu(!menu)} aria-expanded={menu} aria-label="会话菜单">☰</button>
        <span className="crumb">工作台</span><span className="slash" aria-hidden="true">/</span>
        <strong>{entries.find(row => row.session_id === sid)?.title || (sid && sessionStorage.getItem("title:"+sid)) || "新会话"}</strong>
</header>
      <div className="scroll" ref={scroll} onScroll={e => {
        const n=e.currentTarget; follow.current = n.scrollHeight-n.clientHeight-n.scrollTop < 72;
        setAway(!follow.current);
      }}><div className="thread">
        {!session && <div role="status" className="loading">{error ? <button onClick={start}>重新连接</button> : "正在打开工作台…"}</div>}
        {session && <Conversation messages={visible} sid={session.id} onRead={read}/>}
        {(pending || sending) && <div className="progress" role="status"><i/>{sending ? "正在发送" : session?.job?.stage}
          {active?.mode === "chat" && active.status === "running" &&
            <button className="stopChat" disabled={wait || active.stage === "正在停止"} onClick={() => void act(stopChat)}>停止生成</button>}
        </div>}
      </div></div>
      <footer>{away && <button className="latest" onClick={() => { follow.current=true; if(scroll.current) scroll.current.scrollTop=scroll.current.scrollHeight; }}>↓ 回到最新</button>}
        {(error || session?.job?.error || session?.status === "interrupted") && <p className="error" role="alert">{error || session?.job?.error || "上次任务已中断，可核对后继续提问。"}</p>}
        {empty && <h1>{mode === "chat" ? "想聊些什么？" : session.document ? "想了解这份文档的什么内容？" : "想查阅什么资料？"}</h1>}
        {mode === "work" && session?.continue_from && !busy && !draft &&
          <button className="ref" onClick={() => send("继续生成", session.continue_from!)}>继续生成</button>}
        {mode === "work" && brief && brief.length <= 32000 && !busy && !draft &&
          <button className="ref" onClick={() => send(brief)}>生成简短版</button>}
        <div className="compose">
          {mode === "chat" && imageId && <div className="imageDraft">
            <img alt="待发送图片" src={"/api/sessions/"+sid+"/images/"+imageId}/>
            <button aria-label="移除图片" title="移除图片" onClick={()=>imageDraft(null)}>×</button>
          </div>}
          <textarea ref={editor} disabled={!sid} rows={1} aria-label="问题" placeholder={pending ? "继续提问，系统将按顺序回答…" : mode === "chat" ? "输入消息…" : empty ? "描述你想查找的问题…" : "继续提问…"} onPaste={e=>{const f=Array.from(e.clipboardData.files).find(x=>x.type.startsWith("image/"));if(f && mode==="chat"){e.preventDefault();attach(f);}}} value={draft} maxLength={32000}
            onChange={e => edit(e.target.value)} onKeyDown={e => { if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing && e.keyCode !== 229 && !wait) { e.preventDefault(); send(); } }}/>
          <div className="actions">
            <div className="composeOptions">
            <div className="modes" role="group" aria-label="本轮模式">
              {(["chat", "work"] as const).map(value =>
                <button key={value} type="button" aria-pressed={mode === value} disabled={wait || !sid}
                  title={value === "chat" ? "仅使用当前对话" : "使用已绑定的资料和工具"}
                  onClick={() => chooseMode(value)}>{value === "chat" ? "聊天" : "工作"}</button>)}
            </div>
            {mode === "chat" && <div className="chatOptions" role="group" aria-label="聊天选项">
              <button type="button" aria-pressed={webSearch} onClick={() => setWebSearch(!webSearch)}>联网搜索</button>
              <button type="button" aria-pressed={thinking} onClick={() => setThinking(!thinking)}>深度思考</button>
            </div>}
            {mode === "work" && <button className="context" type="button" aria-label="切换资料来源" title={"切换资料来源 · " + (context || "")}
              disabled={busy || !sid} onClick={() => { setFileError(""); setFileDialog(true); }}>
              <i className="folder" aria-hidden="true"/><span>{session?.document ? "文档" : "资料库"} · {context ? basename(context) : "连接中…"}</span><i className="chevron" aria-hidden="true"/>
            </button>}
            </div>
            <div className="composeTools">
            {sid && <VoiceInput key={sid} onError={setError} onText={t=>edit([sessionStorage.getItem("draft:"+sid),t].filter(Boolean).join(" "))}/>}
            {mode==="chat" && <><input hidden ref={picker} type="file" accept="image/png,image/jpeg,image/gif,image/webp" onChange={e=>{attach(e.target.files?.[0]);e.target.value="";}}/><button className="mediaTool" aria-label="添加图片" title="添加图片" disabled={wait||!sid} onClick={()=>picker.current?.click()}><svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="4" width="18" height="16" rx="4"/><circle cx="9" cy="9" r="1"/><path d="m4 17 5-5 4 4 3-3 5 5"/></svg></button></>}
<button className="send" title="Enter 发送，Shift + Enter 换行" aria-label="发送" disabled={wait || !sid || (!draft.trim() && !(mode==="chat" && imageId))} onClick={() => send()}>↑</button></div>
          </div>
        </div>
        {empty && mode === "work" && <div className="suggest">{[{title:"梳理资料主题",q:"这些资料涉及哪些主题？",icon:"≡"},
            {title:"查找具体规定",q:"请帮我查找关于",icon:"§"}].map(x =>
            <button disabled={busy} key={x.title} onClick={() => { edit(x.q); editor.current?.focus(); }}>
              <b aria-hidden="true">{x.icon}</b>{x.title}<span>↗</span></button>)}</div>}
      </footer>
    </main>
    {editing && <Modal title="管理会话" close={() => setEditing(null)}>
      <form onSubmit={e => { e.preventDefault(); void act(() => manage(editing,"rename"),setManageError); }}>
        <label htmlFor="sessionTitle">会话标题</label>
        <input autoFocus id="sessionTitle" maxLength={80} value={name} onChange={e => setName(e.target.value)}/>
        <div className="dialogActions"><button type="button" disabled={busy} onClick={() => void act(() => manage(editing,"trash"),setManageError)}>移入回收站</button>
          <button disabled={busy || !name.trim()}>保存标题</button></div>
      </form>{manageError && <p role="alert">{manageError}</p>}</Modal>}
    {trashRows && <Modal title="回收站" close={() => setTrashRows(null)}>
      {trashRows.length === 0 && <p>回收站为空</p>}
      {trashRows.map(row => <div className="trashRow" key={row.session_id}><span>{row.title || "未命名会话"}<small>{dateFormat.format(new Date(row.updated_at))}</small></span>
        <button disabled={busy} onClick={() => void act(() => manage(row,"restore"),setManageError)}>恢复</button></div>)}
      {manageError && <p role="alert">{manageError}</p>}</Modal>}
    {source && <Modal title="回读原文" close={closeSource}><div className="sourceLabel">{source.title} · {source.range}</div>
      {source.error ? <p role="alert">{source.error}</p> : source.text === undefined ? <p role="status">正在读取…</p> : <pre>{source.text}</pre>}</Modal>}
    {fileDialog && <Modal title="选择本机文档" close={() => setFileDialog(false)}><form onSubmit={e => { e.preventDefault(); if(file.trim()) void act(() => changeFile(parseDocumentPath(file)),setFileError); }}>
      <label htmlFor="file">文件完整路径</label><input id="file" autoFocus placeholder="D:\\资料\\合同.pdf" value={file} onChange={e => setFile(e.target.value)}/>
      <p>首次提问时会将文件上传到云端解析，可能产生费用。</p>
      {fileError && <p className="error" role="alert">{fileError}</p>}
      <div className="dialogActions">{session?.document && <button type="button" disabled={busy} onClick={() => void act(() => changeFile(null),setFileError)}>返回资料库</button>}
      <button disabled={busy || !file.trim()}>选用文件</button></div></form></Modal>}
  </div>;
}
createRoot(document.getElementById("root")!).render(new URLSearchParams(location.search).has("coding") ? <CodingTasks/> : <App/>);

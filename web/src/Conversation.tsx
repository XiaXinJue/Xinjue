import { memo, useEffect, useRef, type ReactNode } from "react";
import { Speak } from "./media";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";

import { reportUrl, type Message, type Read } from "./api";

const plugins = [remarkGfm];

export function Logo() {
  return <span className="logo" aria-hidden="true"><i/><i/><i/></span>;
}

type ReadHandler = (index: number, item: number, ref: Read) => void;

export const Conversation = memo(function Conversation({ messages, sid, onRead }: {
  messages: Message[]; sid: string; onRead: ReadHandler;
}) {
  return <>{messages.map((message, index) => <ConversationRow
    key={message.turn_id ? message.role + message.turn_id : index}
    m={message} index={index} sid={sid} onRead={onRead}/>)}</>;
});

const ConversationRow = memo(function ConversationRow({ m, index, sid, onRead }: {
  m: Message; index: number; sid: string; onRead: ReadHandler;
}) {
  const marker = "\n\n### 可核验步骤\n\n";
  const split = m.role === "assistant" ? m.text.lastIndexOf(marker) : -1;
  return <article className={m.role === "user" ? "user" : "answer"}>
    <div className="byline">{m.role === "user" ? "你" : <><Logo/> Xinjue</>}
      {m.role === "user" && <small>{m.mode === "chat" ? "聊天" : "工作"}</small>}
      {m.status && m.status !== "completed" && <small>{m.status === "queued" ? "排队中" : m.status === "pending" ? "正在回答" : m.status === "unconfirmed" ? "任务状态待核对" : m.status === "stopped" ? "已停止" : m.status === "truncated" ? "回答未完 · 已达输出上限" : "本轮未完成"}</small>}</div>
    {m.image_id && <img className="chatImage" alt="本轮上传的图片" src={"/api/sessions/"+sid+"/images/"+m.image_id}/>}
    {m.role==="assistant" && m.status==="completed" && m.turn_id && <Speak sid={sid} turn={m.turn_id}/>}
    {m.reasoning_content && <details><summary>思考过程</summary><div className="body">{m.reasoning_content}</div></details>}
    {m.role === "user" ? <div className="body">{m.text}</div> :
      <div className="prose"><Markdown remarkPlugins={plugins} components={{
        a: ({children, href}) => <a href={href} target="_blank" rel="noreferrer">{children}</a>,
        img: ({alt}) => <span>{alt}</span>,
        table: ({children}) => <div className="tableScroll"><table>{children}</table></div>
      }}>{split < 0 ? m.text : m.text.slice(0, split)}</Markdown>
      {split >= 0 && <details><summary>可核验步骤</summary><div className="body">{m.text.slice(split + marker.length)}</div></details>}</div>}
    {!!m.annotations?.length && <div className="sources">{m.annotations.map(({url_citation: c}, i) =>
      c && /^https?:\/\//i.test(c.url) && <a className="ref" key={i} href={c.url} target="_blank" rel="noreferrer">[{i+1}] {c.title || c.url}</a>)}</div>}
    {m.document && <small>本轮文档 · {m.document.path}</small>}
    {m.evidence_unavailable && <small>此旧回答的回读或报告回执可能不完整。</small>}
    {!!m.reads?.length && <details><summary>回读原文 <b>{m.reads.length}</b></summary><div className="sources">
      {m.reads.map((r,j) => <button key={j} className="ref" onClick={() => onRead(index,j,r)}>
        {r.path}<small>第 {r.start_line}–{r.end_line} 行 ↗</small></button>)}</div></details>}
    {m.reports?.map(name => <a className="download" key={name}
      href={reportUrl(sid, name, m.turn_id, index)}>下载报告 · {name}</a>)}
  </article>;
});

export function Modal({ title, close, children }: { title: string; close: () => void; children: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const el = ref.current!;
    el.showModal();
    return () => el.close();
  }, []);
  return <dialog ref={ref} className="modal" aria-label={title}
    onCancel={e => { e.preventDefault(); close(); }}
    onClick={e => { if (e.target === e.currentTarget) {
      const box = e.currentTarget.getBoundingClientRect();
      if (e.clientX < box.left || e.clientX > box.right || e.clientY < box.top || e.clientY > box.bottom) close();
    } }}>
    <div className="modalHead"><h2>{title}</h2><button className="iconButton" onClick={close} aria-label="关闭">×</button></div>
    {children}
  </dialog>;
}

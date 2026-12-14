import React, {useEffect, useState} from "react";
import {api} from "./api";

const modes:Record<string,string>={auto:"自动判断",library:"资料问答",review:"只读审查",coding:"代码修复",integrated:"综合修复"};
const stages:Record<string,string>={ready:"待启动",investigating:"调查资料",extracting:"提取规则",locating:"定位差异",
  designing:"设计自验用例",repairing:"修复与测试",verifying:"复验中",clarify:"需要澄清",error:"执行失败",
  stop_requested:"正在停止",stopped:"已停止",reviewed:"审查结束",completed:"已完成",self_checked:"自验通过 · 未独立验收",
  candidate:"候选补丁 · 未独立验收",verified:"仓库测试通过",stale:"依据已变化",budget_exhausted:"调用或返工额度已用完",
  needs_review:"需要复核",blocked:"修复受阻",located_pending:"待定位"};
type Task={task_id:string;mode:string;goal:string;status:string;calls:number;running?:boolean;
  repo?:string;library?:string;baseline?:string;generate?:boolean;error?:string;answer?:string;
  questions?:Record<string,string>;rules?:Record<string,{path:string;start:number;end:number;quote:string;expected:string}>;
  findings?:Record<string,{path:string;line:number;difference:string}>;patch?:string;
  verification?:unknown[];generated_cases?:unknown;invalidated?:string[];investigation?:{answer:string};
  repairs?:{detail?:string}[]};

export function IntegratedTask(){
  const [key,setKey]=useState(new URLSearchParams(location.search).get("flow")||"");
  const [task,show]=useState<Task>(),[error,fail]=useState(""),[busy,setBusy]=useState(false);
  const [edit,allow]=useState(false),[mode,choose]=useState("auto");
  const id=task?.task_id;
  function accept(t:Task){
    show(t); setKey(t.task_id);fail("");
    const url=new URL(location.href);url.searchParams.set("flow",t.task_id);
    history.replaceState(null,"",url);
  }
  async function request(path:string,body?:object){
    setBusy(true);fail("");
    try{
      const next=await api<Task>("integrated"+path,body);
      if(Array.isArray(next.questions)){fail(next.questions.join("。"));show(undefined);}
      else accept(next);
    }catch(e){fail(String(e));}finally{setBusy(false);}
  }
  useEffect(()=>{if(/^[a-f0-9]{32}$/.test(key))void request("/"+key);},[]);
  useEffect(()=>{
    if(!id||!task?.running||busy)return;
    const timer=setTimeout(()=>void request("/"+id),1700);
    return ()=>clearTimeout(timer);
  },[task,busy,id]);
  const canEdit=mode!=="library"&&mode!=="review";
  const state=task?.status||"";
  const finished=["completed","reviewed","verified","self_checked","candidate","budget_exhausted"].includes(state);
  return <section className="flow">
    <form onSubmit={e=>{
      e.preventDefault();
      const data=new FormData(e.currentTarget);
      void request("",{goal:data.get("goal"),mode,library:data.get("library"),repo:data.get("repo"),
        edit:canEdit&&edit,generate:data.has("generate")});
    }}>
      <label className="wide">任务目标<textarea name="goal" required maxLength={12000} rows={3}
        placeholder="例如，按差旅制度检查报销程序，列出不符合规定的地方"/></label>
      <label>执行方式<select value={mode} onChange={e=>{choose(e.target.value);allow(false);}}>
        {Object.entries(modes).map(([v,n])=><option key={v} value={v}>{n}</option>)}</select></label>
      {mode!=="coding"&&<label>资料目录<input name="library" placeholder="本机 md / txt 目录"/></label>}
      {mode!=="library"&&<label>仓库根目录<input name="repo" placeholder="本机 Git 仓库"/></label>}
      {canEdit&&<label className="wide"><input type="checkbox" checked={edit} onChange={e=>allow(e.target.checked)}/>
        信任此仓库，允许修改独立副本并执行本机测试</label>}
      {canEdit&&edit&&mode!=="coding"&&<label className="wide"><input type="checkbox" name="generate" defaultChecked/>
        综合修复时依据规则生成函数自验用例</label>}
      <button disabled={busy||task?.running}>预览任务</button>
      <small>确认执行后，相关原文和代码将发送给配置的模型。</small>
    </form>
    <form onSubmit={e=>{e.preventDefault();void request("/"+key);}}>
      <input aria-label="总任务编号" placeholder="粘贴总任务编号" required pattern="[0-9a-f]{32}" value={key}
        onChange={e=>setKey(e.target.value.trim())}/><button disabled={busy}>查询 / 刷新</button>
    </form>
    {error&&<p role="alert">{error}</p>}
    {task&&<section className="taskResult">
      <small>{modes[task.mode]} · {stages[state]||state} · 模型调用 {task.calls}</small>
      <h2>{task.goal}</h2>
      <div>编号 <code>{id}</code></div>
      {task.library&&<div>资料 · {task.library}</div>}
      {task.repo&&<div>仓库 · {task.repo} @ {task.baseline?.slice(0,10)}</div>}
      {task.invalidated&&<p>失效项 {task.invalidated.join("、")}</p>}
      {task.error&&<p role="alert">{task.error}</p>}
      {task.running?<button disabled={state==="stop_requested"} onClick={()=>void request("/"+id+"/stop",{})}>停止</button>:
        !finished&&state!=="clarify"&&<button className="primary" disabled={busy}
          onClick={()=>void request("/"+id+(state==="ready"?"/run":"/resume"),{})}>
          {state==="ready"?"确认执行":"恢复任务"}</button>}
      {state==="clarify"&&Object.entries(task.questions||{}).map(([rule,q])=>
        <form key={rule} onSubmit={e=>{e.preventDefault();void request("/"+id+"/answer",
          {rule,answer:new FormData(e.currentTarget).get("reply")});}}>
          <label>{rule} · {q}<input name="reply" required/></label><button disabled={busy||task.running}>答复并继续</button>
        </form>)}
      {task.answer&&<p>{task.answer}</p>}
      {task.investigation&&<details><summary>资料调查记录</summary><p>{task.investigation.answer}</p></details>}
      {Object.entries(task.rules||{}).map(([k,r])=><details key={k}>
        <summary>{k} · {r.expected}</summary><small>{r.path} 第 {r.start}–{r.end} 行</small>
        <blockquote>{r.quote}</blockquote>
        {task.findings?.[k]&&<p>{task.findings[k].path} L{task.findings[k].line} · {task.findings[k].difference}</p>}
      </details>)}
      {task.repairs?.map((r,i)=>r.detail&&<details key={i}><summary>修复记录 {i+1}</summary><p>{r.detail}</p></details>)}
      {task.patch&&<details open><summary>审查补丁</summary><pre>{task.patch}</pre></details>}
      {task.generated_cases!=null&&<details><summary>冻结的自验用例</summary><pre>{JSON.stringify(task.generated_cases,null,2)}</pre></details>}
      {task.verification&&<details><summary>干净副本复验记录</summary><pre>{JSON.stringify(task.verification,null,2)}</pre></details>}
    </section>}
  </section>;
}

import {IntegratedTask} from "./IntegratedTask";
import React, {useEffect, useState} from "react";
import {api} from "./api";

type Run = {repair_id:string; status:string; action:string; model_calls:number; max_calls?:number;
  detail?:string; changed_files?:string[]; full_suite_current?:boolean; workspace_matches_delivery?:boolean;
  tests:{run_id:string; status:string; tests_run:number; selector:string}[]; diff?:string};
type View = {baseline:string; history:{repair_id:string; started:string; status:string}[]; latest:Run|null};
const labels:Record<string,string> = {running:"执行中",stop_requested:"已请求停止",stopped:"已停止",
  verified:"已验证",blocked:"需要补充信息",budget_exhausted:"调用额度已用尽",passed:"通过",finished:"已结束"};

export function CodingTasks() {
  const initial = new URLSearchParams(location.search).get("task") || "";
  const [input,setInput]=useState(initial), [id,setId]=useState(initial);
  const [repair,setRepair]=useState(""), [diff,setDiff]=useState(false), [refresh,bump]=useState(0);
  const [view,setView]=useState<View|null>(null), [error,setError]=useState("");
  useEffect(()=>{
    setView(null); setError("");
    if (!id) return;
    const controller=new AbortController();
    let timer:ReturnType<typeof setTimeout>;
    async function load() {
      try {
        const query=new URLSearchParams();
        if (repair) query.set("repair_id",repair);
        if (diff) query.set("diff","true");
        const next=await api<View>("coding/"+encodeURIComponent(id)+"?"+query,undefined,controller.signal);
        if (controller.signal.aborted) return;
        setView(next);
        if (!repair && (!next.latest || ["running","stop_requested"].includes(next.latest.status)))
          timer=setTimeout(load,1500);
      } catch(e) {if (!controller.signal.aborted) setError(String(e));}
    }
    void load(); return ()=>{controller.abort();clearTimeout(timer);};
  },[id,repair,diff,refresh]);
  const run=view?.latest;
  return <article className="codingPage"><a href="./">← 返回工作台</a><h1>任务中心</h1><IntegratedTask/><h2>独立编码任务</h2>
    <form onSubmit={e=>{e.preventDefault();const value=input.trim();setId(value);setRepair("");setDiff(false);
      history.replaceState(null,"","?coding&task="+encodeURIComponent(value));bump(n=>n+1);}}>
      <label>任务编号 <input value={input} onChange={e=>setInput(e.target.value)} required pattern="[0-9a-f]{32}"/></label>
      <button>查看任务</button></form>
    {error && <p role="alert">{error}</p>}
    {view && <><p>基线 <code>{view.baseline}</code></p>
      <label>修复记录 <select value={repair} onChange={e=>{setRepair(e.target.value);setDiff(false);}}>
        <option value="">最新一次</option>{view.history.filter(h=>h.status!=="running" && h.status!=="stop_requested").map(h=>
          <option key={h.repair_id} value={h.repair_id}>{h.started} · {labels[h.status]||h.status}</option>)}</select></label>
      {!run && <p>尚未开始修复</p>}</>}
    {run && <><h2>{labels[run.status]||run.status}</h2><p>{run.action} · 模型调用 {run.model_calls} / {run.max_calls??"—"}</p>
      {run.status==="running" && !repair && <button onClick={async()=>{try {await api("coding/"+id+"/stop",{});bump(n=>n+1);}
        catch(e){setError(String(e));}}}>请求停止</button>}
      {run.detail && <p className="codingDetail">{run.detail}</p>}
      {run.workspace_matches_delivery===false && <p>工作区已在交付后改变。</p>}
      <h2>测试记录</h2>{run.tests.length===0?<p>暂无测试记录</p>:<ul>{run.tests.map((t,i)=>
        <li key={i}>{t.selector||"完整测试组"} · {labels[t.status]||t.status} · {t.tests_run??0} 个用例</li>)}</ul>}
      {run.changed_files && <><h2>交付差异</h2><p>{run.changed_files.join("、")||"无文件改动"}</p>
        {run.changed_files.length>0 && <button onClick={()=>setDiff(!diff)}>{diff?"收起差异":"查看完整差异"}</button>}
        {diff && <pre>{run.diff}</pre>}</>}</>}
  </article>;
}

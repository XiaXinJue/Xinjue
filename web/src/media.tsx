import {useEffect, useRef, useState} from "react";

async function post(path: string, body?: BodyInit, signal?: AbortSignal) {
  const res = await fetch("/api/"+path, {method:"POST", headers:{"X-Xinjue-Action":"local"}, body, signal});
  if (!res.ok) throw Error((await res.json().catch(()=>({}))).detail || "媒体请求失败");
  return res;
}

export function Speak({sid, turn}: {sid:string; turn:string}) {
  const [playing,setPlaying]=useState(false), [error,setError]=useState("");
  const ctl=useRef<AbortController|null>(null);
  useEffect(()=>()=>ctl.current?.abort(),[sid,turn]);
  async function play() {
    if (ctl.current) {ctl.current.abort(); return;}
    window.dispatchEvent(new Event("xinjue-play"));
    const c=new AbortController(); ctl.current=c;
    const stop=()=>c.abort();
    window.addEventListener("xinjue-play",stop);
    setPlaying(true); setError("");
    try {
      let total=1;
      for(let i=0;i<total;i++){
        const res=await post("sessions/"+sid+"/speech/"+turn+"?part="+i,undefined,c.signal);
        total=Number(res.headers.get("X-Speech-Parts") || 1);
        const url=URL.createObjectURL(await res.blob()), audio=new Audio(url);
        try {
          await new Promise<void>((resolve,reject)=>{
            c.signal.throwIfAborted();
            c.signal.addEventListener("abort",()=>reject(Error("取消")),{once:true});
            audio.onended=()=>resolve();
            audio.onerror=()=>reject(Error("音频播放失败"));
            audio.play().catch(reject);
          });
        } finally {audio.pause();audio.removeAttribute("src");URL.revokeObjectURL(url);}
      }
    } catch(e){if(!c.signal.aborted)setError(String(e));}
    finally {window.removeEventListener("xinjue-play",stop);ctl.current=null;setPlaying(false);}
  }
  return <><button className="ref" onClick={play}>{playing?"停止朗读":"朗读"}</button>{error && <small role="alert">{error}</small>}</>;
}

function wav(samples:Float32Array[], length:number, rate:number) {
  const buffer=new ArrayBuffer(44+length*2), v=new DataView(buffer);
  function label(i:number,s:string){for(const ch of s)v.setUint8(i++,ch.charCodeAt(0));}
  label(0,"RIFF");v.setUint32(4,36+length*2,true);label(8,"WAVE");label(12,"fmt ");
  v.setUint32(16,16,true);v.setUint16(20,1,true);v.setUint16(22,1,true);
  v.setUint32(24,rate,true);v.setUint32(28,2*rate,true);v.setUint16(32,2,true);v.setUint16(34,16,true);
  label(36,"data");v.setUint32(40,length*2,true);
  let pos=44;
  for(const chunk of samples) for(const x of chunk){v.setInt16(pos,Math.max(-1,Math.min(1,x))*(x<0?32768:32767),true);pos+=2;}
  return new Blob([buffer],{type:"audio/wav"});
}

export function VoiceInput({onText,onError}:{onText:(s:string)=>void;onError:(s:string)=>void}){
  const [state,setState]=useState("idle"), action=useRef<((send:boolean)=>void)|null>(null);
  const live=useRef(true), abort=useRef<AbortController|null>(null);
  useEffect(()=>{live.current=true;return ()=>{live.current=false; action.current?.(false);abort.current?.abort();};},[]);
  async function start(){
    setState("opening");
    let mic:MediaStream|undefined, ctx:AudioContext|undefined;
    try{
      mic=await navigator.mediaDevices.getUserMedia({audio:true});
      if(!live.current){mic.getTracks().forEach(t=>t.stop());return;}
      ctx=new AudioContext({sampleRate:16000});
      const input=ctx.createMediaStreamSource(mic), capture=ctx.createScriptProcessor(4096,1,1);
      const chunks:Float32Array[]=[];let length=0;
      const finish=async(send:boolean)=>{
        if(!action.current)return;
        action.current=null;capture.onaudioprocess=null;input.disconnect();capture.disconnect();
        mic!.getTracks().forEach(t=>t.stop());void ctx!.close();
        if(!send || !length){if(live.current)setState("idle");return;}
        setState("transcribing");const c=new AbortController();abort.current=c;
        try{const r=await post("transcribe",wav(chunks,length,16000),c.signal);
          const value=await r.json();if(live.current)onText(value.text);
        }catch(e){if(live.current&&!c.signal.aborted)onError(String(e));}
        finally{if(live.current)setState("idle");}
      };
      action.current=finish;
      capture.onaudioprocess=e=>{
        const part=e.inputBuffer.getChannelData(0).slice(0,16000*120-length);
        chunks.push(part);length+=part.length;if(length>=16000*120)void finish(true);
      };
      input.connect(capture);capture.connect(ctx.destination);setState("recording");
    }catch(e){mic?.getTracks().forEach(t=>t.stop());if(ctx)void ctx.close();if(live.current){onError(String(e));setState("idle");}}
  }
  const label = {opening:"正在打开麦克风", recording:"完成录音", transcribing:"转写中…"}[state] ?? "语音输入";
  return <>
    <button type="button" className="mediaTool" data-state={state} title={label} aria-label={label}
      disabled={state==="opening" || state==="transcribing"}
      onClick={()=>state==="recording" ? action.current?.(true) : start()}>
      <svg viewBox="0 0 24 24" aria-hidden="true"><rect x="9" y="2" width="6" height="13" rx="3"/>
        <path d="M5 11a7 7 0 0 0 14 0m-7 7v4m-4 0h8"/></svg>
      {state !== "idle" && <span>{label}</span>}
    </button>
    {state==="recording" && <button className="cancelVoice" type="button" onClick={()=>action.current?.(false)}>取消录音</button>}
  </>;
}

export async function uploadImage(sid:string,file:File){
  if(file.size>8*1024*1024) throw Error("图片最大 8 MiB");
  return (await (await post("sessions/"+sid+"/images",file)).json()).id as string;
}

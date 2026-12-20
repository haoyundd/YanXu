import {useEffect, useMemo, useRef, useState} from 'react';
import {ArrowLeft, Files, Search, X} from 'lucide-react';
import {Blank, Modal, api, shortName} from './ui';
import type {Source} from './ui';
import {preview} from './SourceText';
import {PassageDialog} from './PassageDialog';
import type {Passage} from './briefing';

type Block={block_id:string;location:string;text:string};
type Result={source:Source;blocks:Block[];count:number;error?:boolean;pending?:boolean};
type Hit=Block&{source:Source};
const pageSize=5;

// 对照检索展示每一次字面命中。审阅证据回查仍只标记登记的那一处。
function Matches({text,term}:{text:string;term:string}){
  const query=term.toLowerCase(),haystack=text.toLowerCase();
  if(!term)return <>{text}</>;
  const parts=[];
  let start=0;
  for(let i=haystack.indexOf(query);i>=0;i=haystack.indexOf(query,start)){
    parts.push(text.slice(start,i),<mark key={i}>{text.slice(i,i+term.length)}</mark>);
    start=i+term.length;
  }
  return <>{parts}{text.slice(start)}</>;
}

// 跨材料查找复用原件校验接口。最多并行三份，保留文件顺序，换词或关窗时撤销未完成的读取。
export function SourceSearch({root,sources,initial='',close}:{root:string;sources:Source[];initial?:string;close:()=>void}){
  const refs=useMemo(()=>sources.filter(s=>s.role==='reference'),[sources]);
  const [query,input]=useState(initial);
  const [term,search]=useState(initial.trim());
  const [results,update]=useState<Result[]>([]);
  const [chosen,select]=useState<Hit[]>([]);
  const [comparing,compare]=useState(false);
  const [passage,open]=useState<Passage>();
  const worker=useRef<(i:number,offset:number)=>Promise<void>>(async()=>{});
  const panel=useRef<HTMLDivElement>(null);
  useEffect(()=>{
    select([]);compare(false);open(undefined);update([]);
    if(!term)return;
    const controller=new AbortController();
    const signal=controller.signal;
    const rows=refs.map(source=>({source,count:0,blocks:[],pending:true}));
    update(rows);
    const set=(i:number,fields:Partial<Result>)=>{
      if(!signal.aborted)update(old=>old.map((r,j)=>i===j?{...r,...fields}:r));
    };
    async function load(i:number,offset:number){
      const source=refs[i];
      if(signal.aborted)return;
      set(i,{pending:true,error:false});
      try{
        const url=root+'/materials/'+encodeURIComponent(source.source_id)+'?offset='+offset+'&limit='+pageSize+'&q='+encodeURIComponent(term);
        const response=await api<{count:number;blocks:Block[]}>(url,{signal});
        if(!signal.aborted)update(old=>old.map((r,j)=>i===j?
          {...r,count:response.count,blocks:[...r.blocks,...response.blocks],pending:false}:r));
      }catch{set(i,{pending:false,error:true});}
    }
    worker.current=load;
    let cursor=0;
    async function next(){
      while(cursor<refs.length&&!signal.aborted)await load(cursor++,0);
    }
    for(let i=0;i<Math.min(refs.length,3);i++)void next();
    return ()=>controller.abort();
  },[root,term,refs]);
  useEffect(()=>{
    if(comparing)panel.current?.querySelectorAll('article p').forEach(el=>{
      const first=el.querySelector('mark');
      if(first)el.scrollTop=first.getBoundingClientRect().top-el.getBoundingClientRect().top-el.clientHeight/3;
    });
  },[comparing]);
  const total=results.reduce((sum,r)=>sum+r.count,0);
  const pending=!!term&&!!refs.length&&(!results.length||results.some(r=>r.pending));
  const errors=results.filter(r=>r.error).length;
  function read(hit:Hit){
    const start=hit.text.toLowerCase().indexOf(term.toLowerCase());
    const pos=Array.from(hit.text.slice(0,start)).length;
    open({evidence_id:hit.block_id,location:hit.location,source_id:hit.source.source_id,source_name:hit.source.name,
      ...(start<0?{}:{quote:hit.text.slice(start,start+term.length),start:pos,end:pos+Array.from(term).length})});
  }
  return <Modal title={comparing?'原文并排对照':'跨材料查找'} close={close} wide>
    <div className="modal-body source-search">
      {comparing?<><div className="brief-tools"><button onClick={()=>compare(false)}><ArrowLeft size={15}/>返回结果</button>
        <span>查找「{term}」</span></div>
        <div className="source-compare" ref={panel}>{chosen.map(h=><article key={h.block_id}>
          <div><b>{h.source.name}</b><button onClick={()=>read(h)}>{h.location} · 上下文</button></div>
          <p><Matches text={h.text} term={term}/></p>
        </article>)}</div></>:<>
        <form className="brief-tools" onSubmit={e=>{
          e.preventDefault();
          if(query.trim()!==term){update([]);select([]);search(query.trim());}
        }}>
          <label className="search-bar"><Search size={16}/><input placeholder="输入要核对的数字或关键词" maxLength={150}
            aria-label="查找全部参考材料" value={query} onChange={e=>input(e.target.value)}/></label>
          <button type="submit" className="primary" disabled={!query.trim()}>查找</button>
        </form>
        <div className="brief-tools search-summary"><span role="status">{!term?'在 '+refs.length+' 份参考材料中查找':
          '「'+term+'」 · '+results.filter(r=>r.count).length+' 份材料 · '+total+' 处'+(pending?' · 检索中':'')+(errors?' · '+errors+' 份读取异常':'')}</span>
          <button onClick={()=>compare(true)} disabled={chosen.length!==2}><Files size={16}/>并排对照 {chosen.length} / 2</button>
        </div>
        {!!chosen.length&&<div className="brief-tools search-pins">{chosen.map(h=><button key={h.block_id}
          onClick={()=>select(old=>old.filter(v=>v.block_id!==h.block_id))}>{shortName(h.source.name)} · {h.location}<X size={14}/></button>)}</div>}
        <div className="search-hits" key={term}>
          {term&&!pending&&!total&&!errors&&<Blank title="未找到包含这段文字的原文"><p>可以缩短关键词，或去掉数字后的单位再查找。</p></Blank>}
          {results.map((row,i)=>row.count||row.error?<section key={row.source.source_id}>
            <h3>{row.source.name} <small>{row.count} 处</small></h3>
            {row.blocks.map(b=>{
              const h={...b,source:row.source};
              const checked=chosen.some(v=>v.block_id===b.block_id);
              return <article key={b.block_id}>
                <button className="plain" onClick={()=>read(h)}><b>{b.location}</b><span>{preview(b.text,term)}</span></button>
                <button aria-pressed={checked} disabled={!checked&&chosen.length>=2} onClick={()=>
                  select(old=>checked?old.filter(v=>v.block_id!==b.block_id):[...old,h])}>{checked?'已选择':'选取'}</button>
              </article>;
            })}
            {row.error&&<p>这份材料暂时无法读取，其他文件的结果仍可查看。</p>}
            {(row.error||row.count>row.blocks.length)&&<button disabled={row.pending}
              onClick={()=>worker.current(i,row.blocks.length)}>{row.error?'重试这份材料':'显示更多 · 还剩 '+(row.count-row.blocks.length)+' 处'}</button>}
          </section>:null)}
        </div>
      </>}
    </div>
    {passage&&<PassageDialog root={root} passage={passage} close={()=>open(undefined)}/>}
  </Modal>;
}

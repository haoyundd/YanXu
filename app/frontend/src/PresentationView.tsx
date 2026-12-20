import {useEffect, useMemo, useRef, useState} from 'react';
import {ArrowLeft, ArrowRight, BookOpen, CheckCheck, ChevronDown, FileCheck2, GitFork, Grid3X3, Maximize, Minimize, Network, RefreshCw, Search, X} from 'lucide-react';
import {apiRoot, Blank, Mark, Modal, StatusBadge, Wait, active, hasDelivery, taskLabel, time, useData} from './ui';
import type {Global, Graph, Overview, Row, Task} from './ui';
import {buildIndex, claimsForFinding, sameSnapshot} from './briefing';
import type {Passage, SectionProps, Step} from './briefing';
import {GraphExplorer} from './Graph';
import {Study, Coverage} from './Study';
import {CheckClaim, Impact} from './EvidenceDesk';
import {BriefReport} from './BriefReport';
import {PassageDialog} from './PassageDialog';

type Props=Pick<Global,'go'|'route'>&{tasks:Task[];exit:()=>void};
const steps:{key:Step;label:string;icon:typeof BookOpen}[]=[
  {key:'study',label:'研究过程',icon:BookOpen},{key:'coverage',label:'材料覆盖',icon:Grid3X3},
  {key:'claim',label:'结论核查',icon:CheckCheck},{key:'graph',label:'证据图',icon:GitFork},
  {key:'impact',label:'影响分析',icon:Network},{key:'delivery',label:'版本交付',icon:FileCheck2}
];

// 同名研究用来源、时间、任务短号和真实状态区分。切换前不读取其他任务正文。
function CaseList({tasks,id,choose,close}:{tasks:Task[];id:string;choose:(t:Task)=>void;close:()=>void}){
  const [search,set]=useState('');
  const [finished,filter]=useState(false);
  const rows=tasks.filter(t=>(!finished||hasDelivery(t))&&[t.title,t.id,t.archive_label,taskLabel(t)]
    .some(s=>s?.toLowerCase().includes(search.trim().toLowerCase())));
  return <Modal title="切换研究" close={close} wide><div className="modal-body brief-cases">
    <div className="brief-tools"><label className="search-bar"><Search size={16}/>
      <input aria-label="查找案例" placeholder="研究标题、来源或任务编号" value={search} onChange={e=>set(e.target.value)}/></label>
      <button aria-pressed={finished} onClick={()=>filter(!finished)}>仅已交付</button></div>
    {rows.map(t=><button key={t.id} className="brief-case" aria-current={t.id===id?'true':undefined} onClick={()=>choose(t)}>
      <strong>{t.title}</strong><StatusBadge task={t}/>
      <small>{t.archive_label} · {t.source_count} 份材料 · {time(t.updated_at,true)} · {t.id.slice(0,8)}</small>
    </button>)}
    {!rows.length&&<Blank title={tasks.length?'没有匹配的研究':'暂时无法读取研究列表'}/>}
  </div></Modal>;
}

// 沿用工作台的局部展开、图边和原文目录，图数据与正文快照一致时才允许联动。
function BriefGraph({d,root,body,review,index,step,node,go,refresh,open}:SectionProps&{node?:string;review:Row;refresh:()=>void}){
  const graph=useData<Graph&Row>(d.task.origin==='legacy'?undefined:root+'/graph',d.revision);
  if(d.task.origin==='legacy')return <Blank title="旧版任务没有保存证据图"><button onClick={()=>go({id:d.task.id,page:'report'})}>阅读存档报告</button></Blank>;
  if(!graph.data)return <Wait error={graph.error} retry={graph.retry} label="读取证据关系"/>;
  if(!sameSnapshot(d,graph.data))return <Wait error="图谱与正文的版本不同，请刷新研究记录" retry={refresh}/>;
  const detail={...d,report:body.report,audit:Object.values<Row>(review.audits??{}),graph:graph.data};
  const select=(id:string)=>{if(index.claims.some(c=>c.id===id))step('graph',id);};
  return <GraphExplorer detail={detail} route={{id:d.task.id,page:'graph',node}}
    jump={(page,options)=>page==='brief'?step('impact',options?.node):go({id:d.task.id,page,...options})}
    review={target=>{
      const match=index.claims.find(c=>target.claim_id?c.id===target.claim_id:c.paragraph.id===target.paragraph_id);
      if(match)step('claim',match.id);else go({id:d.task.id,page:'audit',anchor:target.paragraph_id});
    }} onClaim={select} source={id=>open(index.resolve(id))}
    openGround={(claimId,id)=>{
      // 同一块可能被引用多次。仅有一处对应摘录时才自动高亮。
      const matches=index.claims.find(c=>c.id===claimId)?.evidence.filter(e=>e.evidence_id===id);
      open(matches?.length===1?matches[0]:index.resolve(id));
    }}/>;
}

// 手动刷新快照，避免现场讲解时任务更新导致页面跳动。被更换的任务不会继承上一个任务的正文或弹窗。
export function Briefing({route,go,exit,tasks}:Props){
  const id=route.id!,root=apiRoot+'/workspace/'+id;
  const [epoch,reload]=useState(0);
  const [chooser,choose]=useState(false);
  const [passage,open]=useState<Passage>();
  const [fullscreen,showFull]=useState(!!document.fullscreenElement);
  const [screenError,setError]=useState(false);
  const frame=useRef<HTMLDivElement>(null);
  const overview=useData<Overview>(root,epoch);
  const body=useData(root+'/report',epoch);
  const review=useData(root+'/audit',epoch);
  const d=overview.data;
  const task=d?.task??tasks.find(t=>t.id===id);
  const pending=overview.pending||body.pending||review.pending;
  const error=overview.error||body.error||review.error;
  const index=useMemo(()=>d&&body.data&&review.data&&sameSnapshot(d,body.data,review.data)?
    buildIndex(d,body.data,review.data):undefined,[d,body.data,review.data]);
  const pos=Math.max(0,steps.findIndex(s=>s.key===route.anchor));
  const current=steps[pos].key;
  const pinned=index&&route.node?.startsWith('finding:')?claimsForFinding(index,route.node.slice(8))[0]:
    index?.claims.find(c=>c.id===route.node);
  const claim=pinned??index?.claims[0];
  function step(anchor:Step,node=claim?.id){
    go({id,page:'brief',anchor,node},true);
  }
  function change(t:Task,anchor:Step='study'){
    choose(false);
    if(t.id!==id)go({id:t.id,page:'brief',anchor},true);
  }
  const refresh=()=>{open(undefined);reload(s=>s+1);};
  useEffect(()=>{
    const sync=()=>showFull(!!document.fullscreenElement);
    document.addEventListener('fullscreenchange',sync);
    return ()=>document.removeEventListener('fullscreenchange',sync);
  },[]);
  async function toggle(){
    try{
      setError(false);
      if(document.fullscreenElement)await document.exitFullscreen();
      else await document.documentElement.requestFullscreen();
    }catch{setError(true);}
  }
  useEffect(()=>{frame.current?.scrollTo(0,0);},[current]);
  useEffect(()=>{
    function key(e:KeyboardEvent){
      if(e.defaultPrevented||e.repeat||e.isComposing||e.altKey||e.ctrlKey||e.metaKey||e.shiftKey||
        document.querySelector('dialog[open],.immersive')||(e.target as HTMLElement)?.closest?.('input,select,textarea,[contenteditable="true"]'))return;
      const canvas=(e.target as HTMLElement)?.closest?.('.pan-port');
      if(canvas&&canvas.scrollWidth>canvas.clientWidth&&e.key.startsWith('Arrow'))return;
      if(e.key==='Escape'&&!document.fullscreenElement){exit();return;}
      const delta=['ArrowRight','PageDown'].includes(e.key)?1:['ArrowLeft','PageUp'].includes(e.key)?-1:0;
      if(delta&&steps[pos+delta]){e.preventDefault();step(steps[pos+delta].key);}
    }
    window.addEventListener('keydown',key);
    return ()=>window.removeEventListener('keydown',key);
  });
  const props:SectionProps|undefined=d&&index&&body.data?{d,index,claim,root,body:body.data,open,step,go}:undefined;
  const missing=route.node&&route.node.startsWith('claim:')&&!pinned;
  return <div className="brief">
    <header className="brief-bar">
      <div className="brief-brand"><Mark size={27}/><b>研序</b><span>汇报模式</span></div>
      <div className="brief-name"><b title={task?.title}>{task?.title??'正在读取'}</b>
        {task&&<small>{task.source_count} 份材料 · {time(task.updated_at,true)}{task.error_type==='BudgetStop'?' · 预算暂停':''}</small>}</div>
      {task&&<StatusBadge task={task}/>}
      <button onClick={()=>choose(true)} className="switch-study">切换研究<ChevronDown size={15}/></button>
      <button className="icon" title="刷新研究记录" aria-label="刷新研究记录" disabled={pending} onClick={refresh}><RefreshCw size={17}/></button>
      {document.fullscreenEnabled&&<button className="icon" title={fullscreen?'退出全屏':'全屏汇报'} aria-label={fullscreen?'退出全屏':'全屏汇报'} onClick={toggle}>{fullscreen?<Minimize size={18}/>:<Maximize size={18}/>}</button>}
      <button onClick={exit} aria-label="退出汇报"><X size={17}/><span>退出汇报</span></button>
    </header>
    <nav className="brief-tabs" aria-label="汇报章节">{steps.map(({key,label,icon:Icon},i)=>
      <button key={key} aria-current={i===pos?'step':undefined} onClick={()=>step(key)}>
        <span>0{i+1}</span><Icon size={18}/>{label}
      </button>)}</nav>
    <main className="brief-scroll" ref={frame}><div className="brief-page">
      {screenError&&<p className="notice">浏览器阻止了全屏，可以按 F11 进入浏览器全屏。</p>}
      {error?<Wait error={error} retry={refresh}/>:pending||!d?<Wait/>:
        !props?<Wait error="研究记录刚刚更新，请重新读取同一版本的正文与审阅" retry={refresh}/>:
        missing?<Blank title="这条主张不在当前有效审阅中"><button onClick={()=>step('claim')}>查看当前审阅</button></Blank>:
        <section className={'brief-section section-'+current} key={epoch} aria-label={steps[pos].label}>
          {current==='study'&&<Study {...props}/>}
          {current==='coverage'&&<Coverage {...props}/>}
          {current==='claim'&&<CheckClaim {...props}/>}
          {current==='graph'&&<BriefGraph {...props} review={review.data!} node={route.node??claim?.id} refresh={refresh}/>}
          {current==='impact'&&<Impact key={claim?.id} {...props}/>}
          {current==='delivery'&&<BriefReport {...props} example={tasks.find(t=>t.id!==id&&t.status==='completed')} switchTask={t=>change(t,'delivery')}/>}
        </section>}
    </div></main>
    <footer className="brief-foot">
      <button disabled={!pos} onClick={()=>step(steps[pos-1].key)} aria-label="上一步"><ArrowLeft size={17}/>上一步</button>
      <div className="brief-meter" aria-live="polite"><b>0{pos+1} / 0{steps.length}</b><span>{steps[pos].label}</span></div>
      <small>{task&&!task.readonly&&active.has(task.status)?'运行快照 · 手动刷新':'只读查看'}　<kbd>←</kbd> <kbd>→</kbd> 切换章节</small>
      {pos<steps.length-1?<button className="primary" onClick={()=>step(steps[pos+1].key)} aria-label="下一步">下一步<ArrowRight size={17}/></button>:
        <button className="primary" onClick={()=>step('study')}>回到开头</button>}
    </footer>
    {chooser&&<CaseList tasks={tasks} id={id} choose={change} close={()=>choose(false)}/>}
    {passage&&<PassageDialog root={root} passage={passage} close={()=>open(undefined)}/>}
  </div>;
}

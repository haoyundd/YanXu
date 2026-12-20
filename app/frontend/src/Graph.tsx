import {memo, useEffect, useMemo, useRef, useState} from 'react';
import {ArrowRight, BookOpen, FileSearch, GitFork, LocateFixed, MessageCircleQuestion, Search, ShieldCheck} from 'lucide-react';
import {Blank, Modal, excerpt, format, locate, relations, useDesk, verdicts} from './ui';
import type {DeskContext, Detail, GraphNode, Target} from './ui';
import {indexGraph, nodeKinds, opposite, traceScope} from './graphLayout';
import type {Network, Scope} from './graphLayout';
import {GraphCanvas, labelOf, lineTone} from './GraphCanvas';
import type {View} from './GraphCanvas';

const blankView:View={id:'',depth:1,relation:''};
const matches=(net:Network,n:GraphNode,term:string)=>(labelOf(n,net)+' '+(n.data.preview??'')+' '+(n.data.reason??'')+' '+n.id)
  .toLowerCase().includes(term.trim().toLowerCase());

// 全图检索与当前路径相互独立，长档案不再截断到前 180 个候选。
const SearchNode=memo(function SearchNode({net,pivot,pick}:{net:Network;pivot:GraphNode;pick:(id:string)=>void}){
  const [kind,change]=useState('');
  const [keyword,query]=useState('');
  const candidates=useMemo(()=>[...net.nodes.values()].filter(n=>(!kind||n.kind===kind)&&matches(net,n,keyword)),[net,kind,keyword]);
  const options=useMemo(()=>candidates.map(n=><option key={n.id} value={n.id}>{nodeKinds[n.kind]} · {excerpt(labelOf(n,net),38)}</option>),[candidates,net]);
  return <>
    <select aria-label="节点类型" value={kind} onChange={e=>change(e.target.value)}>
      <option value="">所有节点</option>{Object.entries(nodeKinds).map(([k,v])=><option key={k} value={k}>{v}</option>)}</select>
    <label className="search-bar"><Search size={15}/><input type="search" aria-label="搜索图节点" value={keyword} placeholder="原文、主张或编号"
      onChange={e=>query(e.target.value)} onKeyDown={e=>{if(e.key==='Enter'&&!e.nativeEvent.isComposing&&candidates.length)pick(candidates[0].id);}}/></label>
    <select aria-label="选择图节点" value={!keyword&&!kind?pivot.id:''} onChange={e=>pick(e.target.value)}>
      <option value="" disabled>{candidates.length?'选择命中项 · '+candidates.length:'没有匹配的节点'}</option>{options}</select>
  </>;
});

// 目录收录本次展开可达的所有节点。可以定位卡片并保留中心主张，也可以直接深入。
function Directory({net,scope,focus,show,close}:{net:Network;scope:Scope;focus:(id:string)=>void;show:(id:string)=>void;close:()=>void}){
  const [kind,change]=useState(''),[term,query]=useState('');
  const [count,more]=useState(40);
  const all=[...scope.steps.values()];
  const list=all.filter(s=>{const n=net.nodes.get(s.id)!;return (!kind||kind===n.kind)&&matches(net,n,term);});
  return <Modal title="关联目录" close={close} wide>
    <div className="modal-body directory">
      <div className="directory-kind">
        <button aria-pressed={!kind} onClick={()=>change('')}>全部 {all.length}</button>
        {Object.entries(nodeKinds).map(([k,title])=>{
          const total=all.filter(s=>net.nodes.get(s.id)!.kind===k).length;
          return total?<button key={k} aria-pressed={kind===k} onClick={()=>change(k)}>{title} {total}</button>:null;
        })}
      </div>
      <label className="search-bar"><Search size={16}/><input type="search" aria-label="搜索关联节点" placeholder="在已展开的关系中查找" value={term} onChange={e=>query(e.target.value)}/></label>
      <div className="directory-rows">{list.slice(0,count).map(s=>{
        const n=net.nodes.get(s.id)!;
        return <div key={s.id}>
          <button className="plain" onClick={()=>focus(s.id)}><span><small>{nodeKinds[n.kind]}　·　第 {s.depth} 层</small>
            <b>{excerpt(labelOf(n,net),70)}</b></span><ArrowRight size={15}/></button>
          <button onClick={()=>show(s.id)}><LocateFixed size={14}/>图中显示</button>
        </div>;
      })}</div>
      {count<list.length&&<button className="plain more" onClick={()=>more(n=>n+40)}>显示更多 · 还剩 {list.length-count} 项</button>}
      {!list.length&&<p className="muted">{all.length?'没有匹配的节点':'当前筛选下没有关联节点'}</p>}
    </div>
  </Modal>;
}

// 冲突优先，但只依据当前审阅挑选入口，不把候选证据当作支持。
export function GraphView(){
  const desk=useDesk();
  return <GraphExplorer {...desk}/>;
}

type ExplorerProps=Pick<DeskContext,'route'|'jump'|'review'|'source'>&Partial<Pick<DeskContext,'current'|'select'|'ask'>>&{
  detail:Pick<Detail,'task'|'summary'|'corpus'|'audit'|'graph'|'report'|'historical'|'history'|'impact'>;
  onClaim?:(id:string)=>void;
  openGround?:(claimId:string,evidenceId:string)=>void;
};
// 两个入口复用同一张图。汇报模式不提供助手，切换到其他有效主张时同步后续核查目标。
export function GraphExplorer({detail:d,route,jump,current={},select,ask,review,source,onClaim,openGround}:ExplorerProps){
  const graph=d.graph!;
  const net=useMemo(()=>indexGraph(graph),[graph]);
  const index=net.nodes;
  const [view,setView]=useState<View>({...blankView,id:route.node||current.claim_id||current.graph_node_id||''});
  const [back,stack]=useState<View[]>([]);
  const [wide,full]=useState(false);
  const [directory,browse]=useState(false);
  const [find,search]=useState(false);
  const [reading,read]=useState(false);
  const root=useRef<HTMLDivElement>(null);
  const conflicts=d.audit.filter(a=>a.kind==='forward'&&a.status==='current')
    .flatMap(a=>a.claims).filter(c=>c.verdict==='contradicted');
  const priority=conflicts.find(c=>new Set(c.evidence.map((e:{relation:string})=>e.relation)).size>1)??conflicts[0];
  const initial=index.get(priority?.claim_id)
    ??graph.nodes.find(n=>n.kind==='Claim'&&n.data.status!=='stale')??graph.nodes.find(n=>n.kind==='Finding')??graph.nodes[0];
  const pivot=index.get(view.id)??initial;
  const scope=useMemo(()=>pivot?traceScope(net,pivot,view.depth,view.relation,view.depth===1):undefined,[net,pivot,view.depth,view.relation]);
  const changed=useMemo(()=>new Set<string>(d.history.length>1?[...(d.impact.direct??[]),...(d.impact.indirect??[])]:[]),[d.impact,d.history]);
  useEffect(()=>{
    if(!wide||directory||reading)return;
    const leave=(e:KeyboardEvent)=>{if(e.key==='Escape'){e.preventDefault();full(false);}};
    document.addEventListener('keydown',leave);return ()=>document.removeEventListener('keydown',leave);
  },[wide,directory,reading]);
  useEffect(()=>{root.current?.parentElement?.scrollTo(0,0);},[pivot?.id,wide]);
  if(!pivot||!scope)return <Blank title={d.historical?'历史快照未留存完整依赖图':d.task.origin==='legacy'?'旧版档案没有可重放的证据图':'暂无可用关系'}><button onClick={()=>jump('report')}>返回报告</button></Blank>;

  function update(delta:Partial<View>){setView(v=>({...v,...delta}));}
  function focus(id:string){
    if(!index.has(id)||pivot.id===id)return;
    stack(v=>[...v.slice(-29),{...view,id:pivot.id}]);
    setView({...blankView,id,zoom:view.zoom,relation:view.relation});browse(false);search(false);
    if(index.get(id)?.kind==='Claim')onClaim?.(id);
  }
  function restore(){
    const id=back.at(-1)!.id;
    if(index.get(id)?.kind==='Claim')onClaim?.(id);
    setView(back.at(-1)!);stack(b=>b.slice(0,-1));
  }
  function reveal(id:string){
    browse(false);
    requestAnimationFrame(()=>{
      const item=[...(root.current?.querySelectorAll<HTMLButtonElement>('.node')??[])].find(el=>el.dataset.node===id);
      item?.focus({preventScroll:true});item?.scrollIntoView({block:'nearest',inline:'center'});
    });
  }
  const anchor=pivot.kind==='Claim'?graph.edges.find(e=>e.source===pivot.id&&e.kind==='derived_from'&&e.target.startsWith('paragraph:'))?.target.slice(10):
    pivot.kind==='Paragraph'?pivot.data.paragraph_id:pivot.kind==='Audit'&&pivot.data.kind==='forward'?pivot.data.target:undefined;
  const target:Target={paragraph_id:anchor,claim_id:pivot.kind==='Claim'&&pivot.data.status!=='stale'?pivot.id:undefined,
    evidence_ids:pivot.kind==='Evidence'?[pivot.id]:[],chapter_id:pivot.data.chapter_id};
  const selectedEvidence=pivot.kind==='Evidence';
  const nodeQuestion:Record<string,string>={Source:'概述这份材料',Finding:'这条研究发现有哪些依据？',Audit:'解释这条审阅记录'};
  const isRecord=!!nodeQuestion[pivot.kind];
  // 图谱中的要求文件只供研究规划，失效的审阅节点只允许查看历史详情。
  const canAsk=pivot.data.status!=='stale'&&(isRecord||anchor||selectedEvidence)
    &&(pivot.kind!=='Source'||pivot.data.role==='reference')
    &&(!selectedEvidence||index.get(pivot.data.source_id)?.data.role==='reference');
  const linked=(net.links.get(pivot.id)??[]).filter(e=>!view.relation||e.kind===view.relation);
  function nodeAction(action:()=>void){read(false);full(false);action();}
  const heading=<div className="inspect-head">
    <div className="small-line"><span className="tag">{nodeKinds[pivot.kind]}</span>
      {anchor&&<b>{locate(d,target)}</b>}{pivot.data.verdict&&<b>{verdicts[pivot.data.verdict]}</b>}{pivot.data.status==='stale'&&<b className="warning">判断已失效</b>}</div>
    <div className="actions compact">
      {selectedEvidence&&<button className="primary" onClick={()=>nodeAction(()=>source(pivot.id))}><FileSearch size={15}/>核对原文</button>}
      {pivot.kind==='Source'&&<button onClick={()=>jump('materials',{anchor:pivot.id})}>打开材料</button>}
      {!d.historical&&target.claim_id&&<button onClick={()=>jump('brief',{anchor:'impact',node:target.claim_id})}>影响分析</button>}
      {anchor&&<><button onClick={()=>{select?.(target);jump('report',{anchor});}}><BookOpen size={14}/>定位报告</button>
        <button onClick={()=>nodeAction(()=>review(target))}><ShieldCheck size={14}/>审阅判断</button></>}
      {canAsk&&ask&&<button onClick={()=>nodeAction(()=>isRecord?ask({graph_node_id:pivot.id},nodeQuestion[pivot.kind]):ask(target))}><MessageCircleQuestion size={14}/>询问研序</button>}
    </div>
  </div>;
  const copy=<div className="inspect-copy">
    <h3>{labelOf(pivot,net)}</h3>
    {pivot.data.preview&&<p>{pivot.data.preview}</p>}
    {pivot.data.reason&&<p><b>审阅理由　</b>{pivot.data.reason}</p>}
  </div>;
  // 放大阅读保留展开层级与平移位置，只给有明确判断的原文标注支持或反驳。
  const grounds=new Map<string,Set<string>>();
  for(const e of linked){
    if(e.target!==pivot.id||index.get(e.source)?.kind!=='Evidence'||!['supports','contradicts','qualifies'].includes(e.kind))continue;
    if(!grounds.has(e.source))grounds.set(e.source,new Set());
    grounds.get(e.source)!.add(e.kind);
  }
  return <div ref={root} className={'graph-page page-width'+(wide?' immersive':'')}>
    <div className={'graph-picks'+(find?' searching':'')}>
      <div className="graph-name"><GitFork size={22}/><h1>证据图</h1><span>{format(graph.nodes.length)} 节点 · {format(graph.edges.length)} 关系</span></div>
      <button className="graph-search-toggle" aria-expanded={find} onClick={()=>search(!find)}><Search size={15}/>{find?'收起':view.relation?relations[view.relation]:'筛选'}</button>
      <SearchNode key={pivot.id} net={net} pivot={pivot} pick={focus}/>
      <select value={view.relation} aria-label="关系筛选" onChange={e=>update({relation:e.target.value})}><option value="">全部关系</option>
        {[...new Set(graph.edges.map(e=>e.kind))].map(k=><option value={k} key={k}>{relations[k]??k}</option>)}</select>
      {onClaim?<button onClick={()=>read(true)}><BookOpen size={15}/>放大阅读</button>:
        <button onClick={()=>jump('report',{anchor:anchor||current.paragraph_id})}><BookOpen size={15}/>返回报告</button>}
    </div>
    <GraphCanvas net={net} pivot={pivot} scope={scope} view={view} changed={changed} update={update} wide={wide}
      full={()=>full(!wide)} focus={focus} back={back.length?restore:undefined} directory={()=>browse(true)} read={()=>read(true)}/>
    {!onClaim&&<section className="graph-details">
      {heading}{copy}
      <details><summary>直接关系 · {linked.length} 条</summary>
        <div className="linked">{linked.map((e,i)=>{
          const other=index.get(opposite(e,pivot.id))!;
          return <button className="plain" key={i} onClick={()=>focus(other.id)}><b style={{color:lineTone(e.kind)}}>{e.source===pivot.id?'→ ':'← '}{relations[e.kind]??e.kind}</b>
            <span>{nodeKinds[other.kind]} · {excerpt(labelOf(other,net),78)}</span><ArrowRight size={13}/></button>;
        })}</div>
      </details>
      <details><summary>节点标识</summary><code>{pivot.id}</code></details>
    </section>}
    {directory&&<Directory net={net} scope={scope} focus={focus} show={reveal} close={()=>browse(false)}/>}
    {reading&&<Modal title="放大阅读" close={()=>read(false)} wide>
      <div className="modal-body node-reading">
        {heading}{copy}
        {grounds.size>0&&<div className="reading-sources">{[...grounds].map(([id,kinds])=>{
          const other=index.get(id)!;
          return <button key={id} title="核对原文" onClick={()=>nodeAction(()=>openGround?openGround(pivot.id,id):source(id))}>
            <span>{[...kinds].map(kind=><b key={kind} className={'tag '+kind}>{relations[kind]}</b>)}{labelOf(other,net)}<ArrowRight size={16}/></span>
            {other.data.preview&&<p><small>节选　</small>{other.data.preview}</p>}
          </button>;
        })}</div>}
      </div>
    </Modal>}
  </div>;
}

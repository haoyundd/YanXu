import {useLayoutEffect, useRef, useState} from 'react';
import {ArrowRight, BookOpen, ChevronRight, FileSearch, GitFork, ListTree, Search, SquareArrowOutUpRight} from 'lucide-react';
import {Blank, Modal, duration, excerpt, format, shortName} from './ui';
import type {Row} from './ui';
import {claimsForFinding} from './briefing';
import type {CoverageCell, SectionProps} from './briefing';
import {SourceSearch} from './SourceSearch';

// 只滚动列表自身，让窄屏用户能看到当前选中的问题或章次，外层标题保持原位。
function useRevealChoice(){
  const ref=useRef<HTMLDivElement>(null);
  useLayoutEffect(()=>{
    const list=ref.current;
    const selected=list?.querySelector('button[aria-pressed=true]');
    if(!list||!selected)return;
    const box=list.getBoundingClientRect(),item=selected.getBoundingClientRect();
    if(item.bottom>box.bottom||item.top<box.top)list.scrollTop+=item.top-box.top-(box.height-item.height)/2;
    if(item.right>box.right||item.left<box.left)list.scrollLeft+=item.right-box.right+8;
  },[]);
  return ref;
}

// 从登记的研究问题打开对应发现，保留适用条件与原始片段，不能用最终稿反推研究过程。
export function Study({d,index,claim,open,step,go}:SectionProps){
  const [details,more]=useState(false);
  const questionList=useRevealChoice();
  const topics=d.topics??[];
  const all:Row[]=d.research?.findings??[];
  const linked=all.find(f=>claim?.paragraph.findings.includes(f.id));
  const [topic,setTopic]=useState(()=>Math.max(0,topics.findIndex(t=>t.id===linked?.question_id)));
  const q=topics[topic];
  const related=q?all.filter(f=>f.question_id===q.id):all;
  const [selected,select]=useState(()=>Math.max(0,related.findIndex(f=>f.id===linked?.id)));
  const finding=related[selected];
  const inReport=claimsForFinding(index,finding?.id);
  // 调整讲解焦点后，下一页仍指向选中发现实际进入的正文段落。
  function chooseFinding(i:number,n:number){
    setTopic(i);select(n);
    const f=topics[i]?all.filter(f=>f.question_id===topics[i].id)[n]:all[n];
    const first=claimsForFinding(index,f?.id)[0];
    if(first)step('study',first.id);
  }
  const refs=[...new Set<string>((finding?.evidence??[]).map((e:Row)=>e.evidence_id).filter(Boolean))].map(index.resolve);
  const task=d.task,s=d.summary;
  const counts=[
    ['上传材料',d.corpus.sources.length,'份'],['研究问题',topics.length,'个'],['研究发现',all.length,'条'],
    ['报告正文',index.paragraphs.length,'段'],['审阅主张',index.claims.length,'条']
  ] as const;
  return <>
    <div className="brief-heading"><h1>{task.title}</h1><div className="brief-tools">
      <button onClick={()=>more(true)}>任务要求</button>
      <button onClick={()=>go({id:task.id,page:'events'})}>执行记录<SquareArrowOutUpRight size={14}/></button>
    </div></div>
    <div className="study-pipeline">{counts.map(([name,n,unit],i)=><div key={name}>
      <span>{name}</span><b>{format(n)}</b><small>{unit}</small>{i<counts.length-1&&<ChevronRight size={19}/>}
    </div>)}</div>
    <div className="brief-split">
      <article className="brief-panel">
        <div className="brief-caption"><ListTree size={17}/><h2>研究问题</h2><small>选一个问题，看对应发现</small></div>
        <div className="brief-topics" ref={questionList}>{topics.map((t,i)=>
          <button key={t.id} aria-pressed={topic===i} onClick={()=>chooseFinding(i,0)} title={t.question}>
            <b>{String(i+1).padStart(2,'0')}</b><span>{t.question}</span><ChevronRight size={16}/>
          </button>)}
          {!topics.length&&<Blank title={task.origin==='legacy'?'旧版没有分项研究记录':'尚未登记研究问题'}>
            {task.instructions&&<p>{task.instructions}</p>}<button onClick={()=>go({id:task.id,page:'materials'})}>浏览材料</button></Blank>}
        </div>
      </article>
      <article className="brief-panel study-finding">
        <div className="brief-caption"><BookOpen size={17}/><h2>研究发现</h2>
          <div className="brief-segments">{related.map((f,i)=><button key={f.id} aria-pressed={i===selected} onClick={()=>chooseFinding(topic,i)}>发现 {i+1}</button>)}</div>
        </div>
        <div className="brief-pad" key={finding?.id}>
          {q&&<h3>{q.question}</h3>}
          {finding?<><p className="finding-text">{finding.statement}</p>
            {finding.conditions&&<p className="finding-note"><b>适用条件</b>{finding.conditions}</p>}
            <div className="brief-tools finding-actions">
              {refs.map((p,i)=><button key={p.evidence_id} className="soft" onClick={()=>open(p)} title={p.source_name+' · '+p.location}>
                {refs[i-1]?.source_id!==p.source_id&&<><FileSearch size={15}/>{shortName(p.source_name)} · </>}{p.location}</button>)}
              {task.origin!=='legacy'&&<button onClick={()=>step('graph','finding:'+finding.id)}><GitFork size={15}/>追溯发现</button>}
              {!!inReport.length&&<button className="primary" onClick={()=>step('claim',inReport[0].id)}>核对相关段落<ArrowRight size={15}/></button>}
            </div></>:<p className="brief-muted">该问题尚无可展示的研究发现。</p>}
        </div>
      </article>
    </div>
    <div className="brief-run">
      <span>正文 <b>{format(s.characters)} 汉字</b></span>
      <span>模型调用 <b>{format(task.usage?.calls)} 次</b></span>
      <span>Token <b>{format(task.usage?.tokens)}</b></span>
      <span>执行用时 <b>{duration(task.active_seconds??task.runtime_seconds)}</b></span>
      {task.error_type==='BudgetStop'&&<strong>预算暂停 · 保留审阅稿</strong>}
    </div>
    {details&&<Modal title="任务要求" close={()=>more(false)} wide><div className="modal-body study-instructions">
      <h3>{task.title}</h3><p>{task.instructions||d.research?.plan?.question||'未保留文字要求。'}</p>
      {d.corpus.sources.filter(s=>s.role==='requirements').map(s=><button key={s.source_id} onClick={()=>go({id:task.id,page:'materials',anchor:s.source_id})}>{s.name}<ArrowRight size={15}/></button>)}
    </div></Modal>}
  </>;
}

// 覆盖统计按正文中不同段落去重。规则未点名的空白格只表示没有引用，不等于缺证。
export function Coverage({d,index,claim,open,go,step,root}:SectionProps){
  const {sources,chapters,columns,cited}=index;
  const cells=columns.flat();
  const [chosen,select]=useState<CoverageCell|undefined>(()=>{
    const related=cells.filter(c=>c.chapter.id===claim?.paragraph.chapter);
    return related.find(c=>c.gap)??related.find(c=>c.cited.some(p=>p===claim?.paragraph))??
      cells.find(c=>c.gap)??cells.find(c=>c.cited.length)??cells[0];
  });
  const [search,show]=useState(false);
  const table=useRevealChoice();
  const gaps:Row[]=d.coverage?.missing??[];
  const flagged=chosen?.gap;
  const chapter=chosen?.chapter;
  const id=d.task.id;
  const source=chosen?.source;
  return <>
    <div className="brief-heading"><div><h1>每一章用了哪些材料？</h1><p>正文引用 {cited.size} / {sources.length} 份参考材料
      {d.corpus.sources.length>sources.length?' · 已排除任务要求':''}{gaps.length>0&&<strong>　{gaps.length} 项覆盖提示{d.coverage.retrospective?'（按现行规则回看）':''}</strong>}</p></div>
      <div className="brief-tools"><button onClick={()=>go({id,page:'materials'})}>材料库<SquareArrowOutUpRight size={14}/></button>
        <button className="primary" disabled={!sources.length} onClick={()=>show(true)}><Search size={16}/>跨材料查找</button></div></div>
    {sources.length&&chapters.length?<div className="coverage-layout">
      <article className="brief-panel matrix-panel">
        <div className="brief-caption"><h2>引用分布</h2><small>数字为引用段落数 · 点击格子查看</small></div>
        <div className="matrix-scroll" ref={table}>
          <table className="brief-matrix"><thead><tr><th>参考材料</th>
            {chapters.map((ch,i)=><th scope="col" key={ch.id} title={ch.title}>第 {i+1} 章</th>)}</tr></thead>
            <tbody>{sources.map((s,i)=><tr key={s.source_id}>
              <th scope="row" title={s.name}><span>{shortName(s.name)}</span><small>{s.name.split('.').at(-1)?.toUpperCase()}</small></th>
              {columns.map(col=>{
                const cell=col[i],n=cell.cited.length,missing=cell.gap;
                const label=missing?(missing.mode==='any_of'?'选一':'待补'):n?n:'—';
                return <td key={cell.chapter.id}><button className={missing?'gap':n>2?'many':n?'some':''}
                  aria-pressed={chosen===cell} title={cell.chapter.title+' · '+s.name}
                  aria-label={cell.chapter.title+' · '+s.name+' · '+(missing?label:n+' 段')}
                  onClick={()=>select(cell)}>{label}</button></td>;
              })}</tr>)}</tbody>
          </table>
        </div>
        <div className="matrix-legend"><span>— 未引用</span><span>1–2 段</span><span>3 段以上</span>
          <span>规则提示</span></div>
      </article>
      {chosen&&source&&chapter&&<article className="brief-panel matrix-inspect">
        <div className="brief-caption"><h2>第 {chapters.indexOf(chapter)+1} 章 · {chapter.title}</h2></div>
        <div className="brief-pad" key={chapter.id+source.source_id}>
          <h3>{source.name}</h3>
          {flagged?<p className="finding-note caution">{flagged.mode==='any_of'?'本章需从备选材料中至少引用一份。可选材料有 '+flagged.missing.join('、')+'。':'该章要求引用这份材料，正文中还没有对应引文。请先核对原文能否支持本章论点。'}</p>:
            <p className="brief-muted">{chosen.cited.length?'本章有 '+chosen.cited.length+' 段引用这份材料。':'本章未引用这份材料。没有针对这一格的缺项提示。'}</p>}
          <div className="brief-tools"><button onClick={()=>go({id,page:'materials',anchor:source.source_id})}><FileSearch size={15}/>查看材料</button>
            {chapter.paragraphs.length>0&&<button onClick={()=>go({id,page:'report',anchor:chapter.paragraphs[0].id})}>读本章</button>}</div>
          {chosen.cited.map(p=>{
            const claim=index.claims.find(c=>c.paragraph===p&&c.evidence.some(e=>e.source_id===source.source_id));
            return <div className="matrix-citation" key={p.id}>
              <button className="plain" onClick={()=>go({id,page:'report',anchor:p.id})}>第 {p.number} 段 · {excerpt(p.text,68)}<ChevronRight size={14}/></button>
              <div className="brief-tools">{p.citations.filter(r=>r.source_id===source.source_id).map(r=>
                <button key={r.evidence_id} onClick={()=>open(r)}>{r.location}</button>)}
                {claim&&<button className="soft" onClick={()=>step('claim',claim.id)}>核对主张</button>}</div>
            </div>;
          })}
        </div></article>}
    </div>:<Blank title={chapters.length?'没有可供分析的参考材料':'尚无已登记的正文，可先查找材料'}/>}
    {search&&<SourceSearch root={root} sources={sources} close={()=>show(false)}/>}
  </>;
}

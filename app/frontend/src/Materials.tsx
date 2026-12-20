import {useEffect, useRef, useState} from 'react';
import {ArrowDownToLine, ChevronLeft, ChevronRight, ExternalLink, FileText, GitFork, MessageCircleQuestion, Search, Table2} from 'lucide-react';
import {Blank, Wait, excerpt, relations, useData, useDesk} from './ui';
import {Highlight, preview} from './SourceText';
import {SourceSearch} from './SourceSearch';
import type {Row} from './ui';

// 只取当前原件的一页，搜索在全件范围进行。切换来源或查询时重置游标。
export function Materials(){
  const {detail:d,route,root,link,source,ask,point,graph}=useDesk();
  const files=d.corpus.sources;
  const [searchAll,showSearch]=useState(false);
  const [sid,open]=useState(route.anchor||files[0]?.source_id);
  const [query,input]=useState('');
  const [term,search]=useState('');
  const [offset,move]=useState(0);
  const [comparing,compare]=useState<string[]>([]);
  const chosen=files.find(s=>s.source_id===sid)??files[0];
  const limit=18;
  const result=useData(chosen?link('/materials/'+encodeURIComponent(chosen.source_id)+'?offset='+offset+'&limit='+limit+'&q='+encodeURIComponent(term)):undefined);
  useEffect(()=>{
    const handle=setTimeout(()=>{move(0);search(query.trim());},260);
    return ()=>clearTimeout(handle);
  },[query]);
  if(!chosen)return <Blank title={d.past_materials_unavailable?'该版未保留原件快照':'暂时没有已解析的材料'}/>;
  const reference=chosen.role==='reference';
  return <div className="materials page-width">
    <div className="page-title"><div><h1>材料库</h1><p>{files.length} 份上传材料 · {d.coverage.references} 份参考材料 · 本版引用 {d.coverage.cited.length} 份</p></div>
      {!d.historical&&d.coverage.references>0&&<button onClick={()=>showSearch(true)}><Search size={15}/>跨材料查找</button>}</div>
    {searchAll&&<SourceSearch root={root} sources={files} initial={query} close={()=>showSearch(false)}/>}
    <div className="library-layout">
      <div className="file-list">{files.map(f=><button key={f.source_id} className={chosen===f?'chosen':''}
        onClick={()=>{input('');search('');move(0);open(f.source_id);}}>
        <span className={'file-kind '+f.name.split('.').at(-1)?.toLowerCase()}>{f.name.split('.').at(-1)?.toUpperCase()}</span>
        <div><b title={f.name}>{f.name}</b><small>{f.role==='requirements'?'任务要求':d.coverage.cited.includes(f.name)?'正文已引用':'参考材料'} · {f.count} 处</small></div>
      </button>)}</div>
      <section className="block-list">
        <div className="source-title"><h3>{chosen.name}</h3><a className="button icon" title="打开原件" aria-label="打开原件" href={link('/source/'+encodeURIComponent(chosen.source_id))} download><ArrowDownToLine size={16}/></a></div>
        {!!chosen.limitations?.length&&<details className="source-limits"><summary>有 {chosen.limitations.length} 项解析限制</summary>
          {chosen.limitations.map((n,i)=><p key={i}>{n.message||n.detail||n.code||String(n)}</p>)}</details>}
        {!reference&&<p className="notice">任务要求仅用于约束研究，不作为事实依据。</p>}
        <label className="search-bar"><Search size={15}/><input placeholder="在这份原件中查找" value={query} onChange={e=>input(e.target.value)}/></label>
        {comparing.length>0&&<div className="compare-bar"><span>已选 {comparing.length} / 2 处</span><button className="plain" onClick={()=>compare([])}>清除</button>
          <button className="primary" disabled={comparing.length<2} onClick={()=>ask({evidence_ids:comparing},'这两处材料能否视为独立依据？')}>对照提问</button></div>}
        {!result.data?<Wait error={result.error} retry={result.retry}/>:<>
          <div className="pager"><span>{result.data.count?'第 '+(offset+1)+' – '+Math.min(offset+limit,result.data.count)+' 处':'没有匹配的段落'} · 共 {result.data.count} 处</span>
            <button className="icon" disabled={!offset} onClick={()=>move(offset-limit)} aria-label="上一页"><ChevronLeft size={16}/></button>
            <button className="icon" disabled={offset+limit>=result.data.count} onClick={()=>move(offset+limit)} aria-label="下一页"><ChevronRight size={16}/></button>
          </div>
          {result.data.blocks.map((b:Row)=><article key={b.block_id} className={'block'+(point?.id===b.block_id?' selected':'')}>
            <button className="plain block-preview" onClick={()=>source(b.block_id,{query:term})}>
              <b>{b.location}<ChevronRight size={14}/></b><p>{b.text.trim()?preview(b.text,term):'未提取到文字，可打开原件核对'}</p>
            </button>
            {reference&&!!b.text.trim()&&<div className="actions compact">
              <button className="plain" onClick={()=>ask({evidence_ids:[b.block_id]})}><MessageCircleQuestion size={14}/>询问研序</button>
              {!d.historical&&d.task.origin!=='legacy'&&<button className="plain" onClick={()=>graph(b.block_id,{evidence_ids:[b.block_id]})}><GitFork size={14}/>证据图</button>}
              <label><input type="checkbox" checked={comparing.includes(b.block_id)} disabled={comparing.length===2&&!comparing.includes(b.block_id)}
                onChange={e=>compare(e.target.checked?[...comparing,b.block_id]:comparing.filter(id=>id!==b.block_id))}/>加入对照</label>
            </div>}
          </article>)}
        </>}
      </section>
    </div>
  </div>;
}

// 右侧原文面板不跳出阅读页。表格既给出完整提取行，也提供逐列坐标和单位。
export function Original(){
  const {detail:d,point,link,source,graph,ask,jump}=useDesk();
  const data=useData(point?link('/evidence/'+encodeURIComponent(point.id)):undefined);
  const body=useRef<HTMLDivElement>(null);
  useEffect(()=>{
    const el=body.current;
    if(!el)return;
    el.scrollTop=0;
    const mark=el.querySelector('mark');
    if(mark&&mark.getBoundingClientRect().top>el.getBoundingClientRect().bottom-60)
      el.scrollTop=Math.max(0,mark.getBoundingClientRect().top-el.getBoundingClientRect().top-80);
  },[data.data,point]);
  if(!point)return <Blank title="选择一条引文"><p>点击报告中的引用，或从材料库打开一段原文。</p>
    <button onClick={()=>jump('materials')}>浏览材料</button></Blank>;
  if(!data.data)return <Wait error={data.error} retry={data.retry}/>;
  const {block:b,source:s,context:c}=data.data;
  const cells:Row[]=b.locator?.cells??[];
  const others:Row[]=[...(c?.unit_blocks??[]),...(c?.context_blocks??[])].filter(v=>v.block_id!==point.id);
  return <div className="pane-scroll source-pane" ref={body}>
    <div className="source-heading"><FileText size={17}/><h3>{s.name}</h3></div>
    <div className="small-line"><b>{b.location}</b>{point.role&&<span className="tag">{relations[point.role]||point.role}</span>}
      <a className="plain text-link" href={link('/source/'+encodeURIComponent(s.source_id))} download>打开原件<ExternalLink size={13}/></a></div>
    {!!cells.length&&<div className="cell-grid"><h4><Table2 size={15}/>表头与单元格</h4><table><tbody>{cells.map((cell,i)=>
      <tr key={cell.coordinate??i}><th>{cell.header??cell.coordinate}<small>{cell.coordinate}</small></th><td>{String(cell.value??'—')}</td></tr>)}</tbody></table></div>}
    <p className="raw-text">{b.text.trim()?<Highlight text={b.text} {...point}/>:'未提取到文字，请打开原件核对。'}</p>
    {s.role==='reference'&&<div className="actions compact">
      <button onClick={()=>ask({evidence_ids:[point.id]})}><MessageCircleQuestion size={14}/>问这段原文</button>
      {!d.historical&&d.task.origin!=='legacy'&&<button onClick={()=>graph(point.id,{evidence_ids:[point.id]})}><GitFork size={14}/>关系图</button>}
    </div>}
    {!!others.length&&<div className="context-blocks"><h4>表头、单位与相邻原文</h4>
      {others.map(o=><button key={o.block_id} className="plain" onClick={()=>source(o.block_id)}><b>{o.location}<ChevronRight size={14}/></b><span>{excerpt(o.text,280)}</span></button>)}</div>}
    <details><summary>核对定位信息</summary><code>{point.id}</code><small>原件 SHA-256</small><code>{s.sha256}</code></details>
  </div>;
}

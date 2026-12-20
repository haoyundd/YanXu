import {useEffect, useLayoutEffect, useMemo, useRef, useState} from 'react';
import type {CSSProperties, RefObject} from 'react';
import {ArrowDownToLine, BookOpen, ChevronDown, ChevronLeft, ChevronRight, Copy, FileCheck2, FileSearch, GitFork, History, List, Maximize2, MessageCircleQuestion, Minimize2, PencilLine, Search, ShieldCheck, SlidersHorizontal, X} from 'lucide-react';
import {Blank, excerpt, remember, remembered, useData, useDesk, usePreference, versionName} from './ui';
import type {Row, Target} from './ui';
import {intersect, offsetOf, paragraphIndex, segments} from './reading';
import {Delivery, Versions} from './Versions';

type Popup={target:Target; x:number; y:number};
type Hover={eid:string;x:number;y:number};
type Pref={font:number;wide:boolean;citations:boolean;risk:boolean;changes:boolean};
const defaults:Pref={font:17,wide:false,citations:true,risk:true,changes:true};

function getJump(el:HTMLElement,attr:'pid'|'chapter',id:string){
  return Array.from(el.querySelectorAll<HTMLElement>('[data-'+attr+']')).find(e=>e.dataset[attr]===id);
}

// 段落标识加段内相对位置可在改字号、面板调宽及跨页返回时恢复同一段。
function useReadingPosition(scroll:RefObject<HTMLDivElement|null>,key:string,anchor:string|undefined,report:Row|null,style:Pref){
  const [current,setChapter]=useState('');
  const [progress,setProgress]=useState(0);
  const saved=useRef<{id:string;ratio:number;top:number}>(remembered(key,{id:'',ratio:0,top:0}));
  const [flash,highlight]=useState('');
  function goto(id:string,chapter=false){
    const el=scroll.current;
    if(!el)return;
    const row=getJump(el,chapter?'chapter':'pid',id);
    if(row){
      el.scrollTop+=row.getBoundingClientRect().top-el.getBoundingClientRect().top-18;
      if(!chapter)highlight(id);
    }
  }
  useLayoutEffect(()=>{
    const el=scroll.current;
    if(!el||!report)return;
    const paragraphs=Array.from(el.querySelectorAll<HTMLElement>('[data-pid]'));
    const chapters=Array.from(el.querySelectorAll<HTMLElement>('[data-chapter]'));
    let update=0;
    const capture=()=>{
      const top=el.getBoundingClientRect().top+20;
      const first=paragraphs.find(p=>p.getBoundingClientRect().bottom>top);
      const section=chapters.filter(c=>c.getBoundingClientRect().top<=top+48).at(-1)??chapters[0];
      if(section)setChapter(section.dataset.chapter!);
      if(first){
        const r=first.getBoundingClientRect();
        saved.current={id:first.dataset.pid!,ratio:(top-r.top)/Math.max(1,r.height),top:el.scrollTop};
      }
      const max=el.scrollHeight-el.clientHeight;
      setProgress(max>0?Math.min(100,Math.round(100*el.scrollTop/max)):100);
    };
    const restore=()=>{
      const pos=saved.current,row=getJump(el,'pid',pos.id);
      if(!row||pos.top<10){el.scrollTop=pos.top;return;}
      const r=row.getBoundingClientRect();
      el.scrollTop+=r.top-el.getBoundingClientRect().top+r.height*pos.ratio-20;
    };
    if(anchor)goto(anchor);else restore();
    capture();
    const track=()=>{cancelAnimationFrame(update);update=requestAnimationFrame(capture);};
    let width=el.clientWidth;
    const observer=new ResizeObserver(()=>{
      if(width!==el.clientWidth){width=el.clientWidth;restore();capture();}
    });
    observer.observe(el);
    el.addEventListener('scroll',track,{passive:true});
    const store=()=>remember(key,saved.current);
    window.addEventListener('pagehide',store);
    return ()=>{cancelAnimationFrame(update);observer.disconnect();el.removeEventListener('scroll',track);window.removeEventListener('pagehide',store);store();};
  },[key,anchor,report]);
  const lastStyle=useRef(style);
  useLayoutEffect(()=>{
    if(lastStyle.current===style)return;
    lastStyle.current=style;
    const pos=saved.current,el=scroll.current;
    if(!el||!pos.id||pos.top<10)return;
    const row=getJump(el,'pid',pos.id);
    if(row){const r=row.getBoundingClientRect();el.scrollTop+=r.top-el.getBoundingClientRect().top+r.height*pos.ratio-20;}
  },[style]);
  useEffect(()=>{const timer=setTimeout(()=>highlight(''),2400);return ()=>clearTimeout(timer);},[flash]);
  return {current,progress,goto,flash};
}

function CitationPreview({hover}:{hover:Hover}){
  const {link,words}=useDesk();
  const result=useData(link('/evidence/'+encodeURIComponent(hover.eid)));
  const text=result.data?.block?.text??'';
  return <div className="citation-preview" role="tooltip" style={{left:hover.x,top:hover.y}}>
    <b>{words(hover.eid)}</b>{result.error?'当前原件无法验证':text?excerpt(text,105):'正在核对原文…'}</div>;
}

function SelectionMenu({popup,close}:{popup:Popup;close:()=>void}){
  const {ask,source,review,revise,select,notify}=useDesk();
  const s=popup.target;
  const trigger=(action:()=>void)=>{select(s);close();window.getSelection()?.removeAllRanges();action();};
  const first=s.evidence_ids?.[0];
  return <div className="selection-menu" role="toolbar" aria-label="选区操作" style={{left:popup.x,top:popup.y}}
    onMouseDown={e=>e.preventDefault()}>
    <button onClick={()=>trigger(()=>ask(s))}><MessageCircleQuestion size={14}/>询问研序</button>
    <button onClick={()=>trigger(()=>first?source(first):review(s))}><FileSearch size={14}/>查看证据</button>
    <button onClick={()=>trigger(()=>review(s))}><ShieldCheck size={14}/>查看审阅</button>
    <button onClick={()=>trigger(()=>revise(s))}><PencilLine size={14}/>提出修改</button>
    <button aria-label="复制选区" title="复制" onClick={()=>trigger(()=>void navigator.clipboard.writeText(s.selected_text!).then(()=>notify('已复制选中文字')).catch(()=>notify('请使用 Ctrl+C 复制所选文字')))}><Copy size={14}/></button>
    <button aria-label="关闭选区菜单" onClick={close}><X size={14}/></button>
  </div>;
}

function risk(c:Row,errors:Row[]){
  const records=errors.filter(e=>e.claim_id===c.claim_id);
  if(c.verdict==='contradicted'||records.some(e=>e.code==='numeric_fail'&&!['input_count','invalid_spec','invalid_span','partial_quantity'].includes(e.detail?.code)))return 'danger';
  if(records.length||!['supported','qualified'].includes(c.verdict))return 'warning';
  return 'good';
}

export function Reader(){
  const {detail:d,route,download,openVersion,source,review,graph,ask,revise,select,current,words,focus,setFocus,jump}=useDesk();
  const [prefs,prefer]=usePreference<Pref>('reader',defaults);
  const [menu,show]=useState('');
  const [query,find]=useState('');
  const [hit,move]=useState(0);
  const [popup,pop]=useState<Popup|null>(null);
  const [hover,preview]=useState<Hover|null>(null);
  const timer=useRef<number|undefined>(undefined);
  const scroll=useRef<HTMLDivElement>(null);
  const [dialog,open]=useState('');
  const chapters:Row[]=d.report?.chapters??[];
  const rows=useMemo(()=>paragraphIndex(d.report),[d.report]);
  const key='position.'+d.task.id+'.'+(d.report_revision??'legacy');
  const position=useReadingPosition(scroll,key,route.anchor,d.report,prefs);
  const audits=useMemo(()=>new Map(d.audit.filter(a=>a.kind==='forward').map(a=>[a.target,a])),[d.audit]);
  const problems:Row[]=d.checks.errors??[];
  const numbers=useMemo(()=>{
    const refs=new Map<string,number>();
    rows.forEach(({content})=>content.citations?.forEach((c:Row)=>c.evidence_ids.forEach((e:string)=>{if(!refs.has(e))refs.set(e,refs.size+1);})));
    return refs;
  },[rows]);
  const changed=new Set<string>(d.history.length>1&&!d.historical?(d.impact.direct??[]).filter((s:string)=>s.startsWith('paragraph:')).map((s:string)=>s.slice(10)):[]);
  const matches=useMemo(()=>query.trim()?[...rows.entries()].filter(([,v])=>v.content.text.toLowerCase().includes(query.trim().toLowerCase())).map(([pid])=>pid):[],[rows,query]);
  useEffect(()=>{
    if(matches.length)position.goto(matches[hit]??matches[0]);
  },[query,hit]);
  function hide(){clearTimeout(timer.current);preview(null);}
  function tooltip(eid:string,el:HTMLElement){
    hide();
    if(!window.matchMedia('(hover:hover)').matches)return;
    const r=el.getBoundingClientRect();
    timer.current=window.setTimeout(()=>preview({eid,x:Math.max(10,Math.min(innerWidth-328,r.left-28)),
      y:r.top<190?r.bottom+7:r.top-169}),290);
  }
  useEffect(()=>{
    const dismiss=(e:Event)=>{
      const el=e.target as HTMLElement;
      if(!el.closest('.selection-menu'))pop(null);
      if(!el.closest('.reading-tools,.toc-drawer'))show('');
    };
    const escape=(e:KeyboardEvent)=>{
      if(e.key==='Escape'){show('');pop(null);hide();}
      if((e.ctrlKey||e.metaKey)&&e.key==='f'&&!document.querySelector('dialog[open]')){
        e.preventDefault();show('search');
      }
    };
    document.addEventListener('pointerdown',dismiss);document.addEventListener('keydown',escape);
    return ()=>{document.removeEventListener('pointerdown',dismiss);document.removeEventListener('keydown',escape);clearTimeout(timer.current);};
  },[]);

  // 只接受同一正文段落内的连续划选。浏览器跨行换行与引文按钮不改变原文坐标。
  function selected(){
    const choice=window.getSelection();
    if(!choice?.rangeCount||choice.isCollapsed)return;
    const range=choice.getRangeAt(0);
    const root=(range.startContainer.nodeType===1?range.startContainer as Element:range.startContainer.parentElement)?.closest<HTMLElement>('[data-body]');
    if(!root||!root.contains(range.endContainer)||!scroll.current?.contains(root))return;
    const pid=root.dataset.body!,p=rows.get(pid)?.content;
    if(!p)return;
    const start=offsetOf(root,range.startContainer,range.startOffset),end=offsetOf(root,range.endContainer,range.endOffset);
    const text=Array.from(p.text).slice(start,end).join('');
    if(!text.trim())return;
    const record=audits.get(pid);
    const claims:Row[]=record?.status==='current'?record.claims.filter((c:Row)=>intersect(c,start,end)):[];
    const eids:string[]=Array.from(new Set<string>([...(p.citations??[]).filter((c:Row)=>intersect(c,start,end)).flatMap((c:Row)=>c.evidence_ids),
      ...claims.flatMap(c=>c.evidence.map((ref:Row)=>ref.evidence_id))])).filter(e=>!!d.locations[e]).slice(0,16);
    const target={chapter_id:root.dataset.owner,paragraph_id:pid,claim_id:claims.length===1?claims[0].claim_id:undefined,
      selected_text:text,start,end,evidence_ids:eids};
    const r=range.getBoundingClientRect();
    pop({target,x:Math.max(10,Math.min(innerWidth-482,r.left+r.width/2-220)),y:r.top<100?r.bottom+8:r.top-53});
    hide();
  }
  if(!d.report)return <Blank title="尚无已登记的报告"><p>研究完成写作并正式登记后，可在这里阅读和查证。</p><button onClick={()=>jump('events')}>查看研究进度</button></Blank>;
  const canGraph=!d.historical&&d.task.origin!=='legacy';
  const toc=<><h4>章节目录</h4>{chapters.map((ch,i)=><button key={ch.chapter_id} className={position.current===ch.chapter_id?'chosen':''}
    onClick={()=>{position.goto(ch.chapter_id,true);show('');}}><small>{String(i+1).padStart(2,'0')}</small><span>{ch.title}</span></button>)}
    <footer>阅读进度 <b>{position.progress}%</b></footer></>;
  return <div className="reader">
    <div className="reading-tools">
      <button className="icon toc-trigger" title="章节目录" aria-label="章节目录" onClick={()=>show(menu==='toc'?'':'toc')}><List size={17}/></button>
      <button className="plain version-label" onClick={()=>open('versions')} disabled={d.task.origin==='legacy'}><History size={15}/>{versionName(d)}<ChevronDown size={13}/></button>
      <span className={'draft-label'+(d.delivery.delivered||d.task.review_delivered?' complete':'')}>{d.historical?'历史稿':d.delivery.delivered?'已交付':d.task.review_delivered?'审阅稿已交付':d.delivery.delivery_kind==='review'?'审阅稿':'登记稿'}</span>
      <div className="push"/>
      <button className="icon" title="搜索正文" aria-label="搜索正文" onClick={()=>show(menu==='search'?'':'search')}><Search size={16}/></button>
      <button className="icon" title="阅读设置" aria-label="阅读设置" onClick={()=>show(menu==='prefs'?'':'prefs')}><SlidersHorizontal size={16}/></button>
      <button className="icon" title={focus?'退出专注':'专注阅读'} aria-label={focus?'退出专注':'专注阅读'} onClick={()=>setFocus(!focus)}>{focus?<Minimize2 size={16}/>:<Maximize2 size={16}/>}</button>
      {!d.historical&&<button className="icon" title="Word 与版面核验" aria-label="Word 与版面核验" onClick={()=>open('delivery')}><FileCheck2 size={17}/></button>}
      {d.delivery.delivery_kind&&<a className="button soft word-download" aria-label="下载 Word" title="下载 Word" href={download} download><ArrowDownToLine size={15}/><span>Word</span></a>}
      {menu==='search'&&<div className="reading-pop search-pop">
        <input autoFocus aria-label="输入正文关键词" placeholder="查找正文段落" value={query} onKeyDown={e=>{
          if(e.key==='Enter'&&matches.length)move(v=>(v+(e.shiftKey?matches.length-1:1))%matches.length);
        }} onChange={e=>{find(e.target.value);move(0);}}/>
        <small>{matches.length?hit+1:0}/{matches.length} 段</small>
        <button className="icon" disabled={!matches.length} onClick={()=>move(v=>(v-1+matches.length)%matches.length)} aria-label="上一处"><ChevronLeft size={15}/></button>
        <button className="icon" disabled={!matches.length} onClick={()=>move(v=>(v+1)%matches.length)} aria-label="下一处"><ChevronRight size={15}/></button>
        <button className="icon" aria-label="关闭搜索" onClick={()=>{find('');show('');}}><X size={16}/></button>
      </div>}
      {menu==='prefs'&&<div className="reading-pop prefs">
        <div className="scale"><button disabled={prefs.font<=14} onClick={()=>prefer({...prefs,font:prefs.font-1})}>A−</button> {prefs.font}px
          <button disabled={prefs.font>=24} onClick={()=>prefer({...prefs,font:prefs.font+1})}>A+</button></div>
        {([['wide','加宽页面'],['citations','显示引文'],['risk','显示审阅风险'],['changes','标记本轮修改']] as const).map(([k,v])=>
          <label key={k}><input type="checkbox" checked={prefs[k]} onChange={e=>prefer({...prefs,[k]:e.target.checked})}/>{v}</label>)}
        <button className="plain" onClick={()=>prefer(defaults)}>恢复默认</button>
      </div>}
      {menu==='toc'&&<div className="reading-pop toc toc-drawer">{toc}</div>}
    </div>
    <div className="reading-progress"><div style={{width:position.progress+'%'}}/></div>
    {d.historical&&<div className="history-note">这是历史版本，仅显示该版留存的记录。<button className="plain text-link" onClick={()=>openVersion()}>回到当前稿</button></div>}
    <div className="reading-body">
      <aside className="toc toc-fixed">{toc}</aside>
      <div className="paper-scroll" ref={scroll} onScroll={()=>{hide();if(popup)pop(null);}} onPointerUp={()=>requestAnimationFrame(selected)} onKeyUp={e=>{if(e.shiftKey)selected();}}>
        <article className={'paper'+(prefs.wide?' wide':'')} style={{'--body-size':prefs.font+'px'} as CSSProperties}>
          <div className="paper-eyebrow"><BookOpen size={15}/>研究报告<span/>{chapters.length} 章 · {d.summary.characters.toLocaleString()} 汉字</div>
          <h1>{d.report.title}</h1>
          <div className="paper-hint">选中文字即可提问或查证。{prefs.citations?'点击引文编号回看原文。':''}</div>
          {chapters.map((ch,index)=><section data-chapter={ch.chapter_id} key={ch.chapter_id}>
            <h2><i>{String(index+1).padStart(2,'0')}</i>{ch.title}</h2>
            {ch.paragraphs.map((p:Row,i:number)=>{
              const pid=p.paragraph_id;
              const a=audits.get(pid);
              const claims:Row[]=a?.status==='current'?a.claims:[];
              const errors=problems.filter(e=>e.target===pid);
              const top=claims.find(c=>risk(c,errors)==='danger')??claims.find(c=>risk(c,errors)==='warning')??claims[0];
              const severity=top?risk(top,errors):errors.length?'warning':'pending';
              const label=a?.status==='stale'?'待复审':severity==='danger'?'有反证或核验失败':severity==='warning'?'待核实':severity==='good'?'已有支持':'未审阅';
              const target={chapter_id:ch.chapter_id,paragraph_id:pid};
              const active=current.paragraph_id===pid;
              const selected=active&&current.start!=null?current:active&&current.claim_id?claims.find(c=>c.claim_id===current.claim_id):undefined;
              return <div className={'paragraph'+(active?' pointing':'')+(position.flash===pid&&!selected?' flash':'')} key={pid} data-pid={pid}>
                <p className="body-text" data-body={pid} data-owner={ch.chapter_id} tabIndex={0}>
                  {segments(p.text,p.citations??[],claims,query.trim(),selected).map(part=>{
                    const claim=part.claims.find(c=>c.verdict==='contradicted')??part.claims[0];
                    const tone=claim&&prefs.risk?risk(claim,errors):'';
                    return <span key={part.start}>
                      <span className={['clause',tone,part.hit?'hit':'',part.selected?'marked':''].join(' ')}
                        onClick={()=>{if(claim&&window.getSelection()?.isCollapsed)review({...target,claim_id:claim.claim_id});}}>{part.text}</span>
                      {prefs.citations&&part.cites.flatMap(c=>c.evidence_ids).map((eid:string,n:number)=><button data-ui="" key={eid+n}
                        className="cite" disabled={!d.locations[eid]} aria-label={'查看原文 '+words(eid)} onFocus={e=>tooltip(eid,e.currentTarget)}
                        onMouseEnter={e=>tooltip(eid,e.currentTarget)} onBlur={hide} onMouseLeave={hide}
                        onClick={()=>{hide();select({...target,claim_id:claim?.claim_id,evidence_ids:[eid]});source(eid,{role:'citation'});}}>
                        [{numbers.get(eid)}]</button>)}
                    </span>;
                  })}
                </p>
                <div className="para-actions"><span>第 {i+1} 段</span>
                  {prefs.risk&&<button className={'plain risk-label '+severity} onClick={()=>review({...target,claim_id:top?.claim_id})}><ShieldCheck size={13}/>{label}</button>}
                  {prefs.changes&&changed.has(pid)&&<span className="changed">本轮修改</span>}
                  <div className="push"/>
                  <button className="plain" onClick={()=>ask(target)}><MessageCircleQuestion size={14}/>提问</button>
                  {canGraph&&<button className="plain" onClick={()=>graph(top?.claim_id??'paragraph:'+pid,{...target,claim_id:top?.claim_id})}><GitFork size={14}/>证据图</button>}
                  <button className="plain" onClick={()=>review(target)}><FileSearch size={14}/>审阅</button>
                </div>
              </div>;
            })}
            <div className="chapter-foot"><button className="plain text-link" onClick={()=>ask({chapter_id:ch.chapter_id},'本章主要讨论了什么？')}>总结本章</button>
              {!d.historical&&<button className="plain text-link" onClick={()=>revise({chapter_id:ch.chapter_id})}><PencilLine size={14}/>提出本章修改建议</button>}</div>
          </section>)}
          <footer className="paper-end"><span/>全文结束<span/></footer>
        </article>
      </div>
    </div>
    {popup&&<SelectionMenu popup={popup} close={()=>pop(null)}/>}
    {hover&&<CitationPreview hover={hover}/>}
    {dialog==='versions'&&<Versions close={()=>open('')}/>}
    {dialog==='delivery'&&<Delivery close={()=>open('')}/>}
  </div>;
}

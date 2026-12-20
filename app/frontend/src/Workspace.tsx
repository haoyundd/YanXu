import {useEffect, useRef, useState} from 'react';
import type {CSSProperties} from 'react';
import {createPortal} from 'react-dom';
import {MessagesSquare, PanelRightClose, X} from 'lucide-react';
import {StudyLinks} from './Console';
import {apiRoot, Desk, Wait, active, api, downloadUrl, remember, send, shortName, useData, usePreference} from './ui';
import type {DeskContext, Detail, Global, Graph, Overview, Page, Pane, Pinpoint, Row, Target, TraceEvent} from './ui';
import {ResearchOverview} from './Overview';
import {Reader} from './Reader';
import {GraphView} from './Graph';
import {Audit, ReviewPane} from './Review';
import {Materials, Original} from './Materials';
import {RunView} from './Run';
import {Chat} from './Chat';

type Props=Global&{desktop:boolean;tick:number;focus:boolean;setFocus:(state:boolean)=>void};

// 活动任务从概览最后游标订阅，关页即断开。历史档案、静止任务没有后台 SSE 或详情轮询。
function useLive(taskApi:string,overview:Overview|undefined,reload:()=>void){
  const [tail,update]=useState<TraceEvent[]>([]);
  const running=!!overview&&!overview.task.readonly&&active.has(overview.task.status);
  const last=useRef(0);
  const reloadFn=useRef(reload);
  reloadFn.current=reload;
  useEffect(()=>{
    if(!running)return;
    const cursor=Math.max(last.current,overview?.last_event?.id??0);
    const stream=new EventSource(taskApi+'/events?after='+cursor);
    let timer:number|undefined;
    function refresh(){
      if(!timer)timer=window.setTimeout(()=>{timer=undefined;reloadFn.current();},650);
    }
    stream.addEventListener('update',e=>{
      const row=JSON.parse(e.data);
      if(!row.id||row.id<=last.current)return;
      last.current=row.id;
      update(rows=>[...rows.slice(-79),row]);
      if(row.status||['packet_saved','chapter_drafted','packet_ready','audit_part_saved','quality_gate','model_end'].includes(row.kind))refresh();
    });
    stream.onerror=refresh;
    // 运行恰在首个订阅之前结束时，仍有一次机会读取最新任务状态。
    refresh();
    return ()=>{stream.close();clearTimeout(timer);};
  },[running,taskApi]);
  return tail;
}

export function Workspace(props:Props){
  const {route,go,focus,setFocus}=props;
  const id=route.id!;
  const page=route.page as Page;
  const version=route.version;
  const root=apiRoot+'/workspace/'+id,taskApi=apiRoot+'/tasks/'+id;
  const [epoch,bump]=useState(0);
  const [busy,wait]=useState('');
  // 图谱优先留出完整画布。核对原文时可单独打开助手，不会改动其他页面的面板偏好。
  const [usualPane,showUsual]=useState(()=>window.innerWidth>1050);
  const [graphPane,showGraph]=useState(false);
  const [opened,open]=page==='graph'?[graphPane,showGraph] as const:[usualPane,showUsual] as const;
  const [kind,choose]=useState<Pane>('chat');
  const [current,select]=useState<Target>({});
  const [point,anchor]=useState<Pinpoint>();
  const [chatDraft,preload]=useState<{text:string;key:number}|null>(null);
  const [width,resize]=usePreference('paneWidth',358);
  const mounted=useRef(true);
  const pane=opened?kind:null;
  const link=(suffix='')=>root+suffix+(version?(suffix.includes('?')?'&':'?')+'version='+version:'');
  const load=useData<Overview>(link(),props.tick+':'+epoch);
  const d=load.data;
  const tail=useLive(taskApi,d,()=>bump(n=>n+1));
  const [used,requested]=useState(false);
  const needReport=used||['report','graph','audit'].includes(page)||pane==='review';
  const canRead=!!d&&d.summary.chapters.length>0;
  const dataKey=version??d?.revision??0;
  const body=useData(needReport&&d?link('/report'):undefined,dataKey);
  const audit=useData(needReport&&canRead?link('/audit'):undefined,dataKey);
  const graph=useData<Graph>(page==='graph'&&d?link('/graph'):undefined,dataKey);
  const work=useRef<HTMLDivElement>(null);
  const assistant=useRef<HTMLElement>(null);
  const toggle=useRef<HTMLButtonElement>(null);
  const previous=useRef('');
  const [visitedChat,setVisited]=useState(opened);
  const reset=()=>{select({});anchor(undefined);preload(null);choose('chat');};
  useEffect(()=>{mounted.current=true;return ()=>{mounted.current=false;};},[]);
  useEffect(()=>{if(needReport)requested(true);},[needReport]);
  useEffect(()=>{if(opened)setVisited(true);},[opened]);
  useEffect(()=>{if(focus)open(false);},[focus]);
  useEffect(()=>{
    // 窗口由桌面转成窄屏时，先收起可能遮住整篇正文的浮层，保留会话和原文位置。
    const screen=window.matchMedia('(max-width: 1050px)');
    const change=()=>{if(screen.matches){showUsual(false);showGraph(false);}};
    screen.addEventListener('change',change);
    return ()=>screen.removeEventListener('change',change);
  },[]);
  useEffect(()=>{
    if(!d)return;
    const key=String(d.report_revision);
    if(previous.current&&previous.current!==key)reset();
    previous.current=key;
  },[d?.report_revision]);
  useEffect(()=>{
    if(!d)return;
    if(!d.task.readonly&&!active.has(d.task.status)&&epoch)props.refresh();
  },[d?.task.status]);
  useEffect(()=>{
    if(!opened)return;
    const key=(e:KeyboardEvent)=>{
      if(e.key==='Escape'&&!e.defaultPrevented&&!document.querySelector('dialog[open]')){open(false);toggle.current?.focus();}
    };
    window.addEventListener('keydown',key);return ()=>window.removeEventListener('keydown',key);
  },[opened,open]);
  useEffect(()=>{
    if(!version)remember('read.'+id,{page,anchor:route.anchor});
    if(work.current)work.current.scrollTop=0;
  },[page,version]);
  function panel(p:Pane|null){
    if(p){choose(p);open(true);if(focus)setFocus(false);}
    else{open(false);toggle.current?.focus();}
  }
  function jump(next:Page,options:Partial<typeof route>={}){
    go({id,page:next,version,...options});
    if(next!=='graph'||page!=='graph')showGraph(false);
    if(window.innerWidth<=1050)showUsual(false);
  }
  function ask(s?:Target,text?:string){
    if(s)select(s);
    if(text!=null)preload({text,key:Date.now()});
    panel('chat');
    requestAnimationFrame(()=>assistant.current?.querySelector<HTMLTextAreaElement>('textarea.ask-input')?.focus({preventScroll:true}));
  }
  function review(s:Target){select(s);panel('review');}
  function source(eid:string,extra:Omit<Pinpoint,'id'>={}){
    anchor({id:eid,...extra});panel('source');
  }
  function reload(){bump(n=>n+1);props.refresh();}
  async function act(action:string,values?:Row){
    if(d?.task.readonly||d?.historical)throw new Error('当前内容仅供查看');
    wait(action);
    try{
      const result=await api((action==='goal'?root:taskApi)+'/'+action,send(['goal','budget'].includes(action)?'PUT':'POST',values));
      if(mounted.current)reload();
      return result;
    }finally{if(mounted.current)wait('');}
  }
  if(!d)return <Wait error={load.error} retry={load.retry}/>;
  const locations:Record<string,Row>=body.data?.locations??{};
  const words=(eid:string)=>locations[eid]?shortName(locations[eid].source_name)+' · '+locations[eid].location:'原文定位';
  const events=Array.from(new Map([...tail,...(d.last_event?[d.last_event]:[])].map(e=>[e.id,e])).values()).sort((a,b)=>a.id-b.id);
  const detail:Detail={...d,report:body.data?.report,locations,audit:Object.values(audit.data?.audits??{}),checks:audit.data?.checks??d.checks,
    graph:graph.data,issues:[],events};
  const waitBody=needReport&&(!body.data||(canRead&&!audit.data));
  const ready=!waitBody;
  const context:DeskContext={...props,detail,busy,taskApi,root,link,page,pane,panel,current,select,point,source,ask,review,
    revise:s=>ask(s,'请修改'+(s.paragraph_id?'选中的段落':s.chapter_id?'本章':'当前稿')+'，按原文核实并保留未受影响的内容。'),
    graph:(node,s)=>{if(s)select(s);jump('graph',{node});},jump,act,reload,words,
    configure:()=>go({page:'settings'}),download:downloadUrl(root,d),chatDraft,
    openVersion:(v,paragraph)=>{reset();go({id,page:'report',version:v,anchor:paragraph});},ready};
  const loading=<Wait error={body.error||audit.error} retry={()=>{body.retry();audit.retry();}}/>;
  const key=id+'-'+(version??'active');
  const inner=page==='overview'?<ResearchOverview/>:page==='materials'?<Materials/>:page==='events'?<RunView/>:
      waitBody?loading:page==='report'?<Reader key={key}/>:page==='graph'?(graph.data?<GraphView key={key+'-'+(route.node??'')}/>:<Wait error={graph.error} retry={graph.retry}/>):<Audit/>;
  const clampWidth=(n:number)=>Math.max(302,Math.min(620,n,window.innerWidth*.45));
  const navigation=<StudyLinks current={page} choose={jump}/>;
  const trigger=<button className={'panel-trigger'+(opened?' on':'')} ref={toggle} onClick={()=>panel(opened?null:kind)}
          aria-expanded={opened} aria-label={opened?'收起研序助手':'打开研序助手'} title={opened?'收起研序助手':'打开研序助手'}>
          {opened?<PanelRightClose size={17}/>:<><MessagesSquare size={17}/><span>研序助手</span></>}</button>;
  // 桌面复用全局工具栏和左侧工具组，窄屏仍在内容上方提供完整的任务导航。
  const rail=props.desktop&&document.getElementById('rail-actions'),command=props.desktop&&document.getElementById('desk-command');
  return <Desk.Provider value={context}>
    <div className={'desk'+(opened?' with-pane':'')} style={{'--pane-width':clampWidth(width)+'px'} as CSSProperties}>
      <div className="desk-core">
        {rail&&command?<>{createPortal(navigation,rail)}{createPortal(trigger,command)}</>:<div className="tabs">{navigation}{trigger}</div>}
        <div ref={work} className={'work-body '+page+'-work'}>{inner}</div>
      </div>
      {opened&&<button className="scrim drawer-mask" aria-label="关闭辅助面板" onClick={()=>panel(null)}/>}
      {visitedChat&&<aside ref={assistant} className="companion" hidden={!opened} aria-label="研序助手">
        <div className="resizer" title="拖动调整宽度" role="separator" aria-orientation="vertical" tabIndex={0}
          aria-valuemin={302} aria-valuemax={620} aria-valuenow={width} aria-label="调整辅助面板宽度"
          onKeyDown={e=>{if(e.key==='ArrowLeft'||e.key==='ArrowRight'){e.preventDefault();resize(n=>clampWidth(n+(e.key==='ArrowLeft'?24:-24)));}}}
          onPointerDown={e=>{e.preventDefault();e.currentTarget.setPointerCapture(e.pointerId);}}
          onPointerMove={e=>{if(e.currentTarget.hasPointerCapture(e.pointerId))resize(clampWidth(window.innerWidth-e.clientX));}}/>
        <div className="pane-head"><div><span className="assistant-emblem"><MessagesSquare size={17}/></span><b>研序助手</b></div>
          <button className="icon" title="关闭" aria-label="关闭研序助手" onClick={()=>panel(null)}><X size={17}/></button></div>
        <div className="pane-tabs">{(['chat','source','review'] as Pane[]).map((t,i)=>
          <button key={t} aria-pressed={kind===t} className={kind===t?'chosen':''} onClick={()=>choose(t)}>{['对话','原文','审阅'][i]}</button>)}</div>
        <div hidden={kind!=='chat'} className="chat-wrap"><Chat/></div>
        {kind==='source'&&<Original/>}
        {kind==='review'&&(waitBody?loading:<ReviewPane/>)}
      </aside>}
    </div>
  </Desk.Provider>;
}

/// <reference types="vite/client" />
import {createContext, useContext, useEffect, useRef, useState} from 'react';
import type {ReactNode} from 'react';
import {AlertCircle, Check, ChevronRight, FileSearch, LoaderCircle, X} from 'lucide-react';

// 界面、下载、上传和事件流共享部署前缀。桌面构建仍从根路径访问。
export const apiRoot=import.meta.env.BASE_URL+'api';
export const remoteDesk=import.meta.env.BASE_URL!=='/';
export const connectionLabel=remoteDesk?'服务器已连接':'本机已连接';
export type Row = Record<string, any>;
export type Task = {
  id:string; task_id?:string; run_id?:string|null; thread_id?:string; title:string;
  status:string; stage:string; created_at:string; updated_at:string; source_count:number;
  error?:string; error_type?:string; required_tokens?:number; usage:{calls:number;tokens:number;reserved_tokens?:number}; min_chars:number;
  active_seconds?:number; runtime_seconds?:number; interrupt?:Row|null; instructions?:string;
  readonly:boolean; origin:'workspace'|'archive'|'legacy'; archive_label:string; run_settings?:Row; review_delivered?:boolean;
};
export type Source = {source_id:string; name:string; role:string; count:number; limitations?:Row[]; parse_status?:string};
export type GraphNode = {id:string; kind:string; data:Row};
export type GraphEdge = {source:string; target:string; kind:string};
export type Graph = {nodes:GraphNode[]; edges:GraphEdge[]};
export type TraceEvent = Row & {id:number;kind:string;time:string;message:string};
export type Version = {revision:number;label:string;time:string};
export type Overview = {
  task:Task; corpus:{sources:Source[]}; coverage:Row; summary:Row; topics:Row[]; research:Row;
  revision:number; report_revision:number|null; historical:boolean; history:Version[];
  progress:Row; impact:Row; delivery:Row; checks:Row; last_event?:TraceEvent;
  legacy_reviews?:Row[]; past_materials_unavailable:boolean;
};
export type Detail = Overview & {
  report:Row|null; locations:Record<string,Row>; audit:Row[]; graph?:Graph;
  events:TraceEvent[]; issues:Row[]; checks:Row;
};
export type Target = {
  chapter_id?:string; paragraph_id?:string; claim_id?:string; evidence_ids?:string[]; graph_node_id?:string;
  selected_text?:string; start?:number; end?:number;
};
export type Page = 'overview'|'report'|'materials'|'graph'|'audit'|'events'|'brief';
export type Pane = 'chat'|'source'|'review';
export type Pinpoint = {id:string; start?:number; end?:number; query?:string; role?:string};
export type Destination = {id?:string; page?:Page|'home'|'archive'|'settings'; version?:number; anchor?:string; node?:string};
export type Global = {
  settings:Row|null; go:(to:Destination,replace?:boolean)=>void; notify:(message:string)=>void;
  refresh:()=>void; create:()=>void; route:Destination;
};
export type DeskContext = Global & {
  detail:Detail; busy:string; taskApi:string; root:string; link:(suffix?:string)=>string;
  page:Page; pane:Pane|null; panel:(p:Pane|null)=>void; current:Target; select:(s:Target)=>void;
  point?:Pinpoint; source:(id:string,opts?:Omit<Pinpoint,'id'>)=>void;
  ask:(s?:Target,question?:string)=>void; review:(s:Target)=>void; revise:(s:Target)=>void;
  graph:(id:string,s?:Target)=>void; jump:(page:Page,opts?:Partial<Destination>)=>void;
  act:(action:string,body?:Row)=>Promise<Row>; reload:()=>void; focus:boolean; setFocus:(value:boolean)=>void;
  words:(id:string)=>string; configure:()=>void; download:string; chatDraft:{text:string;key:number}|null;
  openVersion:(v?:number,anchor?:string)=>void; ready:boolean;
};
export const Desk = createContext<DeskContext|null>(null);
export function useDesk(){
  const value=useContext(Desk);
  if(!value)throw new Error('未选择工作区');
  return value;
}

export const statuses:Record<string,string> = {
  ready:'等待启动',queued:'排队中',running:'研究中',pausing:'暂停请求中',paused:'已暂停',cancelling:'取消请求中',
  cancelled:'已取消',waiting_human:'等待确认',failed:'执行失败',completed:'报告已交付',review:'待审阅',incomplete:'部分完成'
};
export const active = new Set(['queued','running','pausing','cancelling']);
export const stages:Record<string,string> = {
  materials:'材料解析',outline:'结构规划',requirement:'理解要求',source:'材料研究',topic:'主题整理',topics:'研究与取证',
  coverage:'覆盖检查',report:'综述写作',writing:'综述写作',audit:'独立审阅',quality_review:'质量审阅',paragraph_review:'段落审计',
  omission_review:'遗漏检查',task_review:'要求验收',revision:'修订完善',manual_revision:'按意见修订',review_delivery:'审阅稿',delivery:'交付验收'
};
export const verdicts:Record<string,string> = {
  supported:'原文支持',qualified:'有条件支持',limited:'有限支持',contradicted:'存在反证',unsupported:'原文不支持',
  insufficient:'证据不足',needs_human:'需人工核对',not_verifiable:'无法验证',pending:'待审阅'
};
export const relations:Record<string,string> = {
  supports:'支持',contradicts:'反驳',derived_from:'来自',references:'引用',depends_on:'依赖',
  candidate:'补查候选',citation:'正文引用',review:'审阅引用',finding:'研究依据',selected:'选中原文',
  qualifies:'条件限定',background:'相关背景',related:'相关',context:'上下文'
};

// 会话令牌由浏览器的 HttpOnly Cookie 保管。仅在内存中保存防伪令牌和偏好命名空间。
let csrf='', viewer='', epoch=0;
export function bindSession(id:string,token:string) {
  if(viewer!==id||csrf!==token)epoch++;
  viewer=id;csrf=token;
}
export const csrfToken=()=>csrf;
export function checkSession(status:number){
  if(status===401||status===403)window.dispatchEvent(new Event('yanxu-session'));
}
export function refreshQuota(){window.dispatchEvent(new Event('yanxu-session'));}
export async function transfer(url:string,init:RequestInit={}){
  const headers=new Headers(init.headers);
  if(!['GET','HEAD'].includes((init.method||'GET').toUpperCase()))headers.set('X-Yanxu-CSRF',csrf);
  const before=epoch;
  const response=await fetch(url,{...init,headers,credentials:'same-origin',cache:'no-store'});
  if(epoch!==before)throw new Error('账号已切换，请重新操作');
  if(!url.startsWith(apiRoot+'/auth/'))checkSession(response.status);
  return response;
}

// 所有请求统一呈现可操作的业务错误，不回显内部异常或请求内容。
export async function api<T=Row>(url:string,init?:RequestInit):Promise<T>{
  const response=await transfer(url,init);
  const value=await response.json().catch(()=>({detail:'服务响应无法读取，请刷新后重试'}));
  if(!response.ok)throw new Error(typeof value.detail==='string'?value.detail:'请求未成功，请刷新后重试');
  return value as T;
}
export function send(method:string,body?:Row):RequestInit {
  return body?{method,headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}:{method};
}

// 同一 URL 刷新保留已有内容。任务、版本或证据切换后立即隐藏旧数据，阻止迟到的请求覆盖。
export function useData<T=Row>(url?:string,tick:number|string=0){
  const [record,set]=useState<{url:string;data?:T;error?:string;pending?:boolean}>({url:''});
  const [nonce,retry]=useState(0);
  useEffect(()=>{
    if(!url)return;
    const controller=new AbortController();
    set(old=>({url,data:old.url===url?old.data:undefined,pending:true}));
    api<T>(url,{signal:controller.signal}).then(data=>{
      if(!controller.signal.aborted)set({url,data});
    }).catch(err=>{if(!controller.signal.aborted)set({url,error:err.message});});
    return ()=>controller.abort();
  },[url,tick,nonce]);
  return {...(record.url===url?record:{data:undefined,error:undefined,pending:!!url}),retry:()=>retry(i=>i+1)};
}

// 本机只保存界面偏好、任务标识和滚动位置，不存正文、对话文本或任何模型密钥。
export function remembered<T>(key:string,fallback:T):T {
  if(!viewer)return fallback;
  try{return JSON.parse(localStorage.getItem('yx.v2.'+viewer+'.'+key)??'null')??fallback;}catch{return fallback;}
}
export function remember(key:string,value:unknown){
  if(!viewer)return;
  try{localStorage.setItem('yx.v2.'+viewer+'.'+key,JSON.stringify(value));}catch{/* 隐私浏览下仍可临时使用工作台 */}
}
export function usePreference<T>(key:string,initial:T){
  const [v,set]=useState<T>(()=>remembered(key,initial));
  useEffect(()=>remember(key,v),[key,v]);
  return [v,set] as const;
}
export const format=(n:number|undefined)=>n==null?'—':n.toLocaleString('zh-CN');
export function time(value?:string,full=false){
  if(!value)return '—';
  return new Date(value).toLocaleString('zh-CN',{year:full?'numeric':undefined,month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'});
}
export function duration(seconds?:number){
  if(seconds==null)return '未记录';
  const n=Math.floor(seconds);
  if(n<60)return n+' 秒';
  return (n>=3600?Math.floor(n/3600)+' 小时 ':'')+Math.floor(n%3600/60)+' 分 '+n%60+' 秒';
}
export const excerpt=(s='',n=56)=>s.length>n?s.slice(0,n)+'…':s;
export const shortName=(s:string)=>s.replace(/\.(docx|pdf|xlsx)$/i,'');
export function versionName(d:Overview,rev=d.report_revision){
  return d.history.find(v=>v.revision===rev)?.label??(d.task.origin==='legacy'?'旧版稿件':rev?'历史稿':'研究准备');
}
export function locate(d:Pick<Detail,'corpus'|'report'|'summary'>,s:Target){
  if(s.graph_node_id){
    if(s.graph_node_id.startsWith('finding:'))return '研究发现';
    if(s.graph_node_id.startsWith('audit:'))return '独立审阅';
    return d.corpus.sources.find((f:Row)=>f.source_id===s.graph_node_id)?.name??'所选材料';
  }
  const chapters:Row[]=d.report?.chapters??d.summary.chapters;
  const index=chapters.findIndex(c=>c.chapter_id===s.chapter_id||c.paragraphs?.some((p:Row)=>p.paragraph_id===s.paragraph_id));
  if(index<0)return s.evidence_ids?.length?'选中原文':'整个任务';
  const pos=chapters[index].paragraphs?.findIndex((p:Row)=>p.paragraph_id===s.paragraph_id)??-1;
  return '第 '+(index+1)+' 章'+(pos>=0?' · 第 '+(pos+1)+' 段':' · '+chapters[index].title);
}
export const downloadUrl=(root:string,d:Overview)=>root+'/download?revision='+(d.delivery.revision??d.revision);
// 交付筛选涵盖已交到本机的审阅稿。正式内容验收始终取决于交付回执中的 delivered。
export const hasDelivery=(task:Task)=>task.status==='completed'||!!task.review_delivered;
export const taskLabel=(task:Task)=>task.review_delivered?'已交付 · 审阅稿':
  task.readonly&&active.has(task.status)?'运行快照':statuses[task.status]??task.status;
export function StatusBadge({task}:{task:Task}){
  return <span className={'status '+(task.review_delivered?'review-handoff':task.status)}
    title={task.review_delivered?'Word 审阅稿已交付，正式内容验收尚未通过':undefined}><i/>{taskLabel(task)}</span>;
}

export function Blank({title,children}:{title:string;children?:ReactNode}){
  return <div className="blank"><FileSearch size={27} strokeWidth={1.5}/><h3>{title}</h3>{children}</div>;
}
export function Wait({error,retry,label='正在读取研究记录'}:{error?:string;retry?:()=>void;label?:string}){
  return <div className={'wait'+(error?' problem':'')} role="status">{error?<AlertCircle size={18}/>:<LoaderCircle size={18} className="spin"/>}
    {error||label}{error&&retry&&<button onClick={retry}>重试</button>}</div>;
}
export function Panel({title,icon,extra,children,className=''}:{title:string;icon?:ReactNode;extra?:ReactNode;children:ReactNode;className?:string}){
  return <section className={'panel '+className}><div className="panel-title"><h3>{icon}{title}</h3>{extra}</div>{children}</section>;
}
export function LinkButton({children,onClick}:{children:ReactNode;onClick:()=>void}){
  return <button className="plain text-link" onClick={onClick}>{children}<ChevronRight size={14}/></button>;
}
// 自绘的方格书页标志，在离线独立包中也不需要加载图标字体。
export function Mark({size=34}:{size?:number}){
  return <img alt="" aria-hidden="true" width={size} height={size} src={new URL('./mark.svg',import.meta.url).href}/>;
}

// 原生对话框提供键盘焦点循环和关闭后焦点恢复。提交期间防止误触关闭。
export function Modal({title,close,children,wide=false,locked=false}:{title:string;close:()=>void;children:ReactNode;wide?:boolean;locked?:boolean}){
  const ref=useRef<HTMLDialogElement>(null);
  useEffect(()=>{const el=ref.current!;el.showModal();return ()=>el.close();},[]);
  // 原文回查可能在对照弹窗内打开，Esc 一次只关闭最上层。
  return <dialog ref={ref} className={wide?'wide':''} aria-label={title} onCancel={e=>{e.preventDefault();e.stopPropagation();if(!locked)close();}}>
    <header><h2>{title}</h2><button type="button" className="icon" aria-label="关闭弹窗" disabled={locked} onClick={close}><X size={18}/></button></header>
    {children}</dialog>;
}
export function Confirm({title,text,action,close,submit,busy=false}:{title:string;text:ReactNode;action:string;close:()=>void;submit:()=>void;busy?:boolean}){
  return <Modal title={title} close={close} locked={busy}><div className="modal-body">{text}</div><footer className="actions"><button onClick={close} disabled={busy}>返回</button>
    <button className="primary" disabled={busy} onClick={submit}><Check size={15}/>{action}</button></footer></Modal>;
}

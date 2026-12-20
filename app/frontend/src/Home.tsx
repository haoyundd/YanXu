import {useState} from 'react';
import {Presentation} from 'lucide-react';
import {Activity, ArrowDownToLine, ArrowRight, ArrowUpRight, BarChart3, BookOpen, ChevronRight, ClipboardList, Files, GitFork, History, Library, Pin, PinOff, Plus, Search, ShieldCheck} from 'lucide-react';
import {apiRoot, remoteDesk, Blank, Mark, StatusBadge, active, downloadUrl, format, hasDelivery, remembered, stages, time, useData, usePreference} from './ui';
import type {Global, Overview, Page, Task} from './ui';
import {phaseNames} from './Run';
import type {PhaseUsage} from './Run';

const nextPage=(task:Task):Page=>active.has(task.status)?'events':task.status==='ready'?'materials':['completed','review'].includes(task.status)?'report':'overview';

// 进度只比较相同口径的已完成项和总数；材料数排除用户的写作要求。
function Meter({label,value,total}:{label:string;value?:number;total?:number}){
  const ratio=value!=null&&total?Math.min(100,value/total*100):undefined;
  return <div className="meter">
    <div>{label}<strong>{ratio==null?'—':value+' / '+total}</strong></div>
    <div className="segments" aria-hidden="true"><div style={{width:(ratio??0)+'%'}}/></div>
  </div>;
}

// 仅把当前研究已收到的阶段回执画成图。切换单位时，坐标和数值同步变化。
function UsageWindow({task,tick}:{task:Task;tick:number}){
  const [unit,set]=useState<'calls'|'tokens'>('tokens');
  const {data,error}=useData<{phase_usage:PhaseUsage[]}>(apiRoot+'/workspace/'+task.id+'/trace/usage',task.readonly?0:tick);
  const rows=data?.phase_usage??[];
  const groups=[...new Set(rows.map(row=>row.phase))].map(phase=>{
    const group=rows.filter(row=>row.phase===phase);
    return {phase,name:phaseNames[phase]??phase,value:group.reduce((n,row)=>n+row[unit],0)};
  });
  const peak=Math.max(1,...groups.map(item=>item.value));
  const total=groups.reduce((n,row)=>n+row.value,0);
  return <section className="window usage-window">
    <div className="window-head"><h2><BarChart3 size={16}/>阶段用量</h2>
      <div className="tabs-mini"><button aria-pressed={unit==='tokens'} onClick={()=>set('tokens')}>Token</button><button aria-pressed={unit==='calls'} onClick={()=>set('calls')}>调用</button></div></div>
    <div className="monitor">
      <div className="monitor-total">累计回执 <b>{groups.length?format(total):'—'}</b> {unit==='tokens'?'Token':'次'}</div>
      {groups.map(item=><div className="monitor-row" key={item.phase}>
        <span>{item.name}</span><i><span style={{width:item.value/peak*100+'%'}}/></i><b>{format(item.value)}</b>
      </div>)}
      {!groups.length&&<p>{error?'阶段用量暂时无法读取':data?'暂无阶段回执':'读取阶段回执…'}</p>}
    </div>
  </section>;
}

type SummaryProps={task:Task;go:Global['go'];d?:Overview;error?:string;tasks:Task[]};
function Summary({task,go,d,error,tasks}:SummaryProps){
  const s=d?.summary;
  const hasReport=!!s?.chapters.length;
  const last=remembered<{page:Page}|null>('read.'+task.id,null);
  const next=last?.page==='report'&&hasReport?last.page:nextPage(task);
  const open=(page:Page)=>go({id:task.id,page});
  const resume=()=>open(next==='report'&&!hasReport?'overview':next);
  const local=tasks.filter(t=>!t.readonly);
  const running=local.filter(t=>active.has(t.status)).length;
  const review=d?.progress.paragraph_reviews;
  const keys=[['overview','研究概览',ClipboardList],['materials','浏览材料',Files],['report','阅读报告',BookOpen],
    ['graph','证据图',GitFork],['audit','事实审计',ShieldCheck],['events','运行记录',Activity]] as const;
  return <>
    <div className="summary-row">
      <section className="window status-window">
        <div className="window-head"><h2>工作状态</h2><b>STATUS</b></div>
        <div className="status-screen inset"><strong>{running?'运行中':'就绪'}</strong><b>{running} 项执行中</b></div>
        <div className="status-lights"><span><i/>{remoteDesk?'当前':'本机'} {local.length}</span><span><i/>只读 {tasks.length-local.length}</span></div>
      </section>
      <section className="window keys-window">
        <div className="window-head"><h2>研究工具</h2><b>TOOLS</b></div>
        <div className="keypad">{keys.map(([page,title,Icon])=>
          <button key={page} onClick={()=>open(page)} title={task.title+' · '+title}><Icon size={16}/>{title}</button>)}</div>
      </section>
      <section className="window continue">
        <div className="window-head"><h2><History size={16}/>继续上次研究</h2><StatusBadge task={task}/></div>
        <div className="continue-copy inset">
          <h2 title={task.title}>{task.title}</h2>
          <div className="meters">
            <Meter label="已引用材料" value={d?.coverage.cited?.length} total={d?.coverage.references}/>
            <Meter label="段落审阅" value={review?.completed} total={review?review.completed+review.pending:undefined}/>
          </div>
          <div className="continue-bar"><span>{error?'暂时无法读取':!d?'正在读取…':task.source_count+' 份材料'+(hasReport?' · '+s!.chapters.length+' 章 · '+format(s!.characters)+' 字':' · '+(stages[task.stage]??'等待进展'))}</span>
            <button className="plain text-link" onClick={resume}>{next==='report'&&hasReport?'继续阅读':next==='events'?'查看运行':'打开研究'}<ArrowRight size={16}/></button></div>
        </div>
      </section>
    </div>
    <div className="window last-record">
      <div className="inset"><Activity size={17}/><b>最近记录</b>
        <span title={d?.last_event?.message}>{d?.last_event?.message||stages[task.stage]||'暂无运行记录'}</span>
        <time>{time(d?.last_event?.time||task.updated_at)}</time></div>
      {d?.delivery.delivery_kind&&<a className="button" href={downloadUrl(apiRoot+'/workspace/'+task.id,d)} download><ArrowDownToLine size={15}/>{d.delivery.delivered?'下载 Word':'下载审阅稿'}</a>}
      <button className="icon" aria-label="查看最近运行记录" title="查看最近运行记录" onClick={()=>open('events')}><ArrowUpRight size={18}/></button>
    </div>
  </>;
}

function actionText(t:Task){
  if(hasDelivery(t))return '阅读报告';
  return t.status==='ready'?'检查材料':t.status==='review'?'查看审阅':active.has(t.status)?'查看执行':'查看原因';
}
const filters=[['all','全部状态'],['attention','待处理'],['live','执行中'],['ready','等待启动'],['review','待审阅'],['completed','已交付'],['partial','中断或失败']];
function accepts(t:Task,key:string){
  if(hasDelivery(t))return key==='all'||key==='completed';
  if(key==='attention')return ['review','incomplete','failed','waiting_human','paused'].includes(t.status);
  if(key==='live')return active.has(t.status);
  if(key==='partial')return ['incomplete','failed','cancelled','paused'].includes(t.status);
  return key==='all'||t.status===key;
}

// 历史只在列表合并，手动置顶和最近访问保存在浏览器，绝不改变档案时间。
export function Home({tasks,visited,unavailable,tick,go,create,route}:Global&{tasks:Task[];visited:Task[];unavailable:number;tick:number}){
  const archive=route.page==='archive';
  const [query,setQuery]=useState('');
  const [sort,setSort]=useState('new');
  const [origin,setOrigin]=useState('all');
  const [filter,setFilter]=useState('all');
  const [pins,pin]=usePreference<string[]>('pinned',[]);
  const [count,more]=useState(archive?20:5);
  const displayed=archive?tasks:visited;
  const subset=displayed.filter(t=>accepts(t,filter)&&(origin==='all'||t.origin===origin)&&
    (t.title+' '+t.archive_label+' '+t.id).toLowerCase().includes(query.trim().toLowerCase()));
  const list=[...subset].sort((a,b)=>Number(pins.includes(b.id))-Number(pins.includes(a.id))||(!archive?0:
    sort==='old'?a.updated_at.localeCompare(b.updated_at):sort==='name'?a.title.localeCompare(b.title,'zh-CN'):
    sort==='recent'?visited.indexOf(a)-visited.indexOf(b):b.updated_at.localeCompare(a.updated_at)));
  const categories=[['all','全部'],['attention','待处理'],['completed','已交付']];
  const recent=visited[0];
  const {data:d,error}=useData<Overview>(!archive&&recent?apiRoot+'/workspace/'+recent.id:undefined,recent?.readonly?0:tick);
  return <div className="scroll"><div className={'home page-width'+(archive?' archive':'')}>
    <div className="desk-heading">
      <h1>{archive?'历史档案':'研究工作台'}</h1>
      <span>{archive?'ARCHIVE':'YANXU CONSOLE'}</span>
      <time>{new Date().toLocaleDateString('zh-CN',{year:'numeric',month:'2-digit',day:'2-digit',weekday:'short'})}</time>
      {!archive&&recent&&<button className="primary open-brief" title={'汇报最近访问的研究 · '+recent.title} onClick={()=>go({id:recent.id,page:'brief'})}><Presentation size={17}/>汇报模式</button>}
    </div>
    {!!unavailable&&<p className="notice">有 {unavailable} 项历史记录缺失或暂时无法读取，其余研究仍可使用。</p>}
    {!archive&&recent&&<Summary task={recent} go={go} tasks={tasks} d={d} error={error}/>}
    {!!tasks.length&&<div className={archive?'archive-body':'home-lower'}>
      <section className="window task-library">
        <div className="window-head list-header">
          <h2><Library size={16}/>{archive?'研究记录':'最近研究'}<small>{archive?list.length+' / '+tasks.length:''}</small></h2>
          {!archive?<div className="home-counters tabs-mini">{categories.map(([key,label])=>
            <button key={key} aria-pressed={filter===key} onClick={()=>setFilter(key)}>{label} {tasks.filter(t=>accepts(t,key)).length}</button>)}</div>:<>
            <label className="search-bar"><Search size={15}/><input aria-label="搜索全部研究" placeholder="搜索标题或档案来源" value={query} onChange={e=>setQuery(e.target.value)}/></label>
        <select aria-label="按来源筛选" value={origin} onChange={e=>setOrigin(e.target.value)}><option value="all">所有来源</option><option value="workspace">{remoteDesk?'当前工作台':'本机工作台'}</option><option value="archive">评测档案</option><option value="legacy">旧版档案</option></select>
        <select value={filter} onChange={e=>setFilter(e.target.value)} aria-label="按状态筛选">{filters.map(([id,label])=><option value={id} key={id}>{label}</option>)}</select>
        <select value={sort} onChange={e=>setSort(e.target.value)} aria-label="排序"><option value="new">最近更新</option><option value="old">最早更新</option><option value="recent">最近访问</option><option value="name">标题顺序</option></select></>}
        </div>
        <div className="inset task-table">
          <div className="table-caption task-line"><span>研究主题</span><span>材料</span><span>状态</span><span>最近动作</span><span>更新时间</span><span/></div>
          {list.slice(0,count).map(t=><div className="task-line task-row" key={t.id}>
            <div className="row-info"><button className={'icon pin'+(pins.includes(t.id)?' pinned':'')} aria-label={(pins.includes(t.id)?'取消置顶':'置顶')+t.title}
              onClick={()=>pin(p=>p.includes(t.id)?p.filter(i=>i!==t.id):[...p,t.id])}>{pins.includes(t.id)?<PinOff size={15}/>:<Pin size={15}/>}</button>
              <button className="plain row-name" title={t.title+' · '+t.archive_label} onClick={()=>go({id:t.id})}><b>{t.title}</b><small>{t.readonly?'只读 · ':''}{t.archive_label}</small></button></div>
            <span className="row-number">{t.source_count} 份</span><StatusBadge task={t}/>
            <span className="row-stage">{t.review_delivered?'Word 已回读':t.error_type==='BudgetStop'?'预算暂停':stages[t.stage]??t.stage}</span>
            <time dateTime={t.updated_at}>{time(t.updated_at)}</time>
            <button className="plain text-link row-action" onClick={()=>go({id:t.id,page:t.status==='review'&&!t.review_delivered?'audit':nextPage(t)})}>{actionText(t)}<ChevronRight size={14}/></button>
          </div>)}
          {!list.length&&<Blank title="没有符合条件的研究"><button onClick={()=>{setFilter('all');setOrigin('all');setQuery('');}}>清除筛选</button></Blank>}
          {list.length>count&&<button className="plain more" onClick={()=>more(c=>c+20)}>再显示 {Math.min(20,list.length-count)} 项</button>}
        </div>
        {!archive&&<button className="plain text-link all-archives" onClick={()=>go({page:'archive'})}>全部档案<ArrowUpRight size={15}/></button>}
      </section>
      {!archive&&recent&&<div className="home-stats">
        <section className="window">
          <div className="window-head"><h2><ClipboardList size={16}/>研究统计</h2><b>STATS</b></div>
          <div className="inset mini-stats">
            <span>材料<b>{recent.source_count}</b></span><span>研究发现<b>{format(d?.summary.findings)}</b></span>
            <span>报告段落<b>{format(d?.summary.paragraphs)}</b></span><span>检查记录<b>{format(d?.summary.problems)}</b></span>
          </div>
        </section>
        <UsageWindow task={recent} tick={tick}/>
      </div>}
    </div>}
    {!tasks.length&&<div className="window fresh"><Mark size={52}/><h2>从一组原始材料开始</h2><p>先阅读文件、明确研究问题，再启动取证、写作和独立审阅。</p>
      <button onClick={create} className="primary"><Plus size={17}/>创建第一项研究</button></div>}
  </div></div>;
}

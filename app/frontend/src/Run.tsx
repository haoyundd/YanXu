import {useEffect, useMemo, useRef, useState} from 'react';
import {Activity, ArrowDownToLine, ArrowRight, BookOpen, Check, ChevronRight, GitBranch, Layers, Search, Terminal} from 'lucide-react';
import {Panel, StatusBadge, Wait, active, api, duration, format, stages, statuses, time, useDesk, useData} from './ui';
import type {Row, TraceEvent} from './ui';
import {reviewPlanLabel} from './audit';
import {TaskActions} from './Overview';
import {Versions} from './Versions';

const traceKinds:Record<string,string> = {queued:'任务入队',run_started:'开始执行',packet_ready:'工作包',packet_saved:'成果登记',
  delegated:'专家委派',tool_start:'工具开始',tool_end:'工具返回',tool_error:'工具异常',model_start:'模型开始',model_end:'模型返回',
  model_error:'模型异常',recovered:'故障恢复',retry:'重试',waiting_human:'人工确认',completed:'交付完成',review:'待审阅',
  incomplete:'部分完成',parsed:'材料解析',delivery_checked:'交付验收',execution_rebuilt:'恢复执行点',
  packet_retry:'重新领取工作包',audit_part_saved:'分段审阅保存',chapter_drafted:'保存章节草稿',revision_requested:'确认修订',
  pause_requested:'请求暂停',cancel_requested:'请求取消',cancelled:'已取消',paused:'已暂停',quality_gate:'质量检查',
  failed:'运行失败',model_retry:'重新请求模型',goal_updated:'更新研究要求'};
const agentNames:Record<string,string> = {'research-orchestrator':'主 Agent','research-expert':'研究专家','writing-expert':'写作专家','audit-agent':'独立审阅'};
// 生成工具或运行节点的展示名称，保留后端未识别的原始角色。
function agentName(name?:string){
  return name ? agentNames[name] || name : '调度器';
}

// 使用一次事件的父、子跨度展示真实委派，完成状态则由对应工具回执给出。
function DelegationLog({events}:{events:TraceEvent[]}){
  const finishes = new Map(events.filter(item => ['tool_end','tool_error'].includes(item.kind)).map(item => [item.span_id,item]));
  const delegated = events.filter(item => item.kind === 'delegated');
  return <div className="delegations">
    {!delegated.length && <p className="muted">已加载的事件中暂无专家委派。</p>}
    {[...delegated].reverse().map(item => {
      const finish = finishes.get(item.span_id);
      return <div className="delegation" key={item.id}>
        <strong>{agentName(item.agent)}</strong><ArrowRight size={14}/><span>{agentName(item.expert)}</span>
        <small>{finish?.kind === 'tool_error' ? '返回异常' : finish ? '已返回' : '已发起'}{finish?.duration_ms != null ? ' · ' + finish.duration_ms + ' ms' : ''}</small>
      </div>;
    })}
  </div>;
}

export const phaseNames:Record<string,string>={research:'规划与取证',report:'写作与修订',forward:'逐段核实',reverse:'检查遗漏',global:'全篇核对',unknown:'未归类'};
export type PhaseUsage={run_id:string|null;phase:string;calls:number;tokens:number;unsettled:number};

// 用完整运行的已收回执作分母，独立于用户当前翻到的事件页。
function PhaseBreakdown({root,run,latest}:{root:string;run:string;latest:number}){
  const [rows,setRows]=useState<PhaseUsage[]>([]);
  const [failed,setFailed]=useState(false);
  useEffect(()=>{
    const controller=new AbortController();
    void api<{phase_usage:PhaseUsage[]}>(root+'/trace/usage',{signal:controller.signal})
      .then(data=>{if(!controller.signal.aborted){setRows(data.phase_usage);setFailed(false);}})
      .catch(()=>{if(!controller.signal.aborted)setFailed(true);});
    return ()=>controller.abort();
  },[root,latest]);
  const selected=rows.filter(row=>!run||row.run_id===run);
  const total=selected.reduce((sum,row)=>sum+row.tokens,0);
  const unsettled=selected.reduce((sum,row)=>sum+row.unsettled,0);
  if(failed)return <p className="muted block-pad">阶段用量暂时无法读取。</p>;
  if(!selected.length)return <p className="muted block-pad">暂无模型用量记录。</p>;
  return <div className="phase-usage">
    <strong>{run?'本次运行':'全部运行'} · 已回执 {total.toLocaleString('zh-CN')} Token</strong>
    {Object.entries(phaseNames).map(([phase,name])=>{
      const entries=selected.filter(row=>row.phase===phase);
      if(!entries.length)return null;
      const calls=entries.reduce((sum,row)=>sum+row.calls,0);
      const tokens=entries.reduce((sum,row)=>sum+row.tokens,0);
      const width=total?100*tokens/total:0;
      return <div key={phase} className="phase-row">
        <span>{name}</span><span>{calls} 次</span><span>{tokens.toLocaleString('zh-CN')} Token</span>
        <div className="phase-bar"><i style={{width:width+'%'}}/></div><b>{total?width.toFixed(1)+'%':'—'}</b>
      </div>;
    })}
    {unsettled>0&&<small>{unsettled} 次调用尚无用量回执，未计入占比。</small>}
  </div>;
}

const tools:Record<string,string>={search_materials:'检索相关材料',read_evidence:'阅读原始证据',evidence_context:'核对表头、单位与上下文',
  check_quantity:'复算数值和单位',write_todos:'更新执行计划',navigate_materials:'查看材料目录',locate_text:'定位原文',task:'委派专家'};
const work:Record<string,string>={research:'规划问题并查找证据',report:'组织正文与引文',forward:'检查正文能否得到原文支持',reverse:'检查本章是否遗漏关键信息',global:'核对全篇一致性'};
function description(e:TraceEvent){
  if(e.kind==='packet_ready')return (work[e.packet_kind]??e.message)+' · '+e.target;
  if(e.kind==='tool_start')return (tools[e.name]??e.name)+(e.summary?.query?' · '+e.summary.query:'');
  if(e.kind==='packet_saved')return (phaseNames[e.packet_kind]??'研究成果')+'已登记 · '+e.target;
  return e.message;
}

// 一次载入当前事件上界，之后只跟随增量游标。UI 分批渲染，避免长档案创建数千个 DOM 节点。
function useTrace(root:string,latest:number){
  const [rows,set]=useState<TraceEvent[]>([]);
  const [runs,save]=useState<Row[]>([]);
  const [error,fail]=useState('');
  const [retry,again]=useState(0);
  const cursor=useRef(-1);
  useEffect(()=>{
    if(cursor.current>=latest)return;
    const controller=new AbortController();
    async function read(){
      fail('');
      do{
        const result=await api(root+'/trace?after='+Math.max(0,cursor.current)+'&limit=500',{signal:controller.signal});
        if(controller.signal.aborted)return;
        save(result.runs);
        const count=result.events.length;
        cursor.current=result.events.at(-1)?.id??Math.max(0,cursor.current);
        set(old=>[...old,...result.events]);
        if(count<500)break;
      }while(!controller.signal.aborted&&cursor.current<latest);
    }
    void read().catch(e=>{if(!controller.signal.aborted)fail(e.message);});
    return ()=>controller.abort();
  },[root,latest,retry]);
  return {rows,runs,error,retry:()=>again(n=>n+1)};
}

function Timeline({events,technical}:{events:TraceEvent[];technical:boolean}){
  const {source}=useDesk();
  const [query,search]=useState('');
  const [kind,filter]=useState('');
  const [reverse,order]=useState(true);
  const [count,more]=useState(50);
  const matches=events.filter(e=>(!kind||e.kind===kind)&&(!query||JSON.stringify(e).toLowerCase().includes(query.toLowerCase())));
  const rows=(reverse?[...matches].reverse():matches).slice(0,count);
  return <Panel title={technical?'事件回放':'关键动作'} icon={<Terminal size={16}/>} extra={<small>{matches.length} 条</small>}>
    <div className="trace-filter">
      <label className="search-bar"><Search size={14}/><input placeholder="搜索动作或标识" aria-label="搜索运行事件" value={query} onChange={e=>search(e.target.value)}/></label>
      <select aria-label="事件类型" value={kind} onChange={e=>filter(e.target.value)}><option value="">全部事件</option>
        {[...new Set(events.map(e=>e.kind))].map(k=><option key={k} value={k}>{traceKinds[k]??k}</option>)}</select>
      <button onClick={()=>order(!reverse)}>{reverse?'最新在前':'最早在前'}</button>
    </div>
    <div className="trace-list">
      {rows.map(e=><details className={'event'+(e.error_type?' fault':'')} key={e.id}>
        <summary><time>{new Date(e.time).toLocaleTimeString('zh-CN',{hour12:false})}</time>
          <span><b>{technical?traceKinds[e.kind]??e.kind:description(e)}</b>
            {technical?<small>{e.name??e.packet_kind??e.message}</small>:<small>{agentName(e.agent)}{e.agent?' · ':''}{reviewPlanLabel(e.summary)}</small>}</span>
          <small>{e.duration_ms!=null?format(e.duration_ms)+' ms':e.kind==='tool_start'?e.name:'#'+e.id}</small></summary>
        <p>{time(e.time,true)} · {e.message}</p>
        {e.summary?.evidence&&<button className="plain text-link" onClick={()=>source(e.summary.evidence)}>回查工具读取的原文<ChevronRight size={13}/></button>}
        {technical?<pre>{JSON.stringify(e,null,2)}</pre>:<>{e.target&&<p>目标　{e.target}</p>}{e.error_type&&<p>原因　{e.error_type}</p>}
          {e.summary&&Object.keys(e.summary).length>0&&<pre>{JSON.stringify(e.summary,null,2)}</pre>}</>}
      </details>)}
      {!rows.length&&<p className="muted">暂无符合条件的事件。</p>}
    </div>
    {matches.length>count&&<button className="plain more" onClick={()=>more(c=>c+80)}>加载更多记录</button>}
  </Panel>;
}

export function RunView(){
  const {detail:d,root,jump,ask}=useDesk();
  const t=d.task;
  const latest=d.events.at(-1)?.id??0;
  const {rows,runs,error,retry}=useTrace(root,latest);
  const [run,choose]=useState('');
  const [tech,mode]=useState(false);
  const [draft,open]=useState(false);
  const events=useMemo(()=>rows.filter(e=>!run||e.run_id===run),[rows,run]);
  const last=events.at(-1);
  const todo=[...events].reverse().find(e=>e.name==='write_todos'&&Array.isArray(e.summary?.todos));
  const delegated=events.some(e=>e.kind==='delegated');
  const keyEvents=events.filter(e=>!['model_end','model_start','tool_end'].includes(e.kind));
  const summary=useMemo(()=>{
    // 按各次运行当前的工作包归类，分别统计模型、工具和成果登记次数。
    const phases=new Map<string,{count:number;tools:number;saved:number}>();
    const current=new Map<string,string>();
    for(const e of events){
      if(e.kind==='packet_ready')current.set(e.run_id,e.packet_kind);
      const phase=current.get(e.run_id);
      if(!phase)continue;
      if(!phases.has(phase))phases.set(phase,{count:0,tools:0,saved:0});
      const group=phases.get(phase)!;
      if(e.kind==='model_start')group.count++;
      if(e.kind==='tool_start')group.tools++;
      if(e.kind==='packet_saved')group.saved++;
    }
    return [...phases.entries()];
  },[events]);
  const lastPacket=[...events].reverse().find(e=>e.kind==='packet_ready');
  const drafts=useData(!d.historical&&t.origin!=='legacy'&&events.some(e=>e.kind==='chapter_drafted')?root+'/drafts':undefined,d.revision);
  return <div className="page-width run-page">
    <div className="page-title"><div><h1>研究运行</h1><p>{t.readonly?'历史回放 · ':''}{duration(t.active_seconds??t.runtime_seconds)} · {format(t.usage.calls)} 次模型调用 · {format(t.usage.tokens)} Token</p></div>
      <TaskActions/></div>
    <div className="run-heading">
      <div className="switcher"><button className={!tech?'chosen':''} onClick={()=>mode(false)}>简洁模式</button>
        <button className={tech?'chosen':''} onClick={()=>mode(true)}>技术模式</button></div>
      <select aria-label="执行版本" value={run} onChange={e=>choose(e.target.value)}><option value="">全部运行</option>
        {runs.map((r,i)=><option key={r.run_id} value={r.run_id}>第 {runs.length-i} 次 · {statuses[r.status]??r.status} · {r.run_id.slice(0,8)}</option>)}</select>
      <a href={root+'/trace/export'} download className="plain text-link"><ArrowDownToLine size={15}/>导出 Trace</a>
    </div>
    {error&&<Wait error={error} retry={retry}/>}
    <section className="current-action">
      <div className="small-line"><StatusBadge task={t}/><span>{stages[t.stage]??t.stage}</span></div>
      <h3>{last?description(last):active.has(t.status)?'等待运行事件':'尚无运行事件'}</h3>
      {lastPacket&&<p>最近工作 · {phaseNames[lastPacket.packet_kind]} · {lastPacket.target}　{reviewPlanLabel(lastPacket.summary)}</p>}
      {t.error&&<p className="warning">{t.error}</p>}
      <div className="actions compact">
        <button onClick={()=>ask({},'当前研究做到哪里了？')}>询问进度</button>
        {d.report_revision&&<button onClick={()=>jump('report')}>阅读已登记正文</button>}
        {!!drafts.data?.chapters.length&&<button onClick={()=>open(true)}>未合并草稿 · {drafts.data.chapters.length} 章</button>}
      </div>
    </section>
    {tech&&<Panel title="执行标识" icon={<Terminal size={16}/>}>
      <div className="run-keys"><span>Task</span><code>{t.id}</code><span>Run</span><code>{run||t.run_id||'尚未启动'}</code>
        <span>Thread</span><code>{t.thread_id||'旧版没有线程记录'}</code>
        <span>正文事件</span><code>{d.report_revision??'未登记'} · 科研状态 {d.revision}</code></div>
    </Panel>}
    {!tech&&summary.length>0&&<Panel title="按阶段查看" icon={<Layers size={16}/>}>
      <div className="phase-line caption"><span>阶段</span><span>模型</span><span>工具</span><span>登记</span></div>
      {summary.map(([key,value])=><div className="phase-line" key={key}><b>{phaseNames[key]??key}</b><span>{value.count} 次</span><span>{value.tools} 次</span>
        <span>{value.saved} 项</span></div>)}
    </Panel>}
    {delegated&&<Panel title="实际专家委派" icon={<GitBranch size={16}/>}><DelegationLog events={events}/></Panel>}
    {!tech&&(!run||run===t.run_id)&&d.topics.length>0&&<Panel title="研究计划与产物" icon={<BookOpen size={16}/>} extra={<small>{d.summary.findings} 条研究发现</small>}>
      {d.topics.map(q=><details key={q.id}><summary>{q.question}</summary>
        {d.research.findings.filter((f:Row)=>f.question_id===q.id).map((f:Row)=><div key={f.id} className="finding">
          <p>{f.statement}</p><small>{f.conditions}</small>
          <button className="plain text-link" onClick={()=>jump('graph',{node:'finding:'+f.id})}>追溯研究依据<ChevronRight size={14}/></button></div>)}
      </details>)}
    </Panel>}
    {todo&&<Panel title="已登记的待办" icon={<Check size={16}/>}>{todo.summary.todos.map((item:Row,i:number)=>
      <p key={i}>{item.status==='completed'?'已完成':item.status==='in_progress'?'进行中':'待执行'}　{item.content??'历史记录未保存文字'}</p>)}</Panel>}
    {t.origin!=='legacy'&&<Panel title="各阶段模型用量" icon={<Activity size={16}/>}><PhaseBreakdown root={root} run={run} latest={d.last_event?.id??0}/></Panel>}
    <Timeline key={String(tech)+run} events={tech?events:keyEvents} technical={tech}/>
    {draft&&<Versions initial close={()=>open(false)}/>}
  </div>;
}

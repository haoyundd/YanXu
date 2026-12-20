import {useState} from 'react';
import {Presentation} from 'lucide-react';
import {ArrowDownToLine, ArrowRight, BookOpen, CheckCircle2, ClipboardCheck, Clock3, FileSearch, FileText, FolderOpen, History, ListTodo, LockKeyhole, MessageCircleQuestion, Pause, PencilLine, Play, RotateCw, ShieldCheck, Square} from 'lucide-react';
import {Budget, GoalFields} from './Setup';
import {Confirm, LinkButton, Modal, Panel, active, duration, format, stages, time, useDesk} from './ui';
import type {Row} from './ui';

// 针对当前任务状态显示唯一可用的启动方式。在确认之前只做材料解析和本地问答。
export function TaskActions(){
  const {detail:d,busy,act,settings,notify,configure,jump}=useDesk();
  const t=d.task;
  const [action,request]=useState('');
  const [error,fail]=useState('');
  const labels:Record<string,string>={start:'启动研究',resume:'继续研究',retry:'重试研究',cancel:'取消研究',pause:'暂停研究',export:'生成 Word'};
  const start=t.status==='ready'?'start':t.status==='paused'?'resume':['failed','incomplete','review'].includes(t.status)?'retry':'';
  async function perform(name:string){
    fail('');
    try{
      await act(name);
      request('');
      notify(name==='export'?'Word 已生成并回读':name==='pause'?'已请求暂停':name==='cancel'?'已请求取消':'已加入执行队列');
      if(['start','resume','retry'].includes(name))jump('events');
    }catch(e){fail((e as Error).message);}
  }
  if(t.readonly||d.historical)return null;
  const launch=['start','resume','retry'].includes(action);
  return <div className="actions task-actions">
    {start&&!!t.source_count&&<button className={t.status==='ready'?'primary':''} disabled={!!busy} onClick={()=>{fail('');request(start);}}>
      {start==='retry'?<RotateCw size={15}/>:<Play size={15}/>}{labels[start]}</button>}
    {['queued','running'].includes(t.status)&&<button disabled={!!busy} onClick={()=>void perform('pause')}><Pause size={15}/>暂停</button>}
    {['running','queued','paused','waiting_human'].includes(t.status)&&<button disabled={!!busy} onClick={()=>request('cancel')}><Square size={13}/>取消任务</button>}
    {d.report_revision&&!d.delivery.delivery_kind&&!active.has(t.status)&&<button disabled={!!busy} onClick={()=>void perform('export')}><FileText size={15}/>生成 Word</button>}
    {!!error&&!action&&<p role="alert" className="problem">{error}</p>}
    {action&&<Confirm title={labels[action]} close={()=>request('')} busy={!!busy} submit={()=>launch&&!settings?.configured?configure():void perform(action)}
      action={launch&&!settings?.configured?'查看平台状态':'确认'+labels[action]} text={<div className="review-form">
        <h3>{t.title}</h3>{launch?<><p>将向 {settings?.model||'DeepSeek'} 发送本任务要求、必要材料片段和研究内容，按模型实际用量计费。</p>
        <Budget settings={t.run_settings?.model?t.run_settings:settings}/>
        <p>个人可用 {format(settings?.available)} Token。{t.run_id?'沿用原运行和已登记成果，已用 '+format(t.usage.tokens)+' Token。':''}</p>
        {!settings?.configured&&<p className="notice">请联系本机维护者配置平台模型。当前仍可浏览材料并在本机查证。</p>}</>:<p>取消后将停止本次执行，保留已经登记的研究记录。若稍后还需继续，请使用暂停。</p>}
        {error&&<p className="problem">{error}</p>}</div>}/>}
  </div>;
}

// 额度增加只更新可用数，继续研究仍需本人确认。预算改动不触发模型请求。
function ResearchBudget(){
  const {detail:d,settings,act,notify,busy}=useDesk();
  const t=d.task;
  const [value,edit]=useState<string>(),[error,fail]=useState('');
  const spent=t.usage.tokens+(t.usage.reserved_tokens??0);
  const cap=t.run_settings?.max_tokens as number|undefined;
  const available=settings?.available??0;
  const max=spent+available;
  const enough=available>=(t.required_tokens||1)&&(cap==null||cap-spent>=(t.required_tokens||1));
  const limited=t.status==='paused'&&['quota_personal','quota_task'].includes(t.error_type??'');
  async function update(){
    try{await act('budget',{max_tokens:Number(value)});edit(undefined);notify('预算已更新，研究状态不变');}
    catch(e){fail((e as Error).message);}
  }
  if(t.readonly||d.historical||!settings)return null;
  return <div className="research-budget">
    <div><span>单项预算　<b>{cap==null?'未设置':format(cap)}</b></span>
      <span>本项已用　<b>{format(t.usage.tokens)}</b></span>
      <span>个人可用　<b>{format(available)}</b> Token</span>
      {!active.has(t.status)&&t.status!=='cancelled'&&<button onClick={()=>{fail('');edit(String(Math.min(max,cap??max)));}}><PencilLine size={14}/>调整预算</button>}
    </div>
    {limited&&<p className="notice">{enough?'额度已补足，等待你继续研究。':available<(t.required_tokens||1)?'个人余额不足，请联系管理员追加。':'请先提高本项研究的预算上限。'}
      {!!t.required_tokens&&' 下一次调用需要预留 '+format(t.required_tokens)+' Token。'}</p>}
    {value!==undefined&&<Modal title="调整单项研究预算" locked={!!busy} close={()=>edit(undefined)}>
      <form onSubmit={e=>{e.preventDefault();void update();}}><div className="modal-body auth-pile">
        <p>已用及预留 {format(spent)} Token，个人可用 {format(available)} Token。</p>
        <label className="field">新的总上限（Token）<input type="number" value={value} onChange={e=>edit(e.target.value)} required min={spent+1} max={max} step={1}/></label>
        <p>可设置到 {format(max)} Token。保存后不会自动启动研究。</p>
        {!available&&<p className="problem">余额不足，请先联系管理员。</p>}
        {error&&<p role="alert" className="problem">{error}</p>}
      </div><footer className="actions"><button type="button" onClick={()=>edit(undefined)}>取消</button>
        <button className="primary" disabled={!!busy||!available}>保存预算</button></footer></form>
    </Modal>}
  </div>;
}

// 真实完成项和待办分开显示。草稿、回读、版面核验互不推断。
export function ResearchOverview(){
  const {detail:d,jump,ask,busy,act,notify,download,settings}=useDesk();
  const [goal,edit]=useState<Row|null>(null);
  const [error,fail]=useState('');
  const {task:t,summary:s,progress:p,coverage:c,delivery:w}=d;
  const review=w.delivery_kind==='review';
  const drafted=s.chapters.length>0;
  const counts=s.counts??{};
  const sourceNote=c.files+' 份上传 · '+c.references+' 份参考材料';
  const limited=t.error_type==='BudgetStop';
  const title=d.historical?'历史登记稿':w.delivered?'报告已交付':t.review_delivered?'审阅稿已交付':review?'已有审阅稿':drafted?'正文已登记':t.status==='ready'&&t.source_count?'材料已就绪':'研究进展';
  const para=p.paragraph_reviews,chapter=p.omission_reviews;
  const canEdit=!t.readonly&&t.status==='ready'&&!t.run_id&&!!t.source_count;
  const missing=c.missing??[];
  const needsAudit=s.problems>0||s.contradictions>0;
  async function save(){
    try{
      await act('goal',{...goal,min_chars:Number(goal!.min_chars),expected_revision:d.revision});
      edit(null);notify('研究要求已保存，尚未启动');
    }catch(e){fail((e as Error).message);}
  }
  return <div className="overview page-width">
    <div className="overline"><span>{title}</span><i/>更新于 {time(t.updated_at,true)}</div>
    <h1>{t.title}</h1>
    <div className="meta"><span><FolderOpen size={14}/>{sourceNote}</span>{drafted&&<span><FileText size={14}/>{s.chapters.length} 章 · {format(s.characters)} 汉字</span>}
      {t.active_seconds!=null&&<span><Clock3 size={14}/>{duration(t.active_seconds)}</span>}</div>
    <div className="actions feature-actions">
      {drafted&&<button className="primary" onClick={()=>jump('report')}><BookOpen size={16}/>阅读报告</button>}
      {!d.historical&&<button onClick={()=>jump('brief')}><Presentation size={16}/>汇报模式</button>}
      {!drafted&&<button onClick={()=>jump('materials')}><FileSearch size={16}/>浏览材料</button>}
      {needsAudit&&<button onClick={()=>jump('audit')}><ShieldCheck size={16}/>查看审计</button>}
      {w.delivery_kind&&<a className="button" href={download} download><ArrowDownToLine size={15}/>{review?'下载审阅稿':'下载 Word'}</a>}
      <TaskActions/>
    </div>
    <ResearchBudget/>
    {((t.error&&!['quota_personal','quota_task'].includes(t.error_type??''))||t.readonly||d.historical)&&<div className={'state-note'+(t.error?' warn':'')}>
      {t.readonly?<LockKeyhole size={16}/>:<History size={16}/>}
      <div>{t.error&&<p><b>{limited?'预算暂停':t.status==='failed'?'执行失败':'上次停止'}</b>　{t.error}</p>}
      {t.readonly&&<p>{t.origin==='legacy'?'旧版档案 · 仅显示留存的原稿和原文。':'只读回放 · '}{t.archive_label}</p>}
      {d.historical&&<p>正在查看历史稿。<button className="plain text-link" onClick={()=>jump('overview',{version:undefined})}>返回当前稿</button></p>}</div>
    </div>}
    {drafted?<div className="metric-band">
      <button onClick={()=>jump('materials')}><span>已引用材料</span><b>{c.cited.length}<small> / {c.references} 份</small></b></button>
      <button onClick={()=>jump('audit')}><span>段落正审</span><b>{para.completed}<small> / {s.paragraphs} 段</small></b></button>
      <button onClick={()=>jump('audit')}><span>章节反审</span><b>{chapter.completed}<small> / {s.chapters.length} 章</small></b></button>
      <button onClick={()=>jump('audit')}><span>全局审阅</span><b className="metric-text">{s.global_review?'已登记':t.origin==='legacy'?'未留存':'待完成'}</b></button>
    </div>:<div className="metric-band">
      <button onClick={()=>jump('materials')}><span>解析材料</span><b>{c.files}<small> 份</small></b></button>
      <button onClick={()=>jump('events')}><span>研究问题</span><b>{d.topics.length}<small> 个</small></b></button>
      <button onClick={()=>jump('events')}><span>研究发现</span><b>{s.findings}<small> 条</small></b></button>
      <button onClick={()=>jump('events')}><span>模型调用</span><b>{format(t.usage.calls)}<small> 次</small></b></button>
    </div>}
    {(needsAudit||missing.length>0)&&<section className="priorities">
      <div className="section-title"><h2>先看这些问题</h2><LinkButton onClick={()=>jump('audit')}>全部 {s.problems} 条检查记录</LinkButton></div>
      {!!s.contradictions&&<button className="priority" onClick={()=>jump('audit')}><i className="red-dot"/><div><b>{s.contradictions} 条主张存在原文反证</b><p>从报告原句进入，逐条核对判断理由和原始出处。</p></div><ArrowRight size={17}/></button>}
      {!!missing.length&&<button className="priority" onClick={()=>ask({},'哪些章节遗漏了必引材料？')}><i className="gold-dot"/><div><b>{[...new Set(missing.map((m:Row)=>m.target))].length} 章缺少指定来源</b><p>{c.retrospective?'按当前规则补查 · ':''}{[...new Set(missing.flatMap((m:Row)=>m.missing))].join('、')}</p></div><MessageCircleQuestion size={17}/></button>}
      {!!(counts.numeric_undetermined||counts.numeric_fail)&&<button className="priority" onClick={()=>jump('audit',{anchor:'numeric'})}><i className="gold-dot"/><div><b>{counts.numeric_undetermined||0} 条数值待核实</b>
        <p>{s.verification_format?'另有 '+s.verification_format+' 条核验输入形式有误，尚不能据此判定数字错误。':'对照计算来源、原始量值及其单位。'}</p></div><ArrowRight size={17}/></button>}
      {!s.contradictions&&!counts.numeric_undetermined&&!counts.numeric_fail&&!missing.length&&<p>涉及 {s.unresolved_locations} 个正文段落，可进入审计逐条查看。</p>}
    </section>}
    <Panel title="研究目标" icon={<ClipboardCheck size={17}/>} extra={canEdit?<button className="plain text-link" onClick={()=>{fail('');edit({title:t.title,instructions:t.instructions??'',min_chars:t.min_chars});}}><PencilLine size={14}/>编辑要求</button>:<span className="muted">目标 {format(t.min_chars)} 汉字</span>}>
      <p className="instructions">{t.instructions||'根据任务材料与要求撰写有原文依据的报告。'}</p>
      {!drafted&&<><Budget settings={t.run_settings?.model?t.run_settings:settings}/><p className="muted">普通提问不会启动研究。确认启动后才会调用科研模型。</p></>}
      {d.topics.length>0&&<details><summary>查看 {d.topics.length} 个研究问题</summary><ol>{d.topics.map(q=><li key={q.id}>{q.question}</li>)}</ol></details>}
    </Panel>
    <Panel title="执行与交付" icon={<ListTodo size={17}/>} extra={<LinkButton onClick={()=>jump('events')}>运行记录</LinkButton>}>
      <div className="overview-run"><span>{stages[t.stage]||t.stage}</span><b>{format(t.usage.calls)} 次调用</b><b>{format(t.usage.tokens)} Token</b></div>
      {d.last_event&&<p className="muted">{time(d.last_event.time)}　{d.last_event.message}</p>}
      {w.delivery_kind&&<p><CheckCircle2 size={14}/> {w.delivered?'已正式交付':t.review_delivered?'审阅稿已交付':'审阅稿'} · {w.word_readback?.passed?'Word 回读通过':'未留存回读记录'} · {w.layout_verified?'版面已核验':'版面未核验'}</p>}
    </Panel>
    {goal&&<Modal title="编辑研究要求" close={()=>edit(null)} locked={!!busy}><form onSubmit={e=>{e.preventDefault();void save();}}>
      <div className="modal-body"><GoalFields goal={goal} set={edit}/>{error&&<p className="problem">{error}</p>}</div>
      <footer className="actions"><button type="button" disabled={!!busy} onClick={()=>edit(null)}>取消</button><button className="primary" disabled={!!busy}>保存要求</button></footer>
    </form></Modal>}
  </div>;
}

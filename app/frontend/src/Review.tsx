import {useMemo, useState} from 'react';
import {BookOpen, ChevronRight, GitFork, History, MessageCircleQuestion, PencilLine, Search, ShieldCheck} from 'lucide-react';
import {matchingGroups, nature, problemNames, reviewGroups, reviewImpact, reviewPlanLabel} from './audit';
import type {ReviewGroup} from './audit';
import {Blank, LinkButton, Panel, excerpt, locate, relations, useDesk, verdicts} from './ui';
import type {Row, Target} from './ui';
import {intersect} from './reading';

const ranks=['优先处理','需要核实','需要关注','一般建议'];
const names:Record<string,string>={forward:'正向审阅',reverse:'反向审阅',global:'全局审阅'};
const riskColor=(v:string)=>v==='contradicted'?'danger':['supported','qualified'].includes(v)?'good':'warning';

function Sources({items}:{items:Row[]}){
  const {words,source,detail:d}=useDesk();
  return <div className="review-sources">
    {items.map((ref,i)=><button className={'source-ref '+ref.relation} key={ref.evidence_id+i} disabled={!d.locations[ref.evidence_id]}
      onClick={()=>source(ref.evidence_id,{role:ref.relation,start:ref.start,end:ref.end})}>
      <div><span className="tag">{relations[ref.relation]||ref.relation||'原文'}</span><b>{words(ref.evidence_id)}</b><ChevronRight size={14}/></div>
      {ref.quote&&<p>{ref.quote}</p>}
    </button>)}
  </div>;
}

function Claim({claim:c,issues}:{claim:Row;issues:Row[]}){
  return <div className="claim-compare">
    <div className="quote-pair"><div className="report-quote"><small>报告原句</small><blockquote>{c.quote||c.statement}</blockquote></div>
      <div><small>审阅采用的原文</small>{c.evidence?.length?<Sources items={c.evidence}/>:<p>本条没有独立原文引句。</p>}</div></div>
    <div className="judgment">
      <b className={riskColor(c.verdict)}><ShieldCheck size={15}/>{verdicts[c.verdict]??c.verdict}</b>
      <p>{c.reason||'未登记具体理由'}</p>
      {issues.filter(it=>it.claim_id===c.claim_id).map((item,i)=><span className="tag" key={i}>{nature(item).label}</span>)}
    </div>
    {!!c.numeric_results?.length&&<section className="numeric-records"><h4>数值与单位核验</h4>
      {c.numeric_results.map((r:Row,i:number)=>{
        const spec=c.numeric?.[i];
        const format=nature({code:'numeric_fail',detail:r}).name==='核验输入';
        return <div className="number-check" key={i}>
          <b>{r.reported_value??spec?.reported?.value}{r.result_unit??spec?.reported?.unit} · {r.status==='pass'?'复算一致':r.status==='undetermined'?'待核实':format?'核验输入有误':'核验失败'}</b>
          {spec&&<p>{spec.operation==='direct'?'直接对照':spec.operation} · {spec.inputs?.map((x:Row)=>x.value+x.unit).join('、')}{r.computed_value!=null?' → '+r.computed_value+(r.result_unit??''):''}</p>}
          <p>{r.message}</p>{format&&<small>当前记录无法判定这个数值是否错误。</small>}</div>;
      })}
    </section>}
    <details className="internal"><summary>定位详情</summary><code>{c.claim_id}</code><span>正文字符 {c.start} – {c.end}</span></details>
  </div>;
}

function ReviewActions({target:s}:{target:Target}){
  const {ask,revise,graph,jump,detail:d,select}=useDesk();
  const node=s.claim_id??(s.paragraph_id?'paragraph:'+s.paragraph_id:s.chapter_id?'audit:reverse:'+s.chapter_id:'audit:global:report');
  return <div className="actions compact review-actions">
    {s.paragraph_id&&<button onClick={()=>{select(s);jump('report',{anchor:s.paragraph_id});}}><BookOpen size={14}/>定位原句</button>}
    {!d.historical&&d.task.origin!=='legacy'&&<button onClick={()=>graph(node,s)}><GitFork size={14}/>证据图</button>}
    {!d.historical&&s.claim_id&&d.task.origin!=='legacy'&&<button onClick={()=>jump('brief',{anchor:'claim',node:s.claim_id})}>并排核对</button>}
    <button onClick={()=>ask(s,'为什么这句话需要核对？')}><MessageCircleQuestion size={14}/>询问研序</button>
    {!d.historical&&<button className="soft" onClick={()=>revise(s)}><PencilLine size={14}/>{d.task.readonly?'修改建议':'提出修订'}</button>}
  </div>;
}

// 侧栏使用同一段落的有效正审。失效判断、尚未审阅和无记录分开呈现。
export function ReviewPane(){
  const {current:s,detail:d,jump}=useDesk();
  const record=d.audit.find(a=>a.kind==='forward'&&a.target===s.paragraph_id);
  if(!s.paragraph_id)return <Blank title="选择报告中的一句话"><p>点击原句或段落下方的审阅按钮，查看正文与原文对照。</p>
    <button onClick={()=>jump('audit')}>打开审计</button></Blank>;
  if(!record||record.status!=='current')return <Blank title={record?'这段需要重新审阅':'没有这段的审阅记录'}>
    {d.historical&&<p>旧稿只展示当时登记的判断。</p>}<ReviewActions target={s}/></Blank>;
  const claims:Row[]=record.claims.filter((c:Row)=>s.claim_id?c.claim_id===s.claim_id:
    s.start!=null&&s.end!=null?intersect(c,s.start,s.end):true);
  const plan=reviewPlanLabel(record.review_plan);
  return <div className="pane-scroll review-pane" key={s.claim_id||s.paragraph_id}>
    <h3>{locate(d,s)}</h3>
    {plan&&<p className="muted">{plan}</p>}
    <ReviewActions target={s}/>
    {claims.length?claims.map(c=><Claim claim={c} key={c.claim_id} issues={d.checks.errors??[]}/>):<p>该选区没有对应的逐句判断。</p>}
    <details><summary>本段审阅说明</summary><p>{record.reason}</p>
      {!!record.comparison_ids?.length&&<><p>补查候选仅供对照，不能据此认定支持。</p>
        <Sources items={record.comparison_ids.map((id:string)=>({evidence_id:id,relation:'candidate'}))}/></>}
    </details>
  </div>;
}

function Group({group:g}:{group:ReviewGroup}){
  const {detail:d}=useDesk();
  const [index,pick]=useState(0);
  const c=g.claims[index]??g.claims[0],item=g.issues[0],info=nature(item);
  const ch=d.report?.chapters.find((chapter:Row)=>chapter.chapter_id===g.target||chapter.paragraphs.some((p:Row)=>p.paragraph_id===g.target));
  const p=ch?.paragraphs.find((p:Row)=>p.paragraph_id===g.target);
  const target:Target={chapter_id:ch?.chapter_id,paragraph_id:p?.paragraph_id,claim_id:c?.claim_id};
  const refs=(item.detail?.evidence_ids??item.evidence_ids??[]).map((id:string)=>({evidence_id:id,relation:'review'}));
  return <section className="audit-detail">
    <div className="small-line"><span className={'rank rank-'+info.rank}>{ranks[info.rank]}</span><span>{info.name}</span><span>·</span><b>{locate(d,target)}</b></div>
    <h2>{info.label}</h2>
    {g.claims.length>1&&<div className="switcher">{g.claims.map((claim,i)=><button key={claim.claim_id} onClick={()=>pick(i)} className={i===index?'chosen':''}>判断 {i+1}</button>)}</div>}
    {c?<Claim claim={c} issues={g.issues}/>:<>
      {(g.quote||p?.text)&&<div className="report-quote"><small>{g.quote?'正文原句':'关联段落'}</small><blockquote>{g.quote||p.text}</blockquote></div>}
      <p>{item.detail?.description||item.detail?.message||item.message||'没有进一步说明，建议核对原始记录。'}</p>
      <Sources items={refs}/>
    </>}
    <div className="action-hint"><b>建议处理</b><p>{info.action}</p></div>
    <ReviewActions target={{...target,evidence_ids:refs.map((r:Row)=>r.evidence_id).slice(0,12)}}/>
    <details className="internal"><summary>展开 {g.issues.length} 条检查记录</summary>{g.issues.map((issue,i)=><pre key={i}>{JSON.stringify(issue,null,2)}</pre>)}</details>
  </section>;
}

// 以原句为单位浏览保留全部原始检查记录。优先级仅用于排序，与交付门控相互独立。
export function Audit(){
  const {detail:d,route,jump,review,ask}=useDesk();
  const [filter,choose]=useState(route.anchor==='numeric'?'numeric':'');
  const [keyword,search]=useState('');
  const [id,pick]=useState('');
  const [view,show]=useState<'issues'|'all'|'impact'>(d.summary.problems?'issues':'all');
  const [kind,mode]=useState('forward');
  const {groups,problems}=useMemo(()=>reviewGroups(d.report,d.audit,d.checks.errors??[],[]),[d.report,d.audit,d.checks]);
  const matches=useMemo(()=>(filter==='numeric'?groups.filter(g=>g.issues.some(i=>i.code.startsWith('numeric_'))):matchingGroups(groups,filter))
    .filter(g=>[g.location,g.quote,...g.claims.map(c=>c.reason),...g.issues.map(i=>i.detail?.description)].join(' ').toLowerCase().includes(keyword.toLowerCase().trim()))
    .sort((a,b)=>nature(a.issues[0]).rank-nature(b.issues[0]).rank),[filter,keyword,groups]);
  const selected=matches.find(g=>g.key===id)??matches[0];
  const impact=reviewImpact(d.impact,d.audit,d.report);
  const counts=d.summary.counts??{};
  const p=d.progress;
  const applied=d.audit.filter(a=>a.kind===kind);
  if(d.task.origin==='legacy')return <div className="page-width audit-page"><h1>旧版审阅记录</h1>
    <p>以下为当时保存的旧版记录，不能直接作为新版事实审计。</p>
    {d.legacy_reviews?.length?d.legacy_reviews.map(r=><div className="panel" key={r.target}><b>{r.target} · {r.status}</b><p>{r.reason||r.summary}</p></div>):<Blank title="没有留存逐段审阅记录"/>}</div>;
  if(!d.report)return <Blank title="等待登记正文和独立审阅"><button onClick={()=>jump('events')}>查看运行</button></Blank>;
  return <div className="page-width audit-page">
    <div className="page-title"><div><h1>事实审计</h1>
      <p>正审 {p.paragraph_reviews.completed}/{d.summary.paragraphs} 段　反审 {p.omission_reviews.completed}/{d.summary.chapters.length} 章　{d.summary.global_review?'全局审阅已登记':'全局待审'}　{d.historical?'历史稿':d.delivery.delivered?'已交付':'未正式交付'}</p>
    </div><button onClick={()=>ask({},'报告有哪些问题？')}><MessageCircleQuestion size={15}/>询问研序</button></div>
    {!d.checks.record_missing&&<><div className="audit-counts">
      {([['','检查记录',problems.length],['semantic_contradicted','原文反证',d.summary.contradictions],['numeric_fail','核验失败',counts.numeric_fail],
        ['numeric_undetermined','数值待核',counts.numeric_undetermined],['semantic_insufficient','证据不足',counts.semantic_insufficient],['semantic_needs_human','人工待核',counts.semantic_needs_human]] as const)
        .map(([key,name,n])=><button key={key} className={filter===key&&view==='issues'?'chosen':''} onClick={()=>{choose(key);pick('');show('issues');search('');}}><span>{name}</span><b>{n??0}</b></button>)}
    </div>
    <p className="count-note">{problems.length} 条检查记录中可定位到 {d.summary.unresolved_locations} 个段落，同一句可触发多项检查。未单独登记人工确认的错误数。
      {d.summary.verification_format>0&&<strong> 其中 {d.summary.verification_format} 条核验输入格式有误，无法据此判定数值错误。</strong>}</p></>}
    {d.checks.record_missing&&<p className="notice">未留存该版本完整门控回执。下方仅展示能核对到的独立审阅。</p>}
    <div className="switcher">
      <button className={view==='issues'?'chosen':''} onClick={()=>show('issues')}>待处理 · {groups.length} 组</button>
      <button className={view==='all'?'chosen':''} onClick={()=>show('all')}>审阅记录 · {d.audit.length}</button>
      {!d.historical&&<button className={view==='impact'?'chosen':''} onClick={()=>show('impact')}>修订影响</button>}
    </div>
    {view==='issues'&&<>
      <div className="audit-filters"><label className="search-bar"><Search size={14}/><input value={keyword} onChange={e=>search(e.target.value)} placeholder="搜索原句、理由或章节" aria-label="搜索审阅问题"/></label>
        <select value={filter} aria-label="问题分类" onChange={e=>{choose(e.target.value);pick('');}}><option value="">全部问题</option><option value="numeric">全部数值检查</option>
          {Object.keys(counts).map(key=><option key={key} value={key}>{problemNames[key]??key} · {counts[key]}</option>)}</select></div>
      {selected?<div className="audit-split">
        <div className="audit-index">{matches.map(g=>{
          const item=g.issues[0],info=nature(item);
          return <button key={g.key} className={g.key===selected.key?'chosen':''} onClick={()=>pick(g.key)}>
            <div><i className={'dot rank-'+info.rank}/><strong>{info.label}</strong><small>{g.issues.length} 条</small></div>
            <small>{g.location}</small><span>{excerpt(g.quote||item.detail?.description||item.detail?.message||info.action,72)}</span>
          </button>;
        })}</div><Group key={selected.key} group={selected}/>
      </div>:<Blank title={problems.length?'没有符合筛选的记录':d.checks.content_passed?'没有待处理的阻断项':'尚无待处理记录'}/>}
    </>}
    {view==='all'&&<div className="all-records">
      <div className="actions compact">{Object.entries(names).map(([k,n])=><button key={k} className={kind===k?'soft':''} onClick={()=>mode(k)}>{n}</button>)}</div>
      {!applied.length&&<Blank title="这个版本暂无对应审阅"/>}
      {applied.map(r=><details key={r.target}>
        <summary>{kind==='forward'?locate(d,{paragraph_id:r.target}):kind==='reverse'?locate(d,{chapter_id:r.target}):'全文'} · {r.status==='current'?'有效':'待复审'}
          {r.claims?' · '+r.claims.length+' 条主张':r.issues?' · '+r.issues.length+' 项意见':''}</summary>
        <p>{reviewPlanLabel(r.review_plan)}</p><p>{r.reason}</p>
        {r.status==='current'&&r.claims?.map((c:Row)=><button key={c.claim_id} className="plain claim-link" onClick={()=>review({paragraph_id:r.target,claim_id:c.claim_id})}>
          <b className={riskColor(c.verdict)}>{verdicts[c.verdict]??c.verdict}</b><span>{c.quote}</span><ChevronRight size={14}/></button>)}
        {r.issues?.map((it:Row,i:number)=><div key={i}><p>{it.description}</p><Sources items={it.evidence_ids.map((eid:string)=>({evidence_id:eid,relation:'review'}))}/></div>)}
      </details>)}
    </div>}
    {view==='impact'&&(d.history.length<2?<Blank title="还没有第二版登记正文"><p>检查点中的修订草稿不会使已登记审阅失效。</p></Blank>:
      <Panel title="最近一次登记变化" icon={<History size={16}/>}>
        <p>影响 {impact.affected} 项审阅，已复审 {impact.completed} 项，复用 {impact.reused} 项。目前仍有 {impact.pending.length} 项待复审。</p>
        {(['stale_audits','reused_audits'] as const).map(k=><details key={k} open><summary>{k==='stale_audits'?'受影响的审阅':'可复用的审阅'}</summary>
          {(d.impact[k]??[]).map((key:string)=>{
            const it=d.audit.find(a=>a.kind+':'+a.target===key);
            return <p key={key}>{it?names[it.kind]+' · '+it.target:key}　{!it?'已移除':it.status==='stale'?'待复审':k==='stale_audits'?'已复审':'仍有效'}</p>;
          })}</details>)}
        <LinkButton onClick={()=>jump('report')}>回到报告核对变化</LinkButton>
      </Panel>)}
  </div>;
}

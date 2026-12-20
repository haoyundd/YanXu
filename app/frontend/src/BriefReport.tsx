import {useState} from 'react';
import {ArrowDownToLine, ArrowRight, BookOpen, CheckCircle2, CircleDashed, FileDiff, ShieldCheck} from 'lucide-react';
import {BeforeAfter} from './Versions';
import {compareReports} from './reading';
import {Blank, Wait, downloadUrl, time, useData, versionName} from './ui';
import type {Row, Task} from './ui';
import type {SectionProps} from './briefing';

// 旧版取指定正文修订号，当前版沿用汇报快照。已交付 Word 的回执修订号与正文修订号分别使用。
function Revisions({d,body,root,go}:SectionProps){
  const earlier=d.history.filter(v=>d.report_revision!=null&&v.revision<d.report_revision);
  const [base,choose]=useState(earlier.at(-1)?.revision);
  const [offset,select]=useState(0);
  const before=useData(base?root+'/report?version='+base:undefined);
  const left=before.data;
  const diffs=left?.report&&body.report?compareReports(left.report,body.report):[];
  const diff=diffs[offset];
  const p=diff?.y??diff?.x;
  return <article className="brief-panel brief-changes">
    <div className="brief-caption"><FileDiff size={17}/><h2>版本对照</h2>
      <div className="brief-tools"><select aria-label="选择对照版本" value={base} onChange={e=>{choose(Number(e.target.value));select(0);}}>
        {earlier.map(v=><option key={v.revision} value={v.revision}>{v.label}</option>)}</select>
        <ArrowRight size={16}/><b>{versionName(d)}</b></div>
    </div>
    <div className="brief-pad">
      {!left?<Wait error={before.error} retry={before.retry} label="读取历史版本"/>:
        left.report_revision!==base||!left.report||!body.report?<p>无法读取所选版本，请重新选择。</p>:
        !diff?<p>两个版本没有可对照的段落变化。</p>:<>
          <div className="brief-tools version-navigation">
            <b>{p?.chapter} · 第 {p?.index} 段</b>
            <span>{diff.changes.join('、')}有变化</span>
            {diffs.length>1&&<select aria-label="选择变更段落" value={offset} onChange={e=>select(Number(e.target.value))}>
              {diffs.map((v,i)=><option key={v.id} value={i}>变更 {i+1} / {diffs.length}</option>)}</select>
            }
            {diff.x&&<button onClick={()=>go({id:d.task.id,page:'report',version:base,anchor:diff.id})}>读旧稿</button>}
            {diff.y&&<button onClick={()=>go({id:d.task.id,page:'report',anchor:diff.id})}>读新稿</button>}
          </div>
          <BeforeAfter before={diff.x?.content.text} after={diff.y?.content.text}/>
        </>}
    </div>
  </article>;
}

// 没有可比较的正文版本时，直接展示本版审阅进度与仍需处理的结论，避免用其他任务伪造前后对照。
function Pending({d,index,step,go}:SectionProps){
  const checks=d.progress;
  const reviews=[['逐段审阅',checks?.paragraph_reviews],['章节遗漏检查',checks?.omission_reviews]] as [string,Row|undefined][];
  const items=[
    {name:'存在反证',list:index.claims.filter(c=>c.verdict==='contradicted')},
    {name:'证据不足',list:index.claims.filter(c=>c.verdict==='insufficient')},
    {name:'原文不支持',list:index.claims.filter(c=>c.verdict==='unsupported')},
    {name:'需人工核对',list:index.claims.filter(c=>c.verdict==='needs_human')}
  ].filter(v=>v.list.length);
  return <article className="brief-panel brief-checks">
    <div className="brief-caption"><ShieldCheck size={18}/><h2>当前审阅进度</h2><small>{versionName(d)}{d.history.length?' · '+d.history.length+' 个登记版本':''}</small></div>
    <div className="brief-pad">
      {d.task.origin==='legacy'?<p>这份旧版档案不含新版分项审阅进度。</p>:
        <div className="check-stats">{reviews.map(([name,r])=><div key={name}>{name}
          <b>{r?.completed==null?'待登记':r.completed+' / '+(r.completed+(r.pending??0))}</b></div>)}
          <div>全局审阅<b>{d.summary.global_review?'已完成':'待完成'}</b></div>
        </div>}
      {d.task.error_type==='BudgetStop'&&<p className="finding-note caution">本次执行因预算暂停。已有结果保留，尚未通过的内容检查仍需处理。</p>}
      {items.length>0&&<div className="brief-tools">{items.map(item=>
        <button key={item.name} onClick={()=>step('claim',item.list[0].id)}>{item.name} {item.list.length}<ArrowRight size={14}/></button>)}</div>}
      {d.summary.paragraphs>0?<button onClick={()=>go({id:d.task.id,page:'audit'})}>查看审阅记录<ArrowRight size={15}/></button>:
        <Blank title="尚无已登记的正文"/>}
    </div>
  </article>;
}

export function BriefReport(props:SectionProps&{example?:Task;switchTask:(t:Task)=>void}){
  const {d,go,root,example,switchTask}=props;
  const w=d.delivery,task=d.task;
  const word=w.word_readback??w.readback;
  const delivered=!!w.delivered;
  const review=w.delivery_kind==='review';
  const layout=w.layout_verified?'已逐页确认':w.layout_status==='rendered'?'已渲染'+(w.layout?.pages?' '+w.layout.pages+' 页':'')+' · 待确认':'尚未渲染';
  const entries:[string,string,boolean][]=[
    ['内容检查',d.checks.content_passed?'已通过':d.checks.content_passed===false?'未通过':'待检查',d.checks.content_passed],
    ['Word 回读',word?.passed?'已通过':word?.passed===false?'未通过':'未登记',word?.passed],
    ['版面核验',layout,w.layout_verified]
  ];
  return <>
    <div className="brief-heading">
      <div><h1>{delivered?'报告已交付':task.review_delivered?'审阅稿已交付':review?'已生成审阅稿':'报告进度'}</h1>
        <p>{task.title} · {versionName(d)} · {time(task.updated_at,true)}</p></div>
      {d.summary.paragraphs>0&&<button onClick={()=>go({id:task.id,page:'report'})}><BookOpen size={16}/>打开报告</button>}
    </div>
    <div className="delivery-layout">
      {d.history.some(v=>d.report_revision!=null&&v.revision<d.report_revision)?<Revisions {...props}/>:<Pending {...props}/>}
      <article className="brief-panel receipt-panel">
        <div className="brief-caption"><h2>交付回执</h2><small>{w.revision!=null?'修订号 '+w.revision:w.delivery_kind?'旧版回执':'尚无交付'}</small></div>
        <div className="brief-pad">
          {entries.map(([label,state,passed])=><div className="receipt-state" key={label}>
            {passed?<CheckCircle2 size={19}/>:<CircleDashed size={19}/>}<b>{label}</b><span>{state}</span>
          </div>)}
          {review&&<p>{task.review_delivered?'Word 审阅稿已交付到本机，尚未通过正式内容验收。':'审阅稿可供核对，尚未正式交付。'}</p>}
          {delivered&&!w.layout_verified&&<p>Word 已交付，版面核验单独记录。</p>}
          {word?.docx_sha256&&<details><summary>Word 文件摘要 · SHA-256</summary><code>{word.docx_sha256}</code></details>}
          {w.delivery_kind&&<a className="button primary" href={downloadUrl(root,d)} download>
            <ArrowDownToLine size={17}/>下载{delivered?'报告':review?'审阅稿':'当前稿'} Word</a>}
        </div>
      </article>
    </div>
    {!delivered&&example&&<div className="example-link">
      <div><small>另一项已交付研究</small><b>{example.title}</b></div>
      <button onClick={()=>switchTask(example)}>切换查看交付案例<ArrowRight size={16}/></button>
    </div>}
  </>;
}

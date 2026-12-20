import {useState} from 'react';
import {ArrowDownToLine, Check, ExternalLink, FileCheck2, FileText, History} from 'lucide-react';
import {Blank, Modal, Wait, active, time, useData, useDesk, versionName} from './ui';
import type {Row} from './ui';
import {compareReports, textDiff} from './reading';

// 同一回执中的版次、页面数和 PDF 摘要一起确认。审阅稿通过版面核验也不会升级为正式稿。
export function Delivery({close}:{close:()=>void}){
  const {detail:d,taskApi,download,act,busy,notify}=useDesk();
  const w=d.delivery,t=d.task;
  const [checked,mark]=useState<number[]>([]);
  const [error,fail]=useState('');
  const [rendered,save]=useState<Row|null>(null);
  const layout=rendered??w.layout??(t.interrupt?.type==='layout'?t.interrupt:null);
  const pdf=taskApi+'/layout/'+w.revision;
  const canVerify=!t.readonly&&!active.has(t.status)&&!w.layout_verified;
  async function run(action:string){
    fail('');
    try{
      const result=await act(action,action==='layout/confirm'?{revision:w.revision,pdf_sha256:layout?.pdf_sha256,inspected_pages:checked}:undefined);
      if(action==='layout/render'){save(result);mark([]);}
      if(action==='layout/confirm')notify('当前版本的版面确认已登记');
    }catch(e){fail((e as Error).message);}
  }
  return <Modal title="Word 与版面核验" close={close} locked={!!busy}>
    <div className="modal-body review-form">
      <h3>{d.report?.title}</h3>
      <p>{versionName(d)} · {w.delivered?'报告已交付':t.review_delivered?'审阅稿已交付':w.delivery_kind==='review'?'审阅稿':'尚未生成 Word'}</p>
      <div className="check-line"><FileCheck2 size={17}/>内容检查{d.checks.content_passed?'已通过':d.checks.record_missing?'无记录':'尚未通过'}</div>
      <div className="check-line"><FileText size={17}/>Word 回读{w.word_readback?.passed||w.readback?.passed?'通过':'暂无通过记录'}</div>
      <div className="check-line"><Check size={17}/>版面{w.layout_verified?'已逐页确认':layout?'已渲染，待逐页核验':'尚未核验'}</div>
      {w.delivery_kind&&<a className="button primary" href={download} download><ArrowDownToLine size={15}/>下载{w.delivered?'报告':'审阅稿'} Word</a>}
      {w.delivery_kind!=='review'&&w.layout_verified&&<p>{w.final_acceptance?'最终版面验收已通过':'版面检查已登记'}</p>}
      {t.readonly?<p className="notice">这是历史档案，不能重新导出、渲染或提交人工确认。</p>:<>
        {w.delivery_kind==='review'&&<p className="notice">版面核验不会改变审阅结论。正式交付仍需通过科研内容检查。</p>}
        {canVerify&&w.delivery_kind&&!layout&&<button disabled={!!busy} onClick={()=>void run('layout/render')}>{busy?'正在本机渲染…':'渲染版面 PDF'}</button>}
        {!w.delivery_kind&&!active.has(t.status)&&<button disabled={!!busy} onClick={()=>void run('export')}>导出当前稿件</button>}
        {layout&&<>
          <a href={pdf} className="button" target="_blank" rel="noreferrer">完整 PDF · {layout.pages} 页<ExternalLink size={13}/></a>
          {canVerify&&<>
            <p>打开每一页检查正文、分页、图表和引文，再标记已核验的页次。</p>
            <div className="page-checks">{Array.from({length:layout.pages as number},(_,i)=>i+1).map(n=>
              <div key={n}><label><input type="checkbox" checked={checked.includes(n)} onChange={e=>mark(e.target.checked?[...checked,n]:checked.filter(x=>x!==n))}/>已检查第 {n} 页</label>
                <a href={pdf+'#page='+n} target="_blank" rel="noreferrer" aria-label={'打开第 '+n+' 页'}><ExternalLink size={14}/></a></div>)}</div>
            <button className="primary" disabled={!!busy||!checked.length||checked.length!==layout.pages} onClick={()=>void run('layout/confirm')}>提交版面确认 · {checked.length}/{layout.pages}</button>
          </>}
        </>}
      </>}
      {error&&<p className="problem" role="alert">{error}</p>}
    </div>
  </Modal>;
}

// 汇报与日常版本对照共用同一套差异标记，保持复制出的两段正文完整。
export function BeforeAfter({before,after}:{before?:string;after?:string}){
  const {left,right}=textDiff(before??'',after??'');
  return <div className="diff-columns"><div><b>修改前</b><p>{before?left.map((r,i)=>r.changed?<del key={i}>{r.text}</del>:r.text):'无原段落'}</p></div>
    <div><b>修改后</b><p>{after?right.map((r,i)=>r.changed?<ins key={i}>{r.text}</ins>:r.text):'该段已删除'}</p></div></div>;
}

// 历史稿只从正文登记事件取回，任何未合并的检查点草稿均在独立页签显示。
export function Versions({close,initial=false}:{close:()=>void;initial?:boolean}){
  const {detail:d,openVersion,root}=useDesk();
  const [draft,show]=useState(initial);
  const latest=d.history.at(-1)?.revision;
  const [base,setBase]=useState<number|undefined>(d.historical?d.report_revision??undefined:d.history.at(-2)?.revision);
  const checkpoint=useData(!d.historical?root+'/drafts':undefined,d.last_event?.id);
  const left=useData(base?root+'/report?version='+base:undefined);
  const right=useData(d.historical&&latest?root+'/report?version='+latest:undefined);
  const current=d.historical?right.data?.report:d.report;
  const diffs=left.data?.report&&current?compareReports(left.data.report,current):[];
  const data=checkpoint.data;
  function choose(v?:number){close();openVersion(v);}
  return <Modal title="版本与修订对照" close={close} wide>
    <div className="modal-body">
      <div className="switcher">
        <button className={!draft?'chosen':''} onClick={()=>show(false)}>已登记版本 · {d.history.length}</button>
        {!d.historical&&<button className={draft?'chosen':''} onClick={()=>show(true)}>检查点草稿{data?.chapters.length?' · '+data.chapters.length+' 章':''}</button>}
      </div>
      {draft?<>{!data?<Wait error={checkpoint.error} retry={checkpoint.retry}/>:!data.chapters.length?
        <Blank title={data.unavailable?'草稿格式暂时无法读取':'当前没有未合并的章节草稿'}/>:<>
          <p className="notice">检查点保存了 {data.chapters.length} 章草稿，{data.changes.length} 段文字发生变化。草稿尚未合并，不能沿用登记稿的审阅判断。</p>
          {data.changes.map((c:Row,i:number)=><details key={i} className="diff-item">
            <summary>{d.summary.chapters.find((ch:Row)=>ch.chapter_id===c.chapter_id)?.title??c.chapter_id} · {c.paragraph_id}</summary>
            <BeforeAfter before={c.before} after={c.after}/></details>)}
        </>}</>:<>
        {[...d.history].reverse().map(v=><div className="version" key={v.revision}>
          <History size={16}/><b>{v.label} {v.revision===latest?' · 当前稿':''}</b><time>{time(v.time,true)}</time>
          <button disabled={v.revision===d.report_revision} onClick={()=>choose(v.revision===latest?undefined:v.revision)}>
            {v.revision===d.report_revision?'正在阅读':'查看此版'}</button>
        </div>)}
        {base?<><div className="version-compare"><select aria-label="选择对比的旧稿" value={base} onChange={e=>setBase(Number(e.target.value))}>
          {d.history.slice(0,-1).map(v=><option key={v.revision} value={v.revision}>{v.label}</option>)}</select> 对比当前稿 · {diffs.length} 段发生变化</div>
          {(!left.data||!current)&&<Wait error={left.error||right.error}/>}
          {diffs.map(({id,x,y,changes})=><details key={id} className="diff-item"><summary>{y?.chapter||x?.chapter} · 第 {y?.index??x?.index} 段 · {changes.join('、')}</summary>
            <BeforeAfter before={x?.content.text} after={y?.content.text}/>
            {changes.includes('引文')&&<div className="diff-columns">{[x,y].map((item,i)=><div key={i}>{item?.content.citations.map((c:Row,k:number)=>
              <p key={k}>{c.text} <small>{c.evidence_ids.map((eid:string)=>{
                const loc=i?d.locations[eid]??right.data?.locations[eid]:left.data?.locations[eid];
                return loc?loc.source_name+' · '+loc.location:'原引文已不可用';
              }).join('，')}</small></p>)}</div>)}</div>}
          </details>)}</>:<p className="muted">只有一版正式登记的正文。产生后续修订时，可在这里逐段对照。</p>}
      </>}
    </div>
  </Modal>;
}

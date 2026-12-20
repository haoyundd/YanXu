import {useState} from 'react';
import {ArrowRight, BookOpen, Calculator, ChevronLeft, ChevronRight, Eye, EyeOff, FileSearch, GitFork, ListTree, Network, RotateCcw, Search} from 'lucide-react';
import {Blank, Modal, relations, shortName, verdicts} from './ui';
import type {Row} from './ui';
import {dependency, findClaims, simulate} from './briefing';
import type {Judgment, SectionProps} from './briefing';
import {ClaimDirectory, MarkClaim, useHighlights} from './ClaimDirectory';

const filters=[['all','全部'],['contradicted','存在反证'],['uncertain','待核实'],['qualified','有限定'],['supported','原文支持'],['numeric','数值检查']];
const statusName:Record<string,string>={pass:'通过',fail:'未通过',undetermined:'无法判定'};

// 面向讲解者解释规则结果，原始回执仍可按需展开。
function NumberReason({item:n}:{item:Row}){
  const reasons:Record<string,string>={
    input_count:'登记的输入数量不符合复算要求，无法据此判断原文数字是否正确。',
    numeric_binding_missing:'这项数字没有登记可供程序复核的原文位置。',
    numeric_binding_invalid:'登记的原文位置不能唯一对应这项数值与单位。',
    scope_incomplete:'缺少必要的统计口径，暂时无法可靠比较。'
  };
  if(!reasons[n.code])return <p className="number-reason">{n.message}</p>;
  return <><p className="number-reason">{reasons[n.code]}</p>
    {n.message&&<details><summary>原始检查记录</summary>{n.message}</details>}</>;
}

// 数值复算与语义审阅分开显示。保留具体失败原因，登记不全不等于原文里的数值错误。
function Numbers({claim,index,choose,close}:{claim:Judgment;index:SectionProps['index'];choose:(c:Judgment)=>void;close:()=>void}){
  const [mode,select]=useState(claim.numbers.length?'here':'all');
  const rows=index.claims.flatMap(c=>c.numbers.map(n=>({c,n})));
  const scopes=[['here','当前句'],['all','全部'],['fail','未通过'],['undetermined','无法判定'],['pass','通过']];
  const match=(key:string)=>rows.filter(({c,n})=>key==='here'?claim.id===c.id:key==='all'||n.status===key);
  const value=(n:Row,k:string)=>n[k]!=null?String(n[k])+(n.result_unit??''):'未登记';
  return <Modal title="数值检查" close={close} wide>
    <div className="modal-body brief-numbers">
      <p>这里核对数字定位、单位和复算。判断原文能否支持整句，还要结合语境和审阅理由。</p>
      <div className="brief-segments">{scopes.map(([key,label])=><button key={key} disabled={!match(key).length}
        aria-pressed={key===mode} onClick={()=>select(key)}>{label} {match(key).length}</button>)}</div>
      <div className="number-list" key={mode}>{match(mode).map(({c,n},i)=><article key={i}>
        <div className="brief-tools"><span className={'brief-tag '+n.status}>{statusName[n.status]??n.status}</span>
          <b>{c.paragraph.title} · 第 {c.paragraph.number} 段</b>
          <button onClick={()=>{choose(c);close();}}>核对这句<ArrowRight size={14}/></button></div>
        <p>{c.text}</p>
        {(n.reported_value!=null||n.computed_value!=null)&&<div className={'numeric-pair '+n.status}>
          <span>正文值 <b>{value(n,'reported_value')}</b></span>
          <span>复算值 <b>{value(n,'computed_value')}</b></span>
        </div>}
        <NumberReason item={n}/>
      </article>)}</div>
    </div>
  </Modal>;
}

// 审阅原句与证据摘录保持原样，可暂时隐藏关系和判断，再逐项揭示。
function Comparison({item,hidden,toggle,open,step,d,go,marks}:SectionProps&{
  item:Judgment;hidden:boolean;toggle:()=>void;marks:ReturnType<typeof useHighlights>
}){
  const [page,turn]=useState(0);
  const refs=item.evidence.slice(page*2,page*2+2);
  const p=item.paragraph;
  return <div className="claim-comparison">
    <article className="brief-panel claim-paper">
      <div className="brief-caption">
        <h2>{item.literal?'报告原句':'审阅主张'}</h2><b>{p.title} · 第 {p.number} 段</b>
        <div className="brief-tools">
          <MarkClaim id={item.id} marks={marks}/>
          <button onClick={()=>go({id:d.task.id,page:'report',anchor:p.id})}><BookOpen size={15}/>定位报告</button>
          <button onClick={()=>step('graph',item.id)}><GitFork size={15}/>证据图</button>
          <button onClick={()=>step('impact',item.id)}><Network size={15}/>影响分析</button>
        </div>
      </div>
      <blockquote>{item.text}</blockquote>
    </article>
    {item.evidence.length>2&&<div className="brief-tools pair-nav">
      <span>第 {1+page*2}–{page*2+refs.length} 处 · 共 {item.evidence.length} 处审阅依据</span>
      <button onClick={()=>turn(page-1)} disabled={!page}>上一组</button>
      <button onClick={()=>turn(page+1)} disabled={(page+1)*2>=item.evidence.length}>下一组</button>
    </div>}
    <div className="brief-pair">
      {refs.map((ref,i)=><article key={i} className={'brief-panel evidence-paper '+(hidden?'':ref.relation??'')}>
        <div className="brief-caption">
          <h2 title={ref.source_name}>{shortName(ref.source_name)} · {ref.location}</h2>
          {!hidden&&ref.relation&&<span className={'brief-tag '+ref.relation}>{relations[ref.relation]??ref.relation}</span>}
          <button onClick={()=>open(hidden?{...ref,relation:undefined}:ref)}><FileSearch size={15}/>查看原文</button>
        </div>
        <blockquote>{ref.quote||'没有登记逐字摘录，点击查看对应原文。'}</blockquote>
      </article>)}
      {!refs.length&&<p className="notice">这条判断没有登记可回查的证据摘录。</p>}
    </div>
    <article className="brief-panel claim-decision">
      <div>
        <div><h2>独立审阅</h2>{!hidden&&<b className={'brief-tag '+item.verdict}>{verdicts[item.verdict]??item.verdict}</b>}</div>
        {hidden?<p>先核对来源、限定词和数值口径，再查看审阅记录。</p>:<p>{item.reason||'这条审阅没有单独记录理由。'}</p>}
        <button className={hidden?'primary':''} onClick={toggle}>{hidden?<Eye size={16}/>:<EyeOff size={16}/>}{hidden?'显示判断':'隐藏判断'}</button>
      </div>
    </article>
  </div>;
}

function NoClaims({d,go}:SectionProps){
  return <Blank title={d.task.origin==='legacy'?'旧版任务未保留逐句证据关系':'还没有可核查的有效逐句审阅'}>
    <p>这里只展示当前稿中仍然有效的正向审阅。</p>
    <button onClick={()=>go({id:d.task.id,page:d.summary.paragraphs?'report':'overview'})}>查看研究记录</button>
  </Blank>;
}

// 过滤后同步选择第一条命中项，空结果不沿用上一次的结论或引用。
export function CheckClaim(props:SectionProps){
  const {index,step,claim}=props;
  const [query,input]=useState('');
  const [filter,select]=useState('all');
  const [hidden,hide]=useState(false);
  const [numbers,show]=useState(false);
  const [directory,browse]=useState(false);
  const marks=useHighlights(props);
  const list=findClaims(index.claims,filter,query);
  const at=Math.max(0,list.findIndex(c=>claim?.id===c.id));
  const current=list[at];
  function search(key:string,value:string){
    select(key);input(value);
    const matches=findClaims(index.claims,key,value);
    if(matches.length&&!matches.includes(claim!))step('claim',matches[0].id);
  }
  if(!claim)return <NoClaims {...props}/>;
  function choose(c:Judgment){
    input('');select('all');hide(false);browse(false);step('claim',c.id);
  }
  return <>
    <div className="claim-controls">
      <button onClick={()=>browse(true)}><ListTree size={16}/>主张目录</button>
      <select value={filter} aria-label="筛选主张" onChange={e=>search(e.target.value,query)}>
        {filters.map(([key,label])=><option key={key} value={key}>{label} · {findClaims(index.claims,key,'').length} 句</option>)}
      </select>
      <label className="search-bar"><Search size={16}/><input type="search" aria-label="查找主张" placeholder="查原句、出处、数字或审阅理由"
        value={query} onChange={e=>search(filter,e.target.value)}/></label>
      <div className="brief-tools">
        <button aria-label="上一条主张" onClick={()=>step('claim',list[at-1].id)} disabled={!at}><ChevronLeft size={16}/></button>
        <b>{current?at+1:0} / {list.length}</b>
        <button aria-label="下一条主张" onClick={()=>step('claim',list[at+1].id)} disabled={at>=list.length-1}><ChevronRight size={16}/></button>
      </div>
      {index.claims.some(c=>c.numbers.length)&&<button className="soft" onClick={()=>show(true)} disabled={!current}>
        <Calculator size={16}/>数值检查{current?.numbers.length?' · '+current.numbers.length:''}</button>}
    </div>
    {marks.temporary&&<p className="notice">浏览器未能保存标记，本次查看仍可使用。</p>}
    {current?<Comparison key={current.id} {...props} item={current} marks={marks} hidden={hidden} toggle={()=>hide(!hidden)}/>:
      <Blank title="没有匹配的主张"><button onClick={()=>search('all','')}>清除筛选</button></Blank>}
    {numbers&&current&&<Numbers index={index} claim={current} close={()=>show(false)} choose={choose}/>}
    {directory&&<ClaimDirectory index={index} marks={marks} choose={choose} close={()=>browse(false)}/>}
  </>;
}

// 只在浏览器里移除选中块或整份材料的直接关系。正文引用与审阅依赖使用不同统计口径。
export function Impact(props:SectionProps){
  const {claim,index,step,open,d,go}=props;
  const refs=[...new Map((claim?.evidence??[]).filter(e=>dependency(e,index)).map(e=>[e.evidence_id,e])).values()];
  const defaultRef=refs.find(e=>e.relation==='supports')??refs[0];
  const [selected,choose]=useState(defaultRef?.evidence_id);
  const [scope,change]=useState<'passage'|'source'>('passage');
  const [removed,remove]=useState(false);
  const [mode,show]=useState('direct');
  if(!claim)return <NoClaims {...props}/>;
  const focus=refs.find(r=>r.evidence_id===selected)??defaultRef;
  if(!focus)return <Blank title="这条主张没有登记可模拟的直接证据">
    <p>候选、背景和已失效的审阅不计入分析。</p><button onClick={()=>step('claim')}>选择其他主张</button>
  </Blank>;
  const result=simulate(index,focus,scope);
  const title=scope==='passage'?'这处原文':'整份材料';
  const rows=mode==='lost'?result.changes.filter(x=>x.losesAll):result.changes;
  const linked=(role:string)=>result.changes.filter(c=>c.roles.includes(role)).length;
  return <>
    <div className="brief-heading"><div><h1>如果撤下{title}，哪些主张要复核？</h1>
      <p>按当前有效审阅的直接依据估算。按原文块去重，结果不替代复审。</p></div>
      <span className="brief-tag simulate">本地模拟 · 不改原稿</span></div>
    <div className="brief-split impact-layout">
      <article className="brief-panel">
        <div className="brief-caption"><h2>选择依据</h2><div className="brief-segments">
          <button aria-pressed={scope==='passage'} onClick={()=>{change('passage');show('direct');}}>这一处</button>
          <button aria-pressed={scope==='source'} onClick={()=>{change('source');show('direct');}}>整份材料</button>
        </div></div>
        <div className="brief-pad">
          <button className="plain impact-origin" onClick={()=>step('claim',claim.id)}>{claim.paragraph.title} · 第 {claim.paragraph.number} 段<ArrowRight size={14}/></button>
          <div className="dependency-choices">{refs.map(ref=><button key={ref.evidence_id} aria-pressed={ref===focus}
            onClick={()=>{choose(ref.evidence_id);show('direct');}}>
            <span>{shortName(ref.source_name)} · {ref.location}</span>
            <b>{[...new Set(claim.evidence.filter(e=>e.evidence_id===ref.evidence_id&&dependency(e,index)).map(e=>relations[e.relation!]))].join(' / ')}</b>
          </button>)}</div>
          {focus.quote&&<blockquote>{focus.quote}</blockquote>}
          <div className="brief-tools"><button onClick={()=>open(focus)}><FileSearch size={15}/>查看原文</button>
            <button className={removed?'primary':'simulate-toggle'} onClick={()=>{remove(!removed);show('direct');}}>
              {removed?<><RotateCcw size={15}/>恢复依据</>:<>模拟撤下<ArrowRight size={15}/></>}
            </button></div>
        </div>
      </article>
      <article className={'brief-panel impact-results'+(removed?' removed':'')}>
        <div className="brief-caption"><h2>{removed?'模拟撤下后':'当前关联'}</h2><small>{result.changes.length} 条主张 · {result.paragraphs} 段正文</small></div>
        <div className="impact-numbers" aria-live="polite">
          {removed?<><div><b>{result.lost} 条</b>失去全部直接支持</div>
            <div><b>{result.remaining} 条</b>仍有其他支持</div>
            <div><b>{result.other} 条</b>仅涉及反驳或限定</div></>:
            ['supports','contradicts','qualifies'].map(role=><div key={role} title="同一条主张可能涉及多个关系">
              <b>{linked(role)} 条</b>涉及{relations[role]}</div>)}
        </div>
        <div className="brief-segments">
          <button aria-pressed={mode==='direct'} onClick={()=>show('direct')}>审阅依赖 {result.changes.length}</button>
          {removed&&<button aria-pressed={mode==='lost'} onClick={()=>show('lost')}>失去支持 {result.lost}</button>}
          <button aria-pressed={mode==='cited'} onClick={()=>show('cited')}>正文引用 {result.citations.length} 段</button>
        </div>
        <div className="impact-rows" key={scope+selected+mode}>
          {mode==='cited'?<>
            <p>这里只统计段落引文。审阅时额外核查的材料不一定写入了正文。</p>
            {result.citations.map(p=><button key={p.id} onClick={()=>go({id:d.task.id,page:'report',anchor:p.id})}>
              <b>{p.title} · 第 {p.number} 段</b><span>{p.text}</span></button>)}
          </>:<>
            {!rows.length&&<p>没有主张因此失去全部直接支持。</p>}
            {rows.map(({claim:c,before,after,roles,losesAll})=><button key={c.id} onClick={()=>step('claim',c.id)}>
              <div><b>{c.paragraph.title} · 第 {c.paragraph.number} 段</b><small>{roles.map(r=>relations[r]).join(' / ')}</small>
                <strong className={removed&&losesAll?'warning':''}>支持原文 {before}{removed?' → '+after:''} 处</strong></div>
              <span>{c.text}</span>
            </button>)}
          </>}
        </div>
      </article>
    </div>
  </>;
}

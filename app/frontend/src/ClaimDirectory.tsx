import {useMemo, useState} from 'react';
import {ChevronRight, Star} from 'lucide-react';
import {Blank, Modal, remember, remembered, verdicts} from './ui';
import {chapterJudgments, judgmentGroup, judgmentGroups} from './briefing';
import type {BriefIndex, Judgment, SectionProps} from './briefing';

// 只在用户主动标记时落盘。按任务与正文版本隔离，不保存报告摘录、材料名或搜索词。
export function useHighlights({d,index}:SectionProps){
  const key='claims.'+d.task.id+'.'+(d.report_revision??d.revision);
  const [marked,update]=useState(()=>{
    const saved=remembered<unknown>(key,[]);
    const selected=new Set(Array.isArray(saved)?saved:[]);
    return new Set(index.claims.filter(c=>selected.has(c.id)).map(c=>c.id));
  });
  const [temporary,warn]=useState(false);
  function toggle(id:string){
    const next=new Set(marked);
    if(next.has(id))next.delete(id);else next.add(id);
    update(next);
    remember(key,[...next]);
    warn(JSON.stringify(remembered(key,null))!==JSON.stringify([...next]));
  }
  return {marked,toggle,temporary};
}

type Marks=ReturnType<typeof useHighlights>;
export function MarkClaim({id,marks}:{id:string;marks:Marks}){
  const active=marks.marked.has(id);
  return <button className="mark-key" aria-pressed={active} title={active?'取消重点标记':'将这句加到本机重点列表'}
    onClick={()=>marks.toggle(id)}><Star size={15} fill={active?'currentColor':'none'}/>{active?'已标记':'标重点'}</button>;
}

// 章级分布使用互斥计数，选择分组或章节后仍能回到逐字证据与同一条主张。
export function ClaimDirectory({index,marks,choose,close}:{index:BriefIndex;marks:Marks;choose:(c:Judgment)=>void;close:()=>void}){
  const rows=useMemo(()=>chapterJudgments(index),[index]);
  const [section,set]=useState(0);
  const [kind,filter]=useState('all');
  const active=rows[section];
  const groups=judgmentGroups.filter(g=>rows[0].totals[g.id]);
  const list=active.claims.filter(c=>kind==='all'||(kind==='star'?marks.marked.has(c.id):judgmentGroup(c)===kind));
  function change(k:string){
    filter(k);
    if(k==='star')set(0);
  }
  return <Modal title="主张目录" close={close} wide>
    <div className="modal-body claim-directory">
      <div className="brief-segments">
        <button aria-pressed={kind==='all'} onClick={()=>change('all')}>全部 {active.claims.length}</button>
        {groups.map(g=><button key={g.id} aria-pressed={kind===g.id} onClick={()=>change(g.id)}>
          <i className={'judgment-dot '+g.id}/>{g.name} {active.totals[g.id]??0}</button>)}
        <button aria-pressed={kind==='star'} onClick={()=>change('star')}><Star size={15}/>我的重点 {marks.marked.size}</button>
      </div>
      <div className="directory-body">
        <div className="chapter-bars">
          {rows.map((row,i)=><button key={row.id} aria-pressed={section===i} onClick={()=>set(i)}>
            <span><b>{row.title}</b><strong>{row.claims.length} 条</strong></span>
            <span className="judgment-track" title={groups.map(g=>g.name+' '+(row.totals[g.id]??0)).join(' · ')}>
              {groups.map(g=>row.totals[g.id]?<i key={g.id} className={'judgment-dot '+g.id}
                style={{width:100*row.totals[g.id]/row.claims.length+'%'}}/>:null)}
            </span>
          </button>)}
        </div>
        <div className="directory-claims" key={kind+':'+section}>
          {!list.length&&<Blank title={kind==='star'?'这里还没有重点句':'这一章没有对应判断'}>
            {kind==='star'&&<p>点击主张旁的星标，可在这里快速找回。</p>}
            <button onClick={()=>{change('all');set(0);}}>查看全部</button>
          </Blank>}
          {list.map(c=><article key={c.id}>
            <div className="brief-tools"><span className={'brief-tag '+c.verdict}>{verdicts[c.verdict]??c.verdict}</span>
              <b>{c.paragraph.title} · 第 {c.paragraph.number} 段</b>
              <MarkClaim id={c.id} marks={marks}/></div>
            <button className="plain" onClick={()=>choose(c)}><span>{c.text}</span><ChevronRight size={17}/></button>
          </article>)}
        </div>
      </div>
      <small>{marks.temporary?'浏览器未能保存标记，本次查看仍可使用。':'只统计当前正文中有效的逐句审阅。重点标记仅保存在本机浏览器。'}</small>
    </div>
  </Modal>;
}

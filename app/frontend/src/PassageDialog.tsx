import {useEffect, useRef} from 'react';
import {ArrowDownToLine, FileText} from 'lucide-react';
import {Highlight} from './SourceText';
import {Modal, Wait, relations, useData} from './ui';
import type {Row} from './ui';
import {exactSpan} from './briefing';
import type {Passage} from './briefing';

// 在原件中复核审阅标记。保留表格的列名与单元格地址，找不到精确坐标时展示完整块并明确提示。
export function PassageDialog({root,passage:p,close}:{root:string;passage:Passage;close:()=>void}){
  const {data,error,retry}=useData(root+'/evidence/'+encodeURIComponent(p.evidence_id));
  const pane=useRef<HTMLDivElement>(null);
  const block=data?.block;
  const span=block?exactSpan(block.text??'',p):undefined;
  const cells:Row[]=block?.locator?.cells??[];
  const others=[...new Map<string,Row>([...(data?.context?.unit_blocks??[]),...(data?.context?.context_blocks??[])]
    .filter(b=>b.block_id!==p.evidence_id&&b.text).map(b=>[b.block_id,b])).values()];
  useEffect(()=>{
    pane.current?.querySelector('mark')?.scrollIntoView({block:'center'});
  },[block]);
  return <Modal title="原文回查" close={close} wide>
    {!data?<Wait error={error} retry={retry}/>:!block||block.block_id!==p.evidence_id?
      <Wait error="材料定位发生变化，请刷新研究记录" retry={retry}/>:
      <div className="modal-body brief-original">
        <div className="brief-tools"><FileText size={19}/><strong>{data.source.name}</strong>
          <a className="button" download href={root+'/source/'+encodeURIComponent(data.source.source_id)}><ArrowDownToLine size={15}/>下载原件</a></div>
        <div className="brief-tools"><b>{block.location}</b>
          {p.relation&&<span className={'brief-tag '+p.relation}>{relations[p.relation]??p.relation}</span>}
          {span&&<small>高亮处与登记引文逐字一致</small>}</div>
        {p.quote&&!span&&<p className="notice">未能按原坐标匹配引文。请对照下方原文核实。</p>}
        <div className="brief-original-text" ref={pane}>
          {cells.length>0&&<table><tbody>{cells.map((c,i)=><tr key={i}><th>{c.coordinate}</th>
            <td>{c.header}</td><td>{String(c.value??'—')}</td></tr>)}</tbody></table>}
          <p>{block.text?.trim()?<Highlight text={block.text} {...span}/>:'这里未提取到文字，请打开原件核实。'}</p>
          {others.length>0&&<details><summary>查看上下文 · {others.length} 处</summary>
            {others.map(b=><div key={b.block_id}><b>{b.location}</b><p>{b.text}</p></div>)}</details>}
        </div>
      </div>}
  </Modal>;
}

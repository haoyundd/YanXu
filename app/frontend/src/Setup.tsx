import {useRef, useState} from 'react';
import {ArrowLeft, ArrowRight, Check, FileText, FolderOpen, LoaderCircle, UploadCloud, X} from 'lucide-react';
import {apiRoot, remoteDesk, Modal, format, csrfToken, checkSession} from './ui';
import type {Global, Row, Task} from './ui';

const templates=[
  ['科研文献综述','梳理研究问题、方法和主要发现，指出证据边界、分歧与尚待验证的问题。区分原始研究和二次综述。'],
  ['行业调研','按行业现状、技术演进、竞争格局和趋势组织。对照不同材料中的指标口径、统计时期及来源，区分报道与评论。'],
  ['技术路线分析','对比各技术路线的基本假设、关键方法、实测效果和适用条件。保留实验设置和样本规模。'],
  ['多来源事实核查','提取关键陈述，追查每项数字及其单位和原始出处。识别转引与同源材料，列出冲突、缺失依据和待核事项。']
];
const bytes=(n:number)=>n>=1048576?(n/1048576).toFixed(1)+' MB':Math.max(1,Math.round(n/1024))+' KB';

export function Budget({settings}: {settings:Row|null}){
  if(!settings)return <p>正在读取科研预算…</p>;
  return <div className="budget"><b>{settings.model}</b><span>{format(settings.max_calls)} 次调用</span>
    <span>{format(settings.max_tokens)} Token</span><span>{Math.round(settings.max_seconds/60)} 分钟</span>
    <span>{settings.max_revisions} 轮自动修订</span></div>;
}

// 浏览器只上传一次，确认创建后解析原件。正式启动是工作区里的另一个明确操作。
function upload(form:FormData,update:(percentage:number)=>void){
  return new Promise<Task>((resolve,reject)=>{
    const xhr=new XMLHttpRequest();
    xhr.open('POST',apiRoot+'/tasks');
    const token=csrfToken();
    xhr.setRequestHeader('X-Yanxu-CSRF',token);
    xhr.responseType='json';
    xhr.upload.onprogress=e=>{if(e.lengthComputable)update(Math.floor(100*e.loaded/e.total));};
    xhr.onload=()=>{
      if(token!==csrfToken()){reject(new Error('账号已切换'));return;}
      checkSession(xhr.status);
      if(xhr.status>=200&&xhr.status<300)resolve(xhr.response);
      else reject(new Error(xhr.response?.detail||'解析失败，请检查文件类型和可读内容'));
    };
    xhr.onerror=()=>reject(new Error('连接中断，请先在工作台确认是否创建成功'));
    xhr.send(form);
  });
}

export function GoalFields({goal,set,templatesVisible=false}:{goal:Row;set:(g:Row)=>void;templatesVisible?:boolean}){
  return <div className="goal-fields">
    <label className="field">研究主题<input maxLength={200} required value={goal.title} onChange={e=>set({...goal,title:e.target.value})} placeholder="例如 生成式人工智能的产业化与成本边界"/></label>
    {templatesVisible&&<div className="template-bar"><span>填入写作模板</span>{templates.map(([name,t])=>
      <button key={name} className={goal.instructions===t?'selected':''} type="button" onClick={()=>set({...goal,instructions:t})}>{name}</button>)}</div>}
    <label className="field">研究要求与关注重点<textarea maxLength={16000} rows={5} placeholder="研究哪些问题，需要核实哪些数字，哪些材料必须使用？" value={goal.instructions} onChange={e=>set({...goal,instructions:e.target.value})}/></label>
    <label className="field number">目标篇幅（正文汉字）<input type="number" min={100} max={100000} required value={goal.min_chars}
      onChange={e=>set({...goal,min_chars:e.target.value})}/><small>100 至 100,000 个汉字，不计标题、数字和标点。</small></label>
  </div>;
}

export function CreateResearch({go,settings,refresh,close}:Global&{close:()=>void}){
  const pick=useRef<HTMLInputElement>(null);
  const [files,setFiles]=useState<File[]>([]);
  const [requirement,mark]=useState('');
  const [step,move]=useState(0);
  const [drag,dragging]=useState(false);
  const [busy,progress]=useState<number|null>(null);
  const [error,fail]=useState('');
  const [goal,set]=useState<Row>({title:'',instructions:'',min_chars:10000});
  const [cap,setCap]=useState<string>();
  const available=settings?.available??0;
  const budget=cap??String(Math.min(available,settings?.max_tokens??3000000));
  const total=files.reduce((a,b)=>a+b.size,0);
  const problem=files.length>30?'最多上传 30 份材料':total>80*1048576?'总大小超过 80 MB':
    !files.length?'':files.length===1&&requirement?'请另加一份参考材料，任务要求不能作为事实证据':'';

  function add(list:FileList|null){
    if(!list)return;
    const next=[...files],errors:string[]=[];
    for(const file of Array.from(list)){
      const issue=!/\.(docx|pdf|xlsx)$/i.test(file.name)?'格式不支持':file.size===0?'文件为空':
        file.size>60*1048576?'超过 60 MB':next.some(f=>f.name.toLowerCase()===file.name.toLowerCase())?'文件名重复':'';
      if(issue)errors.push(file.name+' · '+issue);else next.push(file);
    }
    setFiles(next);fail(errors.join('，'));
    if(pick.current)pick.current.value='';
  }
  async function next(){
    fail('');
    if(step===1&&!goal.title.trim()){fail('请填写研究主题');return;}
    if(step<2){move(s=>s+1);return;}
    const form=new FormData();
    for(const [key,value] of Object.entries(goal))form.set(key,String(value));
    form.set('requirements_file',requirement);
    form.set('max_tokens',budget);
    files.forEach(f=>form.append('files',f));
    progress(0);
    try{
      const task=await upload(form,progress);
      refresh();close();go({id:task.id});
    }catch(err){fail((err as Error).message);progress(null);refresh();}
  }
  return <Modal title="新建研究" close={close} wide locked={busy!==null}>
    <form onSubmit={e=>{e.preventDefault();if(busy===null)void next();}}>
      <div className="steps">{['上传材料','明确目标','确认研究'].map((name,i)=><span className={i<=step?'done':''} key={name}><i>{i<step?<Check size={14}/>:i+1}</i>{name}</span>)}</div>
      <div className="modal-body">
        {step===0&&<>
          <input type="file" hidden ref={pick} accept=".pdf,.docx,.xlsx" multiple onChange={e=>add(e.target.files)}/>
          <button type="button" className={'dropzone'+(drag?' dragging':'')} onClick={()=>pick.current?.click()} onDragOver={e=>{e.preventDefault();dragging(true);}}
            onDragLeave={()=>dragging(false)} onDrop={e=>{e.preventDefault();dragging(false);add(e.dataTransfer.files);}}>
            <UploadCloud size={28}/><b>拖放材料到这里，或点击选择</b><span>PDF、DOCX、XLSX · 单份 60 MB 内，总计 80 MB 内</span></button>
          <div className="file-caption"><b>已选 {files.length} 份 {total>0?' · '+bytes(total):''}</b><small>可指定一份任务要求文件</small></div>
          {files.map(f=><div key={f.name} className="upload-row"><FileText size={17}/><div><b>{f.name}</b><small>{bytes(f.size)} · {f.name.split('.').at(-1)?.toUpperCase()}</small></div>
            <label><input type="checkbox" checked={requirement===f.name} onChange={e=>mark(e.target.checked?f.name:'')}/>任务要求</label>
            <button className="icon" type="button" aria-label={'移除'+f.name} onClick={()=>{setFiles(list=>list.filter(row=>row!==f));if(requirement===f.name)mark('');fail('');}}><X size={15}/></button></div>)}
          <p className="muted">创建后可预览解析的原文。任务要求只用于限定研究范围。</p>
        </>}
        {step===1&&<GoalFields goal={goal} set={set} templatesVisible/>}
        {step===2&&<div className="review-form">
          <h3>{goal.title}</h3><p>{goal.instructions||'按提供的参考材料撰写有证据的综述。'}</p>
          <div className="summary-line">{files.length-(requirement?1:0)} 份参考材料 · 至少 {format(Number(goal.min_chars))} 个正文汉字</div>
          <details><summary>核对材料清单</summary>{files.map(f=><p key={f.name}>{f.name}{requirement===f.name?'（任务要求）':''}</p>)}</details>
          <label className="field">单项研究预算（Token）
            <input aria-label="单项研究预算" required type="number" min={1} max={available} step={1} value={budget} onChange={e=>setCap(e.target.value)}/>
            <small>个人可用 {format(available)} Token。创建时不扣费，实际调用按用量结算。</small>
          </label>
          {!available&&<p className="problem">当前没有可用额度，请联系管理员追加。</p>}
          <Budget settings={settings&&{...settings,max_tokens:Number(budget)}}/>
          <p>研究规划 → 取证 → 写作 → 独立审阅 → 修订与交付</p>
          <div className="notice">这一步只创建任务并在{remoteDesk?'服务器':'本机'}解析原件。可先浏览材料、询问研序助手，再确认启动研究。</div>
        </div>}
        {(error||problem)&&<p role="alert" className="problem">{error||problem}</p>}
        {busy!==null&&<div role="status"><progress max={100} value={busy}/>{busy===100?'上传完成，正在解析…':'上传中 '+busy+'%'}</div>}
      </div>
      <footer className="actions"><button type="button" disabled={busy!==null} onClick={()=>{if(step){move(n=>n-1);fail('');}else close();}}>{step?<><ArrowLeft size={15}/>上一步</>:'取消'}</button>
        <button type="submit" className="primary" disabled={!files.length||!!problem||busy!==null||(step===2&&!available)}>{busy!==null?<LoaderCircle className="spin" size={15}/>:step===2?<FolderOpen size={15}/>:null}
          {step===2?'创建并解析':'下一步'}{step<2&&<ArrowRight size={16}/>}</button></footer>
    </form>
  </Modal>;
}

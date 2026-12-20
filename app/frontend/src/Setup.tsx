import {useEffect, useRef, useState} from 'react';
import {ArrowLeft, ArrowRight, Check, CircleHelp, FileText, FolderOpen, KeyRound, LoaderCircle, Settings2, UploadCloud, X} from 'lucide-react';
import {Confirm, Modal, Panel, api, format, send} from './ui';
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
    xhr.open('POST','/api/tasks');
    xhr.responseType='json';
    xhr.upload.onprogress=e=>{if(e.lengthComputable)update(Math.floor(100*e.loaded/e.total));};
    xhr.onload=()=>xhr.status>=200&&xhr.status<300?resolve(xhr.response):
      reject(new Error(xhr.response?.detail||'解析失败，请检查文件类型和可读内容'));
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
          <h4>正式研究预算</h4><Budget settings={settings}/>
          <p>研究规划 → 取证 → 写作 → 独立审阅 → 修订与交付</p>
          <div className="notice">这一步只创建任务并在本机解析原件。可先浏览材料、询问研序助手，再确认启动研究。</div>
        </div>}
        {(error||problem)&&<p role="alert" className="problem">{error||problem}</p>}
        {busy!==null&&<div role="status"><progress max={100} value={busy}/>{busy===100?'上传完成，正在解析…':'上传中 '+busy+'%'}</div>}
      </div>
      <footer className="actions"><button type="button" disabled={busy!==null} onClick={()=>{if(step){move(n=>n-1);fail('');}else close();}}>{step?<><ArrowLeft size={15}/>上一步</>:'取消'}</button>
        <button type="submit" className="primary" disabled={!files.length||!!problem||busy!==null}>{busy!==null?<LoaderCircle className="spin" size={15}/>:step===2?<FolderOpen size={15}/>:null}
          {step===2?'创建并解析':'下一步'}{step<2&&<ArrowRight size={16}/>}</button></footer>
    </form>
  </Modal>;
}

const fields=[
  {name:'max_calls',label:'最大模型调用次数',max:2000},{name:'max_tokens',label:'累计 Token 预算',max:100000000},
  {name:'max_seconds',label:'最大运行时间（秒）',max:86400},{name:'max_revisions',label:'最大自动修订轮次',max:20}
];

// 设置只发送白名单字段，密码框在请求结束时清空，连接测试必须由用户显式发起。
export function Preferences({settings,refresh,notify}:Global){
  const [form,set]=useState<Row>({});
  const [busy,setBusy]=useState('');
  const [test,confirm]=useState(false);
  const [error,fail]=useState('');
  const secret=useRef<HTMLInputElement>(null);
  useEffect(()=>{if(settings)set(settings);},[settings]);
  async function run(check:boolean){
    setBusy(check?'test':'save');fail('');confirm(false);
    try{
      if(check){
        const response=await api('/api/settings/test',send('POST'));
        notify(response.message||'模型连接成功');
      }else{
        const body:Row={model:form.model};
        fields.forEach(f=>body[f.name]=Number(form[f.name]));
        const key=secret.current?.value.trim();
        if(key)body.api_key=key;
        await api('/api/settings',send('PUT',body));refresh();notify('设置已保存到本机');
      }
    }catch(e){fail((e as Error).message);}
    finally{if(secret.current)secret.current.value='';setBusy('');}
  }
  return <div className="scroll"><div className="page-width preferences">
    <div className="page-title"><div><h1>模型设置</h1><p>在本机管理 DeepSeek 连接与研究预算。</p></div></div>
    <form onSubmit={e=>{e.preventDefault();void run(false);}}>
      <Panel title="模型连接" icon={<KeyRound size={17}/>} extra={<span className="tag">{settings?.configured?'已配置':'待配置'}</span>}>
        <label className="field">API Key<input ref={secret} type="password" autoComplete="new-password" placeholder={settings?.configured?'留空保留本机密钥':'输入 DeepSeek API Key'}/>
          <small>在 Windows 当前用户下加密保存，浏览器不保存凭据。</small></label>
        <label className="field">科研与问答模型<select value={form.model??'deepseek-flash'} onChange={e=>set({...form,model:e.target.value})}>
          {['deepseek-flash','deepseek-v4-pro','deepseek-chat','deepseek-reasoner'].map(name=><option key={name}>{name}</option>)}</select></label>
      </Panel>
      <Panel title="科研运行预算" icon={<Settings2 size={17}/>}>
        <div className="grid2">{fields.map(f=><label key={f.name} className="field">{f.label}<input type="number" min={1} max={f.max} required value={form[f.name]??''}
          onChange={e=>set({...form,[f.name]:e.target.value})}/></label>)}</div>
        <p className="muted">新任务使用当前预算。已有任务保留累计用量，明确重试时按保存的上限继续。</p>
      </Panel>
      <p className="notice"><CircleHelp size={17}/>研序助手默认在本机查证。只有本轮明确选择模型解读才发送必要片段，对话用量单独统计。</p>
      {error&&<p role="alert" className="problem">{error}</p>}
      <div className="actions"><button type="button" disabled={!!busy||!settings?.configured} onClick={()=>confirm(true)}>测试已保存连接</button>
        <button className="primary" disabled={!settings||!!busy}><Check size={16}/>保存设置</button></div>
    </form>
    {test&&<Confirm title="测试 DeepSeek 连接" text="将使用本机密钥向 DeepSeek 发送一次测试请求，可能产生少量费用。不会发送研究材料。" action="发送测试请求" close={()=>confirm(false)} submit={()=>void run(true)}/>}
  </div></div>;
}

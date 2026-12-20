import {Fragment, useEffect, useLayoutEffect, useRef, useState} from 'react';
import {ArrowDown, ArrowRight, ArrowUp, BookOpen, Check, ChevronDown, Clock3, Copy, GitFork, History, Library, LoaderCircle, MessageCirclePlus, PencilLine, ShieldCheck, Square, Trash2, X} from 'lucide-react';
import {Confirm, Mark, Wait, active, api, excerpt, format, locate, relations, send, time, useDesk, versionName, transfer, refreshQuota} from './ui';
import type {Row, Target} from './ui';

// 只渲染文字、加粗、代码、列表与表格。模型输出始终作为 React 文本，不执行 HTML 或外部链接。
function Inline({text}:{text:string}){
  return <>{text.split(/(\*\*[^*]+\*\*|`[^`]+`)/g).map((v,i)=>
    v.startsWith('**')?<b key={i}>{v.slice(2,-2)}</b>:v.startsWith('`')?<code key={i}>{v.slice(1,-1)}</code>:<Fragment key={i}>{v}</Fragment>)}</>;
}

function Markdown({text}:{text:string}){
  const lines=text.split('\n');
  const nodes=[];
  const cells=(s:string)=>s.trim().replace(/^\||\|$/g,'').split('|').map(x=>x.trim());
  for(let i=0;i<lines.length;i++){
    const line=lines[i].trim();
    if(!line)continue;
    if(line.includes('|')&&/^\s*\|?\s*:?-{3,}/.test(lines[i+1]??'')){
      const head=cells(line),rows=[];
      i++;
      while(lines[i+1]?.includes('|'))rows.push(cells(lines[++i]));
      nodes.push(<div className="chat-table" key={i}><table><thead><tr>{head.map((h,k)=><th key={k}>{h}</th>)}</tr></thead>
        <tbody>{rows.map((row,j)=><tr key={j}>{row.map((c,k)=><td key={k}><Inline text={c}/></td>)}</tr>)}</tbody></table></div>);
    }else if(/^[-*] /.test(line)){
      const items=[line.slice(2)];
      while(/^[-*] /.test(lines[i+1]?.trim()??''))items.push(lines[++i].trim().slice(2));
      nodes.push(<ul key={i}>{items.map((s,j)=><li key={j}><Inline text={s}/></li>)}</ul>);
    }else if(/^#+ /.test(line))nodes.push(<h4 key={i}><Inline text={line.replace(/^#+ /,'')}/></h4>);
    else nodes.push(<p key={i}><Inline text={line}/></p>);
  }
  return <div className="markdown">{nodes}</div>;
}

async function copyText(text:string,notify:(s:string)=>void){
  try{await navigator.clipboard.writeText(text);notify('已复制');}
  catch{notify('浏览器未允许剪贴板访问，请选中文字手动复制');}
}

// 确认只提交这一次已绑定任务与正文版本的建议。服务端回执是“已提交”的唯一依据。
function Proposal({value:p,requestId}:{value:Row;requestId:string}){
  const {detail:d,act,notify,words,busy,source,jump,taskApi}=useDesk();
  const [content,set]=useState(p.instructions);
  const [hidden,cancel]=useState(!!p.dismissed);
  const [dismissing,wait]=useState(false);
  const [receipt,submitted]=useState<Row|undefined>(p.receipt);
  const [error,fail]=useState('');
  const stale=p.task_id!==d.task.id||p.expected_report_revision!==d.report_revision||d.historical;
  if(receipt)return <div className="receipt"><Check size={14}/>修订已提交 · {receipt.run_id.slice(0,8)}
    <button className="plain text-link" onClick={()=>jump('events')}>查看运行<ArrowRight size={13}/></button></div>;
  if(hidden)return <small>建议已取消，未提交修订。</small>;
  async function dismiss(){
    wait(true);
    try{
      const result=await api(taskApi+'/chat/'+requestId+'/dismiss',send('POST'));
      if(result.receipt)submitted(result.receipt);
      else cancel(true);
    }catch(e){fail((e as Error).message);}
    finally{wait(false);}
  }
  async function commit(){
    if(stale||!p.can_submit)return;
    fail('');
    try{
      const result=await act('revise',{instructions:content,proposal_id:p.proposal_id,expected_report_revision:p.expected_report_revision,
        chapter_id:p.chapter_id,paragraph_id:p.paragraph_id,evidence_ids:p.evidence_ids});
      if(!result.run_id||result.proposal_id!==p.proposal_id)throw new Error('缺少入队回执，请刷新后查看运行记录');
      submitted(result);notify(result.duplicate?'已找回原修订回执':'修订已加入执行队列');
    }catch(e){fail((e as Error).message);}
  }
  return <section className="proposal">
    <h4><PencilLine size={14}/>修订建议 · {p.scope_label}</h4>
    <textarea rows={5} aria-label="编辑修订建议" maxLength={12000} value={content} onChange={e=>set(e.target.value)}/>
    {p.evidence_ids.map((id:string)=><button className="plain text-link" key={id} onClick={()=>source(id)} disabled={stale}>{words(id)}</button>)}
    <p>{p.impact}</p>
    {stale?<p className="problem">原建议对应其他版本。请回到当前稿重新核对。</p>:p.can_submit?
      <p>确认会启动科研模型，按本任务累计预算执行并可能产生费用。</p>:<p>只读回放可复制建议。</p>}
    {error&&<p role="alert" className="problem">{error}</p>}
    <div className="actions compact"><button className="icon" title="复制建议" aria-label="复制建议" onClick={()=>void copyText(content,notify)}><Copy size={14}/></button>
      <button disabled={!!busy||dismissing} onClick={()=>void dismiss()}>取消建议</button>
      {p.can_submit&&!stale&&<button className="primary" disabled={!!busy||dismissing||!content.trim()||active.has(d.task.status)} onClick={()=>void commit()}>确认提交修订</button>}
    </div>
  </section>;
}

function Answer({message:m}:{message:Row}){
  const {detail:d,notify,source,graph,review,jump,select,openVersion}=useDesk();
  const stale=m.report_revision!==d.report_revision;
  const sel:Target=m.selection??{};
  const pending=m.status==='streaming';
  const statuses:Record<string,string>={stopped:'已停止',interrupted:'服务中断，回答未完成',failed:'生成失败'};
  const node=sel.graph_node_id||sel.claim_id|| (sel.paragraph_id?'paragraph:'+sel.paragraph_id:m.citations?.[0]?.evidence_id);
  return <div className="answer">
    <div className="answer-name"><Mark size={21}/><b>研序</b><small>{m.mode==='model'?'模型解读':'本地查证'}</small>
      {m.tokens!=null&&<small>{format(m.tokens)} Token</small>}
      {m.text&&<button className="icon" title="复制回答" aria-label="复制回答" onClick={()=>void copyText(m.text,notify)}><Copy size={13}/></button>}
    </div>
    {stale&&<div className="past-answer">对应{m.report_revision?versionName(d,m.report_revision):'正文登记前的研究'}
      {m.report_revision&&<button className="plain text-link" onClick={()=>openVersion(m.report_revision,sel.paragraph_id)}>打开对应稿</button>}</div>}
    <Markdown text={m.text}/>
    {pending&&<span className="generating"><LoaderCircle className="spin" size={13}/>正在{m.mode==='model'?'解读原文':'查证'}…</span>}
    {statuses[m.status]&&<p className="problem">{statuses[m.status]}{m.error?' · '+m.error:''}</p>}
    {!!m.citations?.length&&<div className="chat-cards">
      {m.citations.map((c:Row,i:number)=><button disabled={stale} key={c.evidence_id} className="chat-card" onClick={()=>{
        select({...sel,graph_node_id:undefined,evidence_ids:[c.evidence_id]});source(c.evidence_id,{start:c.start,end:c.end,role:c.relation});
      }}>
        <span className="source-no">{i+1}</span><div><b>{c.name}</b><small>{c.location} · {relations[c.relation]||c.relation}</small>
        {c.headers?.length>0&&<span>{excerpt(c.headers[0],70)}</span>}<span>{excerpt(c.excerpt,74)}</span></div>
      </button>)}
    </div>}
    {!stale&&!pending&&!!node&&<div className="actions compact related">
      {sel.paragraph_id&&<button className="plain" onClick={()=>{select(sel);jump('report',{anchor:sel.paragraph_id});}}><BookOpen size={13}/>原句</button>}
      {sel.paragraph_id&&<button className="plain" onClick={()=>review(sel)}><ShieldCheck size={13}/>判断</button>}
      {!d.historical&&d.task.origin!=='legacy'&&<button className="plain" onClick={()=>graph(node,sel)}><GitFork size={13}/>证据图</button>}
    </div>}
    {m.proposal&&<Proposal value={m.proposal} requestId={m.serverId??m.request_id}/>}
  </div>;
}

const selected=(s:Target)=>!!(s.chapter_id||s.paragraph_id||s.claim_id||s.evidence_ids?.length||s.graph_node_id);

// 一条连接只负责当前提问。增量解码可跨 UTF-8 字符和任意网络分块，done 才是持久化完成回执。
async function readStream(response:Response,consume:(row:Row)=>void){
  if(!response.ok||!response.body){
    const data=await response.json().catch(()=>({}));
    throw new Error(data.detail||'无法连接研序助手');
  }
  const reader=response.body.getReader(),decoder=new TextDecoder();
  let buffer='',complete=false;
  try{
    while(true){
      const {value,done}=await reader.read();
      buffer+=decoder.decode(value,{stream:!done});
      const lines=buffer.split('\n');buffer=lines.pop()??'';
      for(const line of lines){
        if(!line.trim())continue;
        const event=JSON.parse(line);consume(event);if(event.type==='done')complete=true;
      }
      if(done)break;
    }
    if(!complete)throw new Error('回答已中断，重新打开会话可查看状态。');
  }finally{reader.releaseLock();}
}

export function Chat(){
  const {detail:d,taskApi,chatDraft:incoming,current,select,pane,page,words}=useDesk();
  const root=taskApi+'/conversations';
  const [sessions,list]=useState<Row[]>([]);
  const [cid,choose]=useState('');
  const [messages,setMessages]=useState<Row[]>([]);
  const [history,show]=useState(false);
  const [more,hasMore]=useState(false);
  const [usage,count]=useState<Row>();
  const [request,generate]=useState('');
  const [loading,wait]=useState(true);
  const [error,fail]=useState('');
  const [clearing,confirm]=useState(false);
  const [draft,write]=useState('');
  const [model,authorize]=useState(false);
  const [available,enable]=useState(false);
  const [newer,unread]=useState(false);
  const flow=useRef<HTMLDivElement>(null);
  const input=useRef<HTMLTextAreaElement>(null);
  const stick=useRef(true);
  const running=useRef<AbortController|null>(null);
  const selectionChanged=useRef(false);
  const pending=!!request;
  const bound=selected(current);
  const greeting=d.task.status==='ready'?'先了解材料，再确定研究方向':'从报告里找依据';
  const prompts=bound?['这句话为什么需要核对？','这个数字是怎么复算的？','请提出修改建议']:
    d.task.status==='ready'?['有哪些参考材料？','帮我明确研究要求','研究启动了吗？']:
    ['解释当前进度','总结研究发现','报告有哪些问题？','材料之间有哪些分歧？'];
  const nodeLabel=current.graph_node_id?locate(d,current):'';
  const options=nodeLabel?[current.graph_node_id?.startsWith('finding:')?'这条研究发现有哪些依据？':
    current.graph_node_id?.startsWith('audit:')?'解释这条审阅记录':'概述这份材料','解释当前进度']:
    bound&&!current.paragraph_id&&current.evidence_ids?.length?
      current.evidence_ids.length>1?['这两份材料能否视为独立依据？','统计口径是否一致？']:['解释这段原文']:prompts;

  async function getList(signal?:AbortSignal){
    const res=await api(root,{signal});
    if(!signal?.aborted){list(res.conversations);count(res.usage);enable(res.model_available);}
    return res.conversations as Row[];
  }
  async function load(id:string,signal?:AbortSignal){
    wait(true);fail('');show(false);choose(id);authorize(false);hasMore(false);setMessages([]);
    stick.current=true;
    try{
      if(id){
        const result=await api(root+'/'+id+'/messages',{signal});
        if(!signal?.aborted){setMessages(result.messages);hasMore(result.has_more);}
      }
    }catch(e){if(!signal?.aborted)fail((e as Error).message);}
    finally{if(!signal?.aborted)wait(false);}
  }
  useEffect(()=>{
    const ctrl=new AbortController();
    void getList(ctrl.signal).then(rows=>{if(!ctrl.signal.aborted)return load(rows[0]?.id??'',ctrl.signal);})
      .catch(e=>{if(!ctrl.signal.aborted){fail(e.message);wait(false);}});
    return ()=>{ctrl.abort();running.current?.abort();};
  },[root]);
  useEffect(()=>{if(incoming){write(incoming.text);requestAnimationFrame(()=>input.current?.focus({preventScroll:true}));}},[incoming?.key]);
  useEffect(()=>{authorize(false);},[d.report_revision,cid]);
  useLayoutEffect(()=>{
    if(!flow.current||pane!=='chat')return;
    if(stick.current)flow.current.scrollTop=flow.current.scrollHeight;
    else if(pending)unread(true);
  },[messages,pane,pending]);
  async function earlier(){
    const el=flow.current!;
    const height=el.scrollHeight;
    try{
      const result=await api(root+'/'+cid+'/messages?before='+messages[0].seq);
      stick.current=false;
      setMessages(old=>[...result.messages,...old]);hasMore(result.has_more);
      requestAnimationFrame(()=>{el.scrollTop+=el.scrollHeight-height;});
    }catch(e){fail((e as Error).message);}
  }
  async function erase(){
    try{
      await api(root+'/'+cid,send('DELETE'));
      const remaining=await getList();
      await load(remaining[0]?.id??'');
      write('');confirm(false);
    }catch(e){confirm(false);fail((e as Error).message);}
  }

  async function submit(text:string,shortcut=false){
    text=text.trim();
    if(!text||pending||running.current||loading)return;
    const ctrl=new AbortController();running.current=ctrl;
    const useModel=model&&!shortcut&&available&&!d.task.readonly;
    generate('preparing');fail('');authorize(false);stick.current=true;unread(false);
    const id='tmp'+Date.now();
    const base={report_revision:d.report_revision,selection:current,created_at:new Date().toISOString()};
    let reply:Row={...base,role:'assistant',status:'streaming',request_id:id,text:'',mode:'local'};
    const patch=()=>setMessages(items=>items.map(m=>m.request_id===id&&m.role==='assistant'?{...reply,request_id:id}:m));
    setMessages(old=>[...old,{...base,role:'user',text,request_id:id,status:'complete'},reply]);
    if(!shortcut)write('');
    try{
      let session=cid;
      if(!session){
        session=(await api(root,{method:'POST',signal:ctrl.signal})).id;
        choose(session);
      }
      const response=await transfer(taskApi+'/chat/stream',{...send('POST',{conversation_id:session,report_revision:d.report_revision,
        message:text,view:page,use_model:useModel,selection:bound?current:selectionChanged.current?{}:null}),signal:ctrl.signal});
      await readStream(response,event=>{
        if(event.type==='start')generate(event.request_id);
        if(event.type==='model'){reply={...reply,mode:'model'};patch();}
        if(event.type==='delta'){reply={...reply,text:reply.text+event.text};patch();}
        if(event.type==='done'){
          reply={...event.answer,serverId:event.request_id,role:'assistant',status:event.status};patch();count(event.usage);
          selectionChanged.current=false;refreshQuota();
        }
      });
      await getList(ctrl.signal);
    }catch(e){
      if(!ctrl.signal.aborted){
        reply={...reply,status:'failed',error:(e as Error).message};patch();
        if(!shortcut)write(text);
      }
    }finally{running.current=null;generate('');}
  }
  async function stop(){
    if(!request||request==='preparing')return;
    try{await api(taskApi+'/chat/'+request+'/stop',send('POST'));}
    catch(e){if(running.current)fail((e as Error).message);}
  }
  return <div className="conversation">
    <div className="chat-head">
      <button className="plain" title="切换会话" aria-expanded={history} disabled={pending||loading} onClick={()=>show(!history)}>
        <History size={14}/><span>{sessions.find(c=>c.id===cid)?.title??'新对话'}</span><ChevronDown size={14}/></button>
      <button className="icon" title="新对话" aria-label="新对话" disabled={pending||loading} onClick={()=>{write('');void load('');}}><MessageCirclePlus size={16}/></button>
      <button className="icon" title="清空当前对话" aria-label="清空当前对话" disabled={pending||!cid||loading} onClick={()=>confirm(true)}><Trash2 size={15}/></button>
    </div>
    {history&&<div className="sessions"><h4>当前研究的历史会话</h4>
      {sessions.map(c=><button className={'plain'+(c.id===cid?' chosen':'')} key={c.id} onClick={()=>{write('');void load(c.id);}}>
        <span>{c.title}</span><small>{time(c.updated_at)}</small></button>)}
      {!sessions.length&&<p>还没有历史提问。</p>}</div>}
    <div className="messages" ref={flow} onScroll={e=>{const el=e.currentTarget;stick.current=el.scrollHeight-el.clientHeight-el.scrollTop<54;if(stick.current)unread(false);}}>
      {loading?<Wait label="正在读取会话"/>:messages.length===0?<div className="welcome">
        <Mark size={38}/><h3>{greeting}</h3><p>{bound?'已关联当前选区，可以追问来源、口径和审阅判断。':
          d.task.status==='ready'?'我可以先梳理文件和研究要求。提问不会启动正式研究。':'选中正文中的数字或结论，查看它来自哪份原件，审阅时发现了什么。'}</p>
        <div className="suggestions">{options.map((q,i)=><button key={q} disabled={pending} onClick={()=>void submit(q,true)}>
          {[<Clock3/>,<BookOpen/>,<ShieldCheck/>,<Library/>][i]}<span>{q}</span><ArrowRight/></button>)}</div>
      </div>:<>
        {more&&<button className="plain more" onClick={()=>void earlier()}>查看更早的消息</button>}
        {messages.map((m)=>m.role==='user'?<div className="utterance" key={m.request_id+'q'}>
          {m.selection?.selected_text&&<blockquote>{excerpt(m.selection.selected_text,85)}</blockquote>}{m.text}</div>:
          <Answer message={m} key={m.request_id+'a'}/>)}
      </>}
    </div>
    {newer&&<button className="newer" onClick={()=>{stick.current=true;unread(false);flow.current!.scrollTop=flow.current!.scrollHeight;}}><ArrowDown size={13}/>最新回答</button>}
    <div className="composer">
      {error&&<p role="alert" className="problem">{error}</p>}
      {messages.length>0&&<div className="quick">{options.map(q=><button key={q} disabled={pending} onClick={()=>void submit(q,true)}>{q}</button>)}</div>}
      {bound&&<div className="selected-note">
        <div><b>{locate(d,current)}</b><span>{excerpt(current.selected_text??(nodeLabel?'已关联所选图节点':current.evidence_ids?.length?current.evidence_ids.map(words).join('、'):'已关联审阅与引文'),100)}</span></div>
        <button className="icon" title="移除关联" aria-label="移除关联" onClick={()=>{selectionChanged.current=true;select({});}}><X size={14}/></button></div>}
      <div className="ask-box">
        <textarea rows={2} ref={input} className="ask-input" maxLength={3000} placeholder="向研序提问…" aria-label="向研序提问" value={draft}
          onChange={e=>write(e.target.value)} onKeyDown={e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.nativeEvent.isComposing){e.preventDefault();void submit(draft);}}}/>
        <div className="ask-base">
          <span title={d.task.title}>{versionName(d)}</span>
          {available&&!d.task.readonly?<label title="仅授权本轮模型解读"><input type="checkbox" checked={model} disabled={pending} onChange={e=>authorize(e.target.checked)}/>本轮用模型</label>:<small>本地查证</small>}
          {pending?<button className="stop icon" aria-label="停止生成" title="停止生成" disabled={request==='preparing'} onClick={()=>void stop()}><Square size={13} fill="currentColor"/></button>:
            <button className="primary icon" title="发送" aria-label="发送提问" disabled={!draft.trim()||loading} onClick={()=>void submit(draft)}><ArrowUp size={17}/></button>}
        </div>
      </div>
      {model&&<p className="cost-notice">发送即允许 DeepSeek 解读本轮问题、相关正文摘录、至多 4 处材料和最近 2 条同版模型消息，可能计费。快捷问题不调用模型。</p>}
      {usage&&<details className="chat-usage"><summary>对话用量 {usage.calls} 次 · {format(usage.tokens)} Token</summary>
        <p>模型解读与研究共用个人额度，本地查证不扣额度。{usage.unsettled?'另有 '+usage.unsettled+' 次未结算，暂留 '+format(usage.reserved)+' Token。':''}</p></details>}
    </div>
    {clearing&&<Confirm title="清空当前对话" text="将删除这次会话中的提问与回答。研究任务、报告、审阅记录及已用额度都会保留。" action="确认清空" close={()=>confirm(false)} submit={()=>void erase()}/>}
  </div>;
}

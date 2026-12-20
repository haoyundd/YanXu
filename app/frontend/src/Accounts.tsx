import {createContext, useCallback, useContext, useEffect, useRef, useState} from 'react';
import type {FormEvent, ReactNode} from 'react';
import {ArrowLeft, ArrowRight, BadgeCheck, Check, CircleUserRound, Copy, Eye, EyeOff, KeyRound, LockKeyhole, LogOut, RefreshCw, ShieldCheck, UserRound, UserRoundPlus, UsersRound, Wallet} from 'lucide-react';
import {apiRoot, connectionLabel, Mark, Modal, Panel, Wait, api, bindSession, format, send, time, useData} from './ui';
import type {Global, Row} from './ui';

type User={id:string;name:string;role:'admin'|'researcher'};
type Quota={allocated:number;research:number;chat:number;reserved:number;pending:number;available:number};
type Session={initialized:boolean;csrf:string;user:User|null;quota:Quota|null};
type Member={id:string;name:string;activated:boolean;enabled:boolean;created_at:string;quota:Quota};
type Codes=[string,string][];
type Identity={user:User;quota:Quota|null;logout:()=>Promise<void>;refresh:()=>void;showCodes:(items:Codes)=>void};
const Current=createContext<Identity|null>(null);
export function useAccount(){
  const value=useContext(Current);
  if(!value)throw new Error('请先登录');
  return value;
}

// 多个页面同时检查登录状态时合并本页请求，避免初次加载签发两个不同的防伪凭证。
let checking:Promise<Session>|undefined;
function readSession(){
  if(checking)return checking;
  const pending=api<Session>(apiRoot+'/auth/session').finally(()=>{if(checking===pending)checking=undefined;});
  return checking=pending;
}
function home(){
  history.replaceState(null,'',location.pathname+'#/');
}

// 登录前不挂载研究组件。身份改变时销毁整棵旧工作台，旧标签页同时重新核对会话。
export function AccountGate({children}:{children:ReactNode}){
  const [state,set]=useState<Session>();
  const [error,fail]=useState('');
  const [saved,save]=useState<Codes>();
  const [notice,tell]=useState('');
  const generation=useRef(0), current=useRef(''), channel=useRef<BroadcastChannel|null>(null);
  const apply=useCallback((next:Session)=>{
    const id=next.user?.id||'';
    if(current.current&&current.current!==id)home();
    bindSession(id,next.csrf);current.current=id;
    set(next);fail('');
  },[]);
  const refresh=useCallback(async()=>{
    const at=generation.current;
    try{
      const next=await readSession();
      if(at!==generation.current)return;
      if(current.current&&!next.user)tell('登录已失效，请重新登录。');
      apply(next);
    }catch{
      if(at===generation.current&&!current.current)fail('无法连接研序，请检查工作台服务和网络连接。');
    }
  },[apply]);
  const clear=useCallback(()=>{
    generation.current++;checking=undefined;
    bindSession('','');current.current='';home();set(undefined);
  },[]);
  useEffect(()=>{
    void refresh();
    const timer=window.setInterval(()=>{if(current.current)void refresh();},8000);
    const sync=()=>{if(!document.hidden)void refresh();};
    const changed=()=>{clear();save(undefined);tell('');void refresh();};
    if('BroadcastChannel' in window){
      channel.current=new BroadcastChannel('yanxu.accounts');
      channel.current.onmessage=changed;
    }
    window.addEventListener('yanxu-session',sync);
    window.addEventListener('pageshow',sync);
    window.addEventListener('focus',sync);
    document.addEventListener('visibilitychange',sync);
    return ()=>{
      channel.current?.close();clearInterval(timer);
      window.removeEventListener('yanxu-session',sync);
      window.removeEventListener('pageshow',sync);
      window.removeEventListener('focus',sync);
      document.removeEventListener('visibilitychange',sync);
    };
  },[refresh,clear]);
  function authenticated(s:Session){generation.current++;checking=undefined;apply(s);tell('');channel.current?.postMessage('changed');}
  async function logout(){
    try{await api(apiRoot+'/auth/logout',send('POST'));}
    catch(e){await refresh();throw e;}
    clear();tell('已退出当前账号。');channel.current?.postMessage('changed');await refresh();
  }
  function codes(values:Codes){
    save(values);clear();channel.current?.postMessage('changed');void refresh();
  }
  if(saved)return <EntryFrame><CodeList codes={saved} done={()=>{save(undefined);tell('请用账号和密码登录。');void refresh();}}/></EntryFrame>;
  if(!state)return <div className="account-load"><Wait label="正在连接研究工作台" error={error} retry={()=>void refresh()}/></div>;
  if(!state.user)return <SignIn initialized={state.initialized} enter={authenticated} codes={codes} notice={notice}/>;
  const admin=state.user.role==='admin';
  return <Current.Provider key={state.user.id} value={{user:state.user,quota:state.quota,logout,refresh,showCodes:codes}}>
    {admin?<Admin/>:children}
  </Current.Provider>;
}

// 以原工作台的点阵书本、证据线和页签构成登录页插图。SVG 不包含用户真实材料。
function DeskPrint(){
  return <div className="station-print" aria-hidden="true">
    <div className="station-index"><span>YX / 02.1</span><i/><span>RESEARCH</span></div>
    <svg viewBox="0 0 300 224" fill="none" shapeRendering="crispEdges">
      <path stroke="#6c866c" strokeWidth="1.8" strokeDasharray="4 4" d="M37 68H64V32H108V69H182V33H253V105M75 167H28V112M258 170V200H172"/>
      <g stroke="#394d40" strokeWidth="3">
        <path fill="#a0d59c" d="M23 57H45V79H23ZM176 26H188V38H176Z"/>
        <path fill="#fff9d9" d="M96 20H120V44H96ZM243 23H263V43H243Z"/>
        <path fill="#f19a5f" d="M28 62H40V74H28ZM102 26H114V38H102ZM24 107H34V117H24Z"/>
      </g>
      <path fill="#90ad90" d="M36 189H134V201H270V211H143V206H36Z"/>
      <g stroke="#374b3d" strokeWidth="4" strokeLinejoin="miter">
        <path fill="#80bc90" d="M57 65H119V77H212V183H57Z"/>
        <path fill="#f4e7bb" d="M74 50H164L192 78V158H74Z"/>
        <path fill="#fff9e3" d="M92 36H180L208 64V148H92Z"/>
        <path fill="#cbbf9d" d="M180 36V64H208"/>
        <path fill="#fff9df" d="M41 91H125L143 100L161 91H243V188H161L145 197H135L121 188H41Z"/>
        <path fill="#90d3a2" d="M47 82H118L141 93V185L118 175H47Z"/>
        <path fill="#fff9df" d="M141 93L165 82H236V175H165L141 185Z"/>
        <path fill="#fb9853" d="M175 69H193V114L184 105L175 114Z"/>
      </g>
      <path stroke="#415544" strokeWidth="5" d="M106 55H155M106 67H136M62 106H112M62 119H121M62 132H100M62 155H80M84 155H119M158 126H218M158 140H199M158 153H178"/>
      <path stroke="#faffdf" strokeWidth="3" d="M53 171V87H116M164 88H172M198 88H230V171"/>
      <path stroke="#5d775e" strokeWidth="3" d="M131 96V170M151 96V170"/>
      <g stroke="#384c3f" strokeWidth="4">
        <path fill="#f7935c" d="M235 170L248 157L280 189V197L272 205H265Z"/>
        <path fill="#a6d8af" d="M197 109H241V115H251V125H257V163H251V173H241V179H197V173H187V163H181V125H187V115H197Z"/>
        <path fill="#fff5ca" d="M202 119H236V125H243V132H247V157H240V164H233V169H204V164H197V157H192V132H197V125H202Z"/>
        <path strokeWidth="6" d="M205 144L215 154L234 134"/>
      </g>
    </svg>
    <div className="station-scale"><i/><i/><i/></div>
  </div>;
}

function BrandLine(){
  return <div className="account-brand"><Mark size={26}/><b>研序</b><span>YANXU</span><small>v2.1</small></div>;
}
function EntryFrame({children,wide=false}:{children:ReactNode;wide?:boolean}){
  return <main className="entry-page">
    <header><BrandLine/><span className="connection"><i/>{connectionLabel}</span></header>
    <div className="entry-space">
      <section className={'entry-window'+(wide?' wide-entry':'')}>
        <div className="entry-cap"><span><LockKeyhole size={14}/>科研工作台</span><i/><b aria-hidden="true"/></div>
        <div className="entry-body">
          {!wide&&<aside><DeskPrint/><h2>研序 Agent</h2><p>从材料取证到报告交付</p></aside>}
          <div className="entry-fields">{children}</div>
        </div>
      </section>
    </div>
  </main>;
}

// 密码输入只保留在当前表单中，显隐切换不将明文写入浏览器存储。
function Secret({label,name='password',fresh=false,code=false}:{label:string;name?:string;fresh?:boolean;code?:boolean}){
  const [show,toggle]=useState(false);
  return <label className="field"><span>{label}</span><span className="secret-input">
    <input aria-label={label} name={name} type={show?'text':'password'} required minLength={fresh?15:1} maxLength={256}
      autoComplete={code?'one-time-code':fresh?'new-password':'current-password'}
      placeholder={fresh?'至少 15 个字符，可使用中文短语':'请输入'+label}/>
    <button type="button" className="icon" title={show?'隐藏':'显示'} aria-label={(show?'隐藏':'显示')+label} onClick={()=>toggle(!show)}>
      {show?<EyeOff size={17}/>:<Eye size={17}/>}
    </button>
  </span></label>;
}
function Name({name='name',label='账号'}:{name?:string;label?:string}){
  return <label className="field">{label}<input name={name} autoComplete="username" minLength={2} maxLength={40} autoCapitalize="none" required placeholder={'请输入'+label}/></label>;
}

function CodeLine({label,value}:{label:string;value:string}){
  const [result,set]=useState('');
  async function copy(){
    try{await navigator.clipboard.writeText(value);set('已复制');}
    catch{set('请手动复制');}
  }
  return <div className="one-code"><b>{label}</b><div><code>{value}</code>
    <button type="button" aria-label={'复制'+label} title="复制" onClick={()=>void copy()}><Copy size={15}/>{result||'复制'}</button></div></div>;
}
function CodeList({codes,done}:{codes:Codes;done:()=>void}){
  return <div className="auth-pile"><ShieldCheck size={29}/><h1>保存恢复码</h1>
    <p>每个账号的恢复码只能使用一次。请现在离线保存，关闭后无法再次查看。</p>
    {codes.map(([label,value])=><CodeLine key={label} label={label} value={value}/>)}
    <button className="primary" onClick={done}><Check size={17}/>我已保存</button></div>;
}

type Mode='login'|'activate'|'recover'|'setup';
function SignIn({initialized,enter,codes,notice}:{initialized:boolean;enter:(s:Session)=>void;codes:(v:Codes)=>void;notice:string}){
  const [chosen,choose]=useState<Mode>('login'),[error,fail]=useState(''),[busy,wait]=useState(false);
  const mode=initialized?chosen:'setup';
  const titles={setup:'首次设置',login:'登录研序',activate:'激活账号',recover:'重置密码'};
  function change(next:Mode){choose(next);fail('');}
  async function submit(e:FormEvent<HTMLFormElement>){
    e.preventDefault();if(busy)return;
    const form=new FormData(e.currentTarget);
    const data:Row=Object.fromEntries(form.entries());
    if(data.code)data.code=String(data.code).trim();
    if(mode==='setup')data.quota=Number(data.quota);
    if(data.confirm!==undefined&&data.confirm!==data.password){fail('两次密码不一致');return;}
    delete data.confirm;
    wait(true);fail('');
    try{
      // 多标签页退出后会共用新的匿名 Cookie。提交前核对一次，长时间停留在登录页也能继续。
      const fresh=await readSession();
      if(fresh.user){enter(fresh);return;}
      bindSession('',fresh.csrf);
      if(fresh.initialized!==initialized){window.dispatchEvent(new Event('yanxu-session'));return;}
      if(mode==='login'){enter(await api<Session>(apiRoot+'/auth/login',send('POST',data)));return;}
      const result=await api(apiRoot+'/auth/'+mode,send('POST',data));
      codes(mode==='setup'?[[data.admin+' · 管理员',result.admin_recovery],[data.personal+' · 研究账号',result.personal_recovery]]:[[data.name,result.recovery]]);
    }catch(err){fail((err as Error).message);}
    finally{wait(false);}
  }
  return <EntryFrame wide={mode==='setup'}>
    <form className="auth-pile" key={mode} onSubmit={submit}>
      <div className="entry-heading"><h1>{titles[mode]}</h1>
        {mode==='login'&&<p>{notice||'使用你的研究账号或管理员账号登录。'}</p>}
        {mode==='setup'&&<p>初次使用请创建两个独立账号。原有研究和档案将归入个人研究账号。</p>}
        {mode==='activate'&&<p>输入管理员分配的账号和限时激活码，自行设置登录密码。</p>}
        {mode==='recover'&&<p>重置后旧登录会失效，研究暂停。重新登录后可手动继续。</p>}
      </div>
      {mode==='setup'?<>
        <div className="setup-key"><Secret name="code" label="本机设置码" code/>
          <p>在启动窗口查看，或双击 <code>setup-code.bat</code> 重新生成。设置码 15 分钟内有效。</p></div>
        <div className="setup-users">
          <section><h3><ShieldCheck size={18}/>管理员</h3><p>管理账号和用量，无法查看研究内容。</p>
            <Name name="admin" label="管理员账号"/><Secret name="admin_password" label="管理员密码" fresh/></section>
          <section><h3><UserRound size={18}/>个人研究</h3><p>保留原有材料、报告、版本和助手记录。</p>
            <Name name="personal" label="研究账号"/><Secret name="personal_password" label="研究密码" fresh/></section>
        </div>
        <label className="field">个人初始额度（Token）<input name="quota" type="number" step={1} min={0} max={10000000000} defaultValue={3000000} required/>
          <small>额度跨月保留。设置完成后可由管理员追加。</small></label>
      </>:<>
        <Name/>
        {mode!=='login'&&<Secret name="code" label={mode==='activate'?'激活码':'一次性恢复码'} code/>}
        <Secret fresh={mode!=='login'} label={mode==='login'?'密码':'新密码'}/>
        {mode!=='login'&&<Secret fresh label="确认新密码" name="confirm"/>}
      </>}
      {error&&<p role="alert" className="problem">{error}</p>}
      <button className="primary auth-submit" disabled={busy}>{busy?'请稍候…':mode==='login'?'登录':mode==='setup'?'创建账号并关联历史记录':titles[mode]}<ArrowRight size={17}/></button>
      {mode==='login'?<div className="entry-links">
        <button type="button" className="plain" onClick={()=>change('activate')}><UserRoundPlus size={15}/>激活账号</button>
        <button type="button" className="plain" onClick={()=>change('recover')}>忘记密码</button>
      </div>:mode!=='setup'&&<button type="button" className="plain" onClick={()=>change('login')}><ArrowLeft size={15}/>返回登录</button>}
    </form>
  </EntryFrame>;
}

function SecurityMenu(){
  const {user,logout,showCodes}=useAccount();
  const [action,set]=useState<''|'password'|'recovery'>(''),[busy,wait]=useState(false),[error,fail]=useState('');
  const [code,save]=useState('');
  function open(next:typeof action){set(next);fail('');}
  async function submit(e:FormEvent<HTMLFormElement>){
    e.preventDefault();if(busy)return;
    const body=Object.fromEntries(new FormData(e.currentTarget).entries());
    if(action==='password'&&body.new!==body.confirm){fail('两次密码不一致');return;}
    delete body.confirm;wait(true);fail('');
    try{
      const result=await api(apiRoot+'/auth/password',send('POST',body));
      if(result.login_required){
        // 先交付新恢复码，再重新进入登录页。服务端已撤销全部旧会话。
        showCodes([[user.name,result.recovery]]);
      }else save(result.recovery);
    }catch(e){fail((e as Error).message);}
    finally{wait(false);}
  }
  return <div className="account-actions">
    <button onClick={()=>open('password')}><LockKeyhole size={15}/>修改密码</button>
    <button onClick={()=>open('recovery')}><KeyRound size={15}/>换领恢复码</button>
    <button onClick={()=>void logout().catch(e=>fail(e.message))}><LogOut size={15}/>退出登录</button>
    {!action&&error&&<p role="alert" className="problem">{error}</p>}
    {action&&<Modal title={action==='password'?'修改密码':'换领恢复码'} locked={busy||!!code} close={()=>open('')}>
      {code?<div className="modal-body"><CodeList codes={[[user.name,code]]} done={()=>{save('');open('');}}/></div>:
      <form onSubmit={submit}>
        <div className="modal-body auth-pile"><p>验证当前密码后，旧恢复码将失效。{action==='password'?'修改成功后请重新登录。':''}</p>
          <Secret name="current" label="当前密码"/>
          {action==='password'&&<><Secret fresh name="new" label="新密码"/><Secret fresh name="confirm" label="确认新密码"/></>}
          {error&&<p role="alert" className="problem">{error}</p>}
        </div>
        <footer className="actions"><button type="button" onClick={()=>open('')} disabled={busy}>取消</button><button className="primary" disabled={busy}>确认{action==='password'?'修改':'换领'}</button></footer>
      </form>}
    </Modal>}
  </div>;
}

export function PersonalCenter({settings}:Global){
  const {user,quota:q,refresh}=useAccount();
  if(!q)return <Wait/>;
  const ratio=(n:number)=>q.allocated?100*n/q.allocated+'%':'0%';
  return <div className="page-width personal-center">
    <div className="overline"><span>个人中心</span><i/>RESEARCHER</div>
    <div className="account-title"><h1><CircleUserRound/>{user.name}</h1><SecurityMenu/></div>
    <Panel title="个人额度" icon={<Wallet size={17}/>} extra={<button onClick={refresh}><RefreshCw size={14}/>刷新</button>}>
      <div className="balance-body">
        <div className="balance-summary"><div>可用余额 <strong>{format(q.available)}</strong> Token</div><span>累计分配 {format(q.allocated)}</span></div>
        <div className="balance-meter"><i style={{width:ratio(q.available)}}/><i style={{width:ratio(q.research)}}/><i style={{width:ratio(q.chat)}}/><i style={{width:ratio(q.reserved)}}/></div>
        <div className="account-stats"><div>研究已用<b>{format(q.research)}</b></div><div>助手已用<b>{format(q.chat)}</b></div><div>待结算 · {q.pending} 次<b>{format(q.reserved)}</b></div></div>
        <p>研究与助手的模型解读共用个人额度。待结算的请求会暂时占用余额，本地查证和下载不消耗额度。</p>
      </div>
    </Panel>
    <Panel title="研究服务" icon={<BadgeCheck size={17}/>} extra={<span className="tag">{settings?.configured?'已配置':'待配置'}</span>}>
      <div className="balance-body"><p>平台模型　<b>{settings?.model||'DeepSeek'}</b></p>
        {!settings?.configured&&<p className="notice">平台暂未配置模型。请联系平台维护者，当前仍可阅读报告和查证原文。</p>}
        <p>个人额度跨月保留，需要追加时请联系管理员。追加后，请在对应研究的概览页手动继续。</p>
      </div>
    </Panel>
  </div>;
}

type Action={kind:'invite'}|{kind:'enable'|'grant'|'reissue';member:Member};
function Admin(){
  const {user}=useAccount();
  const [tick,refresh]=useState(0),[filter,search]=useState('');
  const [action,set]=useState<Action>(),[busy,wait]=useState(false),[error,fail]=useState(''),[amount,change]=useState('');
  const [invite,issued]=useState<Codes>(),[notice,tell]=useState('');
  const operation=useRef('');
  const {data,error:loadError,retry}=useData<{users:Member[]}>(apiRoot+'/admin/users',tick);
  const users=data?.users||[];
  const filtered=users.filter(m=>m.name.toLowerCase().includes(filter.trim().toLowerCase()));
  function open(next?:Action){
    set(next);issued(undefined);fail('');change('');operation.current=crypto.randomUUID().replaceAll('-','');
  }
  const labels={invite:'新建研究账号',grant:'追加额度',enable:action&&'member' in action&&action.member.enabled?'停用账号':'启用账号',reissue:'换发激活码'};
  async function submit(e:FormEvent<HTMLFormElement>){
    e.preventDefault();if(!action||busy)return;
    const form=new FormData(e.currentTarget);
    const name=action.kind==='invite'?String(form.get('name')).trim():action.member.name;
    const path=apiRoot+'/admin/users'+(action.kind==='invite'?'':'/'+action.member.id);
    wait(true);fail('');tell('');
    try{
      if(action.kind==='invite'||action.kind==='reissue'){
        const issue=await api(path+(action.kind==='invite'?'':'/activation'),send('POST',action.kind==='invite'?{name}:{}));
        issued([[name+' · 激活码',issue.activation]]);
      }else{
        if(action.kind==='grant'){
          const result=await api(path+'/grants',send('POST',{amount:Number(amount),operation:operation.current}));
          tell(name+' 的可用余额为 '+format(result.quota.available)+' Token。');
        }else{
          await api(path+'/status',send('PUT',{enabled:!action.member.enabled}));
          tell(name+(action.member.enabled?' 已停用。':' 已启用，请由本人手动继续研究。'));
        }
        open();
      }
      refresh(v=>v+1);
    }catch(err){fail((err as Error).message);}
    finally{wait(false);}
  }
  return <main className="account-admin">
    <header><BrandLine/><div className="connection"><i/>{connectionLabel}</div></header>
    <div className="page-width">
      <div className="overline"><span>管理员 · {user.name}</span><i/>ADMIN</div>
      <div className="account-title"><h1>账号与用量</h1><SecurityMenu/></div>
      <div className="admin-toolbar">
        <input type="search" aria-label="搜索账号" placeholder="搜索研究账号" value={filter} onChange={e=>search(e.target.value)}/>
        <button title="刷新账号列表" aria-label="刷新账号列表" onClick={()=>refresh(v=>v+1)}><RefreshCw size={15}/></button>
        <button className="primary" onClick={()=>open({kind:'invite'})}><UserRoundPlus size={16}/>新增账号</button>
      </div>
      {notice&&<p className="notice" role="status">{notice}</p>}
      <Panel title="研究账号" icon={<UsersRound size={16}/>} extra={<span>{users.length} 个账号</span>}>
        {loadError?<Wait error={loadError} retry={retry}/>:!data?<Wait label="正在读取用户"/>:
          <div className="account-table">
            <div className="member-row member-head"><b>账号</b><b>状态</b><b>累计分配</b><b>研究已用</b><b>助手已用</b><b>待结算</b><b>可用余额</b><b>操作</b></div>
            {filtered.map(m=><div className="member-row" key={m.id}>
              <strong title={'创建于 '+time(m.created_at,true)}>{m.name}</strong>
              <span className={'member-state '+(!m.enabled?'off':m.activated?'':'waiting')}>{!m.enabled?'已停用':m.activated?'已启用':'待激活'}</span>
              {(['allocated','research','chat','reserved','available'] as const).map((k,i)=><span key={k} className="member-num"><small>{['累计分配','研究已用','助手已用','待结算','可用余额'][i]}</small>{format(m.quota[k])}</span>)}
              <div className="member-tools">
                <button onClick={()=>open({kind:'grant',member:m})}>追加额度</button>
                {!m.activated&&m.enabled&&<button onClick={()=>open({kind:'reissue',member:m})}>换发激活码</button>}
                <button className="plain" onClick={()=>open({kind:'enable',member:m})}>{m.enabled?'停用':'启用'}</button>
              </div></div>)}
            {!filtered.length&&<p className="empty-account">没有匹配的账号</p>}
          </div>}
      </Panel>
      <p className="admin-note">用量单位为 Token。管理员只能管理账号和额度，无法查看研究资料、对话和报告。</p>
    </div>
    {action&&<Modal title={labels[action.kind]} locked={busy} close={()=>open()}>
      {invite?<div className="modal-body auth-pile"><CodeLine label={invite[0][0]} value={invite[0][1]}/>
        <p>请将账号和激活码私下交给本人。激活码 24 小时内有效，只能使用一次。关闭后可为待激活账号换发新码。</p>
        <button className="primary" onClick={()=>open()}>完成</button></div>:
      <form onSubmit={submit}><div className="modal-body auth-pile">
        {action.kind==='invite'?<><Name label="研究账号"/><p>用户激活时自行设置密码。新账号初始额度为 0，创建后可追加。</p></>:<>
          <h3>{action.member.name}</h3>
          {action.kind==='grant'?<>
            <label className="field">追加 Token 数<input type="number" min={1} step={1} max={10000000000} required value={amount} onChange={e=>change(e.target.value)}/></label>
            <p className="notice">可用余额　{format(action.member.quota.available)} → {format(action.member.quota.available+Number(amount||0))}</p>
            <p>已暂停的任务仍需研究者本人手动继续。</p>
          </>:action.kind==='reissue'?<p>旧激活码会立即失效。换发后，请将新码交给本人。</p>:
            <p>{action.member.enabled?'所有登录将失效，排队和正在执行的研究将暂停。已发出的调用据实结算。':'重新启用后，用户需要重新登录并手动继续研究。'}</p>}
        </>}
        {error&&<p role="alert" className="problem">{error}</p>}
      </div><footer className="actions"><button type="button" disabled={busy} onClick={()=>open()}>取消</button>
        <button className="primary" disabled={busy}>{busy?'请稍候…':action.kind==='invite'?'创建并生成激活码':'确认'+labels[action.kind]}</button></footer></form>}
    </Modal>}
  </main>;
}

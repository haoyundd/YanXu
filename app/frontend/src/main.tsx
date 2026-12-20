import {StrictMode, useEffect, useRef, useState} from 'react';
import {createRoot} from 'react-dom/client';
import {CircleCheck,X} from 'lucide-react';
import {apiRoot, Wait, active, refreshQuota, remember, remembered, useData, usePreference} from './ui';
import {Console} from './Console';
import type {Destination, Global, Page, Task} from './ui';
import {Home} from './Home';
import {CreateResearch} from './Setup';
import {AccountGate, PersonalCenter, useAccount} from './Accounts';
import {Workspace} from './Workspace';
import {Briefing} from './PresentationView';
import './style.css';
import './research.css';
import './reader.css';
import './panes.css';
import './compact.css';
import './console.css';
import './dashboard.css';
import './graph.css';
import './briefing.css';
import './accounts.css';

const pages:Page[]=['overview','report','materials','graph','audit','events','brief'];

// 地址只包含任务标识与登记定位，用户提问及原文全部留在当前会话内。
function decodeRoute():Destination{
  const url=new URL(location.hash.slice(1)||'/',location.origin);
  const [path,id,view]=url.pathname.slice(1).split('/');
  if(path==='task'&&/^[a-f0-9]{32}$/.test(id)){
    const version=Number(url.searchParams.get('v'));
    return {id,page:pages.includes(view as Page)?view as Page:'overview',version:version>0?version:undefined,
      anchor:url.searchParams.get('p')||undefined,node:url.searchParams.get('node')||undefined};
  }
  return {page:path==='archive'||path==='settings'?path:'home'};
}
function address(d:Destination){
  if(!d.id)return '#/'+(d.page==='home'||!d.page?'':d.page);
  const query=new URLSearchParams();
  if(d.version)query.set('v',String(d.version));
  if(d.anchor)query.set('p',d.anchor);
  if(d.node)query.set('node',d.node);
  return '#/task/'+d.id+'/'+(d.page||'overview')+(query.size?'?'+query:'');
}

// 最近打开顺序与真实任务更新时间分开保存，浏览历史不会改动归档。
function App(){
  const {quota}=useAccount();
  const [route,setRoute]=useState<Destination>(decodeRoute);
  const returnTo=useRef<Destination|undefined>(undefined);
  const lastBrief=useRef<Destination|undefined>(undefined);
  const alreadyFull=useRef(!!document.fullscreenElement);
  const [expanded,toggle]=usePreference('railLabels',false);
  const [menu,openMenu]=useState(false);
  const [desktop,setDesktop]=useState(()=>innerWidth>940);
  const [recent,setRecent]=useState<string[]>(()=>remembered('recent',[]));
  const [creating,create]=useState(false);
  const [toast,notify]=useState('');
  const [reload,bump]=useState(0);
  const [poll,refreshList]=useState(0);
  const [focus,setFocus]=useState(false);
  const {data,error,retry}=useData<{tasks:Task[];unavailable:number}>(apiRoot+'/workspace?refresh=true',reload+':'+poll);
  const config=useData(route.page==='brief'?undefined:apiRoot+'/settings',reload);
  const tasks=data?.tasks??[];
  const running=tasks.some(t=>!t.readonly&&active.has(t.status));
  const refresh=()=>{bump(v=>v+1);refreshQuota();};

  useEffect(()=>{
    if(!running)return;
    const timer=setInterval(()=>{if(!document.hidden)refreshList(p=>p+1);},6000);
    return ()=>clearInterval(timer);
  },[running]);
  useEffect(()=>{
    const change=()=>{setRoute(decodeRoute());openMenu(false);};
    window.addEventListener('hashchange',change);
    return ()=>window.removeEventListener('hashchange',change);
  },[]);
  useEffect(()=>{
    if(!route.id||!tasks.some(t=>t.id===route.id))return;
    const id=route.id;
    const next=[id,...remembered<string[]>('recent',[]).filter(t=>t!==id)].slice(0,30);
    remember('recent',next);setRecent(next);
  },[route.id,!!data]);
  useEffect(()=>{if(route.page!=='report')setFocus(false);},[route.page]);
  useEffect(()=>{
    if(!toast)return;
    const timer=setTimeout(()=>notify(''),4600);
    return ()=>clearTimeout(timer);
  },[toast]);
  useEffect(()=>{
    const media=window.matchMedia('(min-width:941px)');
    const change=()=>{setDesktop(media.matches);openMenu(false);};
    media.addEventListener('change',change);return ()=>media.removeEventListener('change',change);
  },[]);

  function go(to:Destination,replace=false){
    if(to.page==='brief'&&route.page!=='brief'&&to!==lastBrief.current){
      returnTo.current=route;
      alreadyFull.current=!!document.fullscreenElement;
    }
    if(route.page==='brief'&&to.page!=='brief')lastBrief.current=route;
    if(lastBrief.current?.id!==to.id)lastBrief.current=undefined;
    const hash=address(to);
    if(replace)history.replaceState(null,'',hash);
    else if(location.hash!==hash)history.pushState(null,'',hash);
    // 站内跳转和刷新共用同一套默认值，只有任务 ID 时也能进入任务概览。
    setRoute(decodeRoute());openMenu(false);
  }
  const createNow=()=>{openMenu(false);create(true);};
  const common:Global={go,notify,settings:config.data?{...config.data,available:quota?.available??0}:null,refresh,create:createNow,route};
  const visited=[...tasks].sort((a,b)=>{
    const rank=(t:Task)=>recent.includes(t.id)?recent.indexOf(t.id):100;
    return rank(a)-rank(b);
  });
  const selected=tasks.find(t=>t.id===route.id);
  const smallNav=!expanded&&!menu;
  // 汇报只挂载读取视图，不加载助手、编辑器或可提交的任务操作。
  if(route.id&&route.page==='brief'){
    const previous=returnTo.current;
    const exit=()=>{
      if(!alreadyFull.current&&document.fullscreenElement)void document.exitFullscreen().catch(()=>{});
      go(previous&&(!previous.id||previous.id===route.id)?previous:{id:route.id},true);
      lastBrief.current=undefined;
    };
    return <Briefing key={route.id} route={route} tasks={tasks} go={go} exit={exit}/>;
  }
  return <div className={'shell'+(smallNav?' slim':'')+(focus?' focused':'')+(menu?' menu-open':'')}>
    <Console {...common} visited={visited} selected={selected} expanded={expanded} toggle={()=>toggle(!expanded)}
      backToBrief={route.id&&lastBrief.current?.id===route.id?lastBrief.current:undefined}
      desktop={desktop} connected={!!data} offline={!!error} menu={menu} setMenu={openMenu}/>
    <main className="app-main">
      {error?<Wait error={error} retry={retry}/>:!data?<Wait/>:
        route.id?<Workspace desktop={desktop} key={route.id} {...common} tick={reload} focus={focus} setFocus={setFocus}/>:
        route.page==='settings'?<PersonalCenter {...common}/>:
        <Home key={route.page} {...common} tasks={tasks} visited={visited} unavailable={data.unavailable} tick={reload+poll}/>}
    </main>
    {creating&&<CreateResearch {...common} close={()=>create(false)}/>}
    {toast&&<div className="toast" role="status"><CircleCheck size={17}/><span>{toast}</span><button className="icon" onClick={()=>notify('')} aria-label="关闭提示"><X size={15}/></button></div>}
  </div>;
}

createRoot(document.getElementById('root')!).render(<StrictMode><AccountGate><App/></AccountGate></StrictMode>);

import {useEffect, useRef, useState} from 'react';
import {Activity, Archive, BookOpen, ClipboardList, Files, FileText, GitFork, History, House, Maximize, Menu, Minimize, PanelLeftClose, Plus, RefreshCw, Search, Settings, ShieldCheck, X} from 'lucide-react';
import {connectionLabel, Mark, StatusBadge, time} from './ui';
import type {Destination, Global, Page, Task} from './ui';
import {UserRound} from 'lucide-react';
import {useAccount} from './Accounts';

export const tabs=[['overview','概览',ClipboardList],['report','报告',BookOpen],['materials','材料',Files],['graph','证据图',GitFork],
  ['audit','审计',ShieldCheck],['events','运行',Activity]] as const;
const locations=[['home','工作台',House],['archive','历史档案',Archive],['settings','个人中心',UserRound]] as const;

// 5×7 点阵字标。不改变正文、搜索框和读屏软件获取的中文内容。
function Brand(){
  return <span className="brand-badge" aria-hidden="true">
    <svg width="66" height="13" viewBox="0 0 34 7" fill="currentColor" shapeRendering="crispEdges">
      <path d="M0 0H1V2H2V3H3V2H4V0H5V3H4V4H3V7H2V4H1V3H0Z"/>
      <path fillRule="evenodd" d="M7 1H8V0H11V1H12V7H11V4H8V7H7ZM8 1V3H11V1Z"/>
      <path d="M14 0H15V1H16V2H17V3H18V0H19V7H18V5H17V4H16V3H15V7H14Z"/>
      <path d="M21 0H22V2H23V3H24V2H25V0H26V3H25V4H26V7H25V5H24V4H23V5H22V7H21V4H22V3H21Z"/>
      <path d="M29 0H30V6H33V0H34V6H33V7H30V6H29Z"/>
    </svg>
  </span>;
}

// 搜索结果按最近访问排序，只在本机任务列表中匹配，键盘可直接打开。
function QuickFind({visited,go}:{visited:Task[];go:Global['go']}){
  const [open,show]=useState(false),[query,search]=useState(''),[position,choose]=useState(0);
  const input=useRef<HTMLInputElement>(null);
  const wrap=useRef<HTMLDivElement>(null);
  const found=visited.filter(t=>(t.title+' '+t.archive_label+' '+t.id).toLowerCase().includes(query.trim().toLowerCase()));
  const current=Math.min(position,found.length-1);
  useEffect(()=>{
    const shortcut=(e:KeyboardEvent)=>{
      if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==='k'&&!document.querySelector('dialog[open]')&&input.current?.offsetWidth){
        e.preventDefault();input.current.focus();input.current.select();show(true);
      }
    };
    document.addEventListener('keydown',shortcut);return ()=>document.removeEventListener('keydown',shortcut);
  },[]);
  useEffect(()=>{
    if(open)wrap.current?.querySelector('[data-current="true"]')?.scrollIntoView({block:'nearest'});
  },[current,open]);
  function select(t:Task){show(false);search('');choose(0);input.current?.blur();go({id:t.id});}
  return <div ref={wrap} className="quick-find" onBlur={e=>{if(!e.currentTarget.contains(e.relatedTarget))show(false);}}
    onKeyDown={e=>{
      if(e.key==='Escape'){show(false);input.current?.blur();}
      if(e.key==='ArrowDown'||e.key==='ArrowUp'){
        e.preventDefault();show(true);choose(Math.max(0,Math.min(found.length-1,current+(e.key==='ArrowDown'?1:-1))));
      }
      if(e.key==='Enter'&&!e.nativeEvent.isComposing&&e.target===input.current&&found[current]){e.preventDefault();select(found[current]);}
    }}>
    <label className="search-bar"><input type="search" ref={input} value={query} aria-label="搜索最近研究" placeholder="搜索研究或档案"
      aria-expanded={open} role="combobox" aria-autocomplete="list" aria-controls="quick-list" aria-activedescendant={open&&found[current]?'quick-'+found[current].id:undefined}
      onFocus={()=>show(true)} onClick={()=>show(true)} onChange={e=>{search(e.target.value);show(true);choose(0);}}/>
      {!query&&<kbd>Ctrl K</kbd>}<Search size={15}/></label>
    {open&&<div className="quick-results"><div><History size={14}/>{query?'搜索结果':'最近访问'} <b>{found.length}</b></div>
      <div className="recent-list" role="listbox" id="quick-list" aria-label="搜索结果">
        {found.map((t,i)=><button key={t.id} id={'quick-'+t.id} data-current={i===current} role="option" aria-selected={i===current}
          title={t.title+' · '+t.archive_label} onClick={()=>select(t)}>
          {t.readonly?<BookOpen size={16}/>:<FileText size={16}/>}<div><b>{t.title}</b><small>{time(t.updated_at)} · {t.archive_label}</small></div></button>)}
        {!found.length&&<p>{query?'没有匹配的任务':'还没有研究记录'}</p>}
      </div>
    </div>}
  </div>;
}

// 桌面使用竖向工具组，窄屏同一套入口改置于页顶，保证图谱与报告有完整阅读宽度。
export function StudyLinks({current,choose}:{current?:Page;choose:(p:Page)=>void}){
  return <div className="tab-items" role="navigation" aria-label={current?'当前研究':'最近研究快捷入口'}>
    {tabs.map(([tab,label,Icon])=><button key={tab} className={current===tab?'chosen':''} title={(current?'':'最近研究 · ')+label}
      aria-current={current===tab?'page':undefined} onClick={()=>choose(tab)}><Icon size={19}/><span>{label}</span></button>)}
  </div>;
}

type Props=Pick<Global,'go'|'route'|'refresh'|'create'|'notify'>&{
  backToBrief?:Destination;
  visited:Task[];selected?:Task;expanded:boolean;toggle:()=>void;connected:boolean;offline:boolean;desktop:boolean;menu:boolean;setMenu:(v:boolean)=>void;
};
export function Console({route,go,refresh,create,notify,selected,visited,expanded,toggle,offline,connected,desktop,menu,setMenu,backToBrief}:Props){
  const {user}=useAccount();
  const [full,change]=useState(false);
  const button=useRef<HTMLButtonElement>(null),rail=useRef<HTMLElement>(null);
  useEffect(()=>{
    if(!menu)return;
    rail.current?.querySelector('button')?.focus();
    const escape=(e:KeyboardEvent)=>{if(e.key==='Escape'){setMenu(false);button.current?.focus();}};
    document.addEventListener('keydown',escape);return ()=>document.removeEventListener('keydown',escape);
  },[menu,setMenu]);
  useEffect(()=>{
    const sync=()=>change(!!document.fullscreenElement);
    document.addEventListener('fullscreenchange',sync);return ()=>document.removeEventListener('fullscreenchange',sync);
  },[]);
  async function enter(){
    try{if(document.fullscreenElement)await document.exitFullscreen();else await document.documentElement.requestFullscreen();}
    catch{notify('浏览器未能切换全屏，可用 F11 切换。');}
  }
  const home=()=>go({page:'home'});
  const selectedStudy=selected??visited[0];
  const item=(page:Destination['page'])=>route.page===page?'chosen':'';
  const navButton=([page,label,Icon]:typeof locations[number])=><button key={page} title={label} className={item(page)}
    aria-current={route.page===page?'page':undefined} onClick={()=>go({page})}><Icon size={19}/><span>{label}</span></button>;
  const newTask=<button className="primary new-research" onClick={create}><Plus size={17}/>新建研究</button>;
  return <>
    <header className="console-head">
      <div className="titlebar">
        <button className="plain brand" aria-label="研序工作台" onClick={home}><Mark size={25}/><Brand/><b>研序</b></button>
        <small className="release-tag">v2.1</small>
        <div className="system-tabs">{locations.map(navButton)}</div>
        <div className="machine">{location.host}</div>
        <div className="push"/>
        <div className="connection"><i className={offline?'offline':connected?'':'starting'}/>{offline?'连接异常':connected?connectionLabel:'连接中'}</div>
        <button className="icon" title="刷新记录" aria-label="刷新记录" onClick={refresh}><RefreshCw size={15}/></button>
        {document.fullscreenEnabled&&<button className="icon" onClick={enter} aria-label={full?'退出工作台全屏':'工作台全屏'} title={full?'退出工作台全屏':'工作台全屏'}>{full?<Minimize size={15}/>:<Maximize size={15}/>}</button>}
      </div>
      <div className="topline">
        {desktop?<button className="swatch" onClick={toggle} aria-label={expanded?'收起导航':'展开导航'} title={expanded?'收起导航':'展开导航'}><i/><i/><i/></button>:
          <button className="icon" ref={button} aria-label="打开导航" onClick={()=>setMenu(true)}><Menu size={18}/></button>}
        {newTask}
        <QuickFind visited={visited} go={go}/>
        {selected&&<div className="current-task"><b title={selected.title}>{selected.title}</b><StatusBadge task={selected}/>
          {selected.readonly&&<span className="replay" title={selected.archive_label}>只读回放</span>}</div>}
        <div className="push"/>{backToBrief?<button className="soft return-brief" onClick={()=>go(backToBrief,true)}>返回汇报</button>:<i className="vents" aria-hidden="true"/>}
        <div id="desk-command"/>
        {!route.id&&selectedStudy&&<button className="last-open" onClick={()=>go({id:selectedStudy.id})} title={selectedStudy.title}><History size={16}/>最近研究</button>}
        <button className="viewer-link" title={user.name+' · 个人中心'} aria-label="打开个人中心" onClick={()=>go({page:'settings'})}><UserRound size={16}/><span>{user.name}</span></button>
      </div>
    </header>
    {menu&&<button className="scrim" aria-label="关闭导航" onClick={()=>setMenu(false)}/>}
    <nav ref={rail} className="rail" aria-label="主导航">
      {!desktop&&<div className="mobile-brand"><Mark size={26}/>研序 Agent<div className="push"/><button className="icon" aria-label="收起菜单" onClick={()=>setMenu(false)}><X size={18}/></button></div>}
      {!desktop&&newTask}
      {expanded&&desktop&&<button className="plain collapse-nav" onClick={toggle}><PanelLeftClose size={17}/>收起导航</button>}
      <div className="nav-links">{locations.slice(0,2).map(navButton)}</div>
      {selectedStudy&&<div className="group-label" title={selectedStudy.title}>{selected?'当前研究':'最近研究'}</div>}
      <div id="rail-actions">
        {selectedStudy&&((!route.id&&desktop)||menu)&&<StudyLinks current={route.id?route.page as Page:undefined}
          choose={page=>go({id:selectedStudy.id,page,version:route.version})}/>}
      </div>
      <div className="rail-base nav-links">{navButton(locations[2])}</div>
    </nav>
  </>;
}

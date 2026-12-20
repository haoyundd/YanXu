import {memo, useEffect, useId, useLayoutEffect, useMemo, useRef, useState} from 'react';
import type {PointerEvent} from 'react';
import {ArrowLeft, ArrowRight, BookOpen, ChevronsLeftRight, FileSearch, FileText, Focus, GitFork, Layers, Lightbulb, ListTree, Maximize2, MessageSquareQuote, Minimize2, Minus, Plus, ShieldCheck, X} from 'lucide-react';
import type {GraphNode, GraphEdge} from './ui';
import {excerpt, relations, shortName, verdicts} from './ui';
import {arrange, connector, nodeKinds, scaleFor} from './graphLayout';
import type {Geometry, Network, Point, Scope} from './graphLayout';

export type View={id:string;depth:number;relation:string;zoom?:number};
const icons:Record<string,typeof FileText>={Source:FileText,Evidence:FileSearch,Finding:Lightbulb,Claim:MessageSquareQuote,Paragraph:BookOpen,Audit:ShieldCheck};
export const lineTone=(kind:string)=>kind==='contradicts'?'#b33c1c':kind==='supports'?'#0e7351':kind==='references'?'#405a99':kind==='derived_from'?'#716347':'#736d64';

// 卡片保留文件名、定位和原文节选，主张和审阅的完整内容在下方可选中复制。
export function labelOf(node:GraphNode,net:Network){
  const d=node.data;
  if(node.kind==='Audit'){
    const kind=({forward:'正向审阅',reverse:'反向审阅',global:'全局审阅'} as Record<string,string>)[d.kind]??'独立审阅';
    const target=String(d.target??'').replace(/^ch(\d+)(?:-p(\d+))?$/,(_,ch,p)=>'第 '+ch+' 章'+(p?'第 '+p+' 段':''));
    return target?kind+' · '+target:kind;
  }
  if(node.kind==='Evidence')return shortName(net.nodes.get(d.source_id)?.data.name??'原文')+' · '+d.location;
  return String(d.statement??d.quote??d.text??d.name??node.id);
}

// 标签跟随子卡片，长引线仍指向原始关系的终点。
const Connector=memo(function Connector({item,layout,prefix,choose,lit}:{item:Point;layout:Geometry;prefix:string;choose:(edge:GraphEdge)=>void;lit:boolean}){
  const {edge,paired}=item.step!;
  const {line,x,y}=connector(item,layout);
  const kind=edge.kind,marker='url(#'+prefix+kind+')';
  const labels=paired?[kind,'supports']:[kind];
  return <g data-end={item.id} className={'edge '+kind+(lit?' lit':'')} onClick={()=>choose(edge)}>
    <title>{labels.map(k=>relations[k]??k).join('、')} · 点击查看关系</title>
    <path d={line} fill="none" stroke="transparent" strokeWidth={18}/>
    <path d={line} fill="none" stroke={lineTone(kind)} strokeWidth={lit?3:2} strokeDasharray={kind==='depends_on'?'5 4':undefined}
      markerStart={edge.source===item.id?marker:undefined} markerEnd={edge.target===item.id?marker:undefined}/>
    {labels.map((key,i)=>{
      const label=relations[key]??key;
      const w=label.length*13+9;
      const labelY=y+(paired?i*24-12:0);
      return <g key={key} className={'edge-label '+key} transform={'translate('+x+' '+labelY+')'}>
        <rect x={-w/2} y={-11} width={w} height={22} stroke={lineTone(key)} fill="var(--sheet)"/>
        <text y={5} fontSize="13" textAnchor="middle" fontWeight="700" fill={lineTone(key)}>{label}</text>
      </g>;
    })}
  </g>;
});

// 鼠标拖动与键盘平移使用原生滚动坐标，触屏直接滑动，不拦截页面的正常滚轮。
function usePort(layout:Geometry,pivot:string,zoom:number,scopeKey:string){
  const port=useRef<HTMLDivElement>(null);
  const drag=useRef<{x:number;y:number;left:number;top:number}|null>(null);
  const [ends,setEnds]=useState({left:false,right:false,vertical:false});
  function edges(){
    const el=port.current!;
    const left=el.scrollLeft>2,right=el.scrollLeft+el.clientWidth<el.scrollWidth-2;
    const vertical=el.scrollHeight>el.clientHeight+2;
    setEnds(s=>s.left===left&&s.right===right&&s.vertical===vertical?s:{left,right,vertical});
  }
  function center(){
    const el=port.current!,node=layout.points.get(pivot)!;
    el.scrollLeft=Math.max(0,(node.x+node.w/2)*zoom-el.clientWidth/2);
    el.scrollTop=Math.max(0,(node.y+node.h/2)*zoom-el.clientHeight/2);
    edges();
  }
  const current=layout.points.get(pivot)!;
  useLayoutEffect(center,[pivot,scopeKey,layout.width,layout.height,zoom,current.x,current.y]);
  function start(e:PointerEvent<HTMLDivElement>){
    if(e.pointerType==='touch'||e.button!==0||(e.target as Element).closest('.node,.edge'))return;
    const el=e.currentTarget;
    const bounds=el.getBoundingClientRect();
    if(e.clientX-bounds.left>=el.clientWidth||e.clientY-bounds.top>=el.clientHeight)return;
    el.setPointerCapture(e.pointerId);
    drag.current={x:e.clientX,y:e.clientY,left:el.scrollLeft,top:el.scrollTop};
  }
  function pan(e:PointerEvent<HTMLDivElement>){
    const p=drag.current;
    if(!p)return;
    e.currentTarget.scrollLeft=p.left+p.x-e.clientX;
    e.currentTarget.scrollTop=p.top+p.y-e.clientY;
  }
  return {port,center,ends,handlers:{onScroll:edges,onPointerDown:start,onPointerMove:pan,onLostPointerCapture:()=>{drag.current=null;}}};
}

type CanvasProps={
  net:Network;pivot:GraphNode;scope:Scope;view:View;wide:boolean;changed:Set<string>;
  update:(v:Partial<View>)=>void;focus:(id:string)=>void;full:()=>void;back?:()=>void;directory:()=>void;read:()=>void;
};
// 大图中只重绘高亮路径上的卡片。保留来源、定位和摘要，完整内容仍可放大阅读。
type NodeProps=Pick<CanvasProps,'net'|'pivot'|'changed'|'read'|'focus'>&{pos:Point;lit:boolean;highlight:(id:string)=>void};
const NodeCard=memo(function NodeCard({pos,net,pivot,changed,lit,highlight,read,focus}:NodeProps){
  const n=net.nodes.get(pos.id)!,d=n.data;
  const main=n.id===pivot.id,Icon=icons[n.kind]??FileText;
  const text=labelOf(n,net);
  const flag=d.status==='stale'?'失效':changed.has(n.id)?'受影响':n.kind==='Claim'&&d.verdict?verdicts[d.verdict]:'';
  const attached=n.kind==='Evidence'&&pivot.id===d.source_id;
  const extra=n.kind==='Evidence'?d.preview:n.kind==='Audit'?d.reason:'';
  const short=n.kind==='Evidence'?shortName(net.nodes.get(d.source_id)?.data.name??'原文'):n.kind==='Source'?shortName(text):text;
  const location=n.kind==='Evidence'?d.location:'';
  return <button className={'node '+n.kind+(main?' pivot':pos.h<110?' compact-card':'')+(lit?' lit':'')}
    style={{left:pos.x,top:pos.y,width:pos.w,height:pos.h}} aria-label={nodeKinds[n.kind]+' '+text+(main?' · 放大阅读':'')}
    aria-current={main?'true':undefined} aria-haspopup={main?'dialog':undefined} data-node={n.id}
    title={main?'放大阅读 · '+text:text+(extra?'\n'+extra:'')}
    onPointerEnter={()=>highlight(n.id)} onPointerLeave={()=>highlight('')} onFocus={()=>highlight(n.id)} onBlur={()=>highlight('')}
    onClick={()=>main?read():focus(n.id)}>
    <span className="node-label"><Icon size={15}/>{nodeKinds[n.kind]}{flag&&<em className={d.verdict==='contradicted'||d.status==='stale'?'alert':''}>{flag}</em>}
      {location&&!attached&&!flag&&<em className="node-location">{location}</em>}
      {n.kind==='Source'&&/\.\w+$/.test(text)&&<em>{text.split('.').at(-1)?.toUpperCase()}</em>}
      {main&&<Maximize2 size={14} className="read-node"/>}</span>
    {attached?<span className="node-body split"><b>{location}</b><span>{extra||'暂无文字预览'}</span></span>:
      <span className={'node-body'+(extra?' split':'')}><b>{short}</b>{extra&&<span>{extra}</span>}</span>}
  </button>;
});

export function GraphCanvas({net,pivot,scope,view,wide,changed,update,focus,full,back,directory,read}:CanvasProps){
  const [size,resize]=useState({width:980,height:400});
  const root=useRef<HTMLDivElement>(null);
  const [edge,choose]=useState<GraphEdge>();
  const [hover,highlight]=useState('');
  const prefix='arrow'+useId().replace(/\W/g,'');
  const {width,height}=size;
  const {depth}=view;
  const layout=useMemo(()=>arrange(pivot.id,scope.paths.left,scope.paths.right,width,height),[pivot,scope,width,height]);
  const zoom=scaleFor(layout,width,height,view.zoom);
  const scopeKey=[view.relation,depth,wide].join('-');
  const {port,center,ends,handlers}=usePort(layout,pivot.id,zoom,scopeKey);
  const points=[...layout.points.values()];
  const markers=new Set(points.flatMap(p=>p.step?.paired?['contradicts','supports']:p.step?[p.step.edge.kind]:[]));
  const active=new Set<string>();
  for(let n=hover;n&&layout.points.has(n);n=layout.points.get(n)?.step?.parent??'')active.add(n);
  useLayoutEffect(()=>{
    const el=root.current!;
    function measure(){resize({width:Math.max(100,el.clientWidth),height:el.clientHeight});}
    const observer=new ResizeObserver(measure);
    measure();observer.observe(el);return ()=>observer.disconnect();
  },[]);
  useEffect(()=>{choose(undefined);highlight('');},[scopeKey,pivot.id]);
  const adjust=(n:number)=>update({zoom:Math.max(.5,Math.min(2,Math.round((zoom+n)*100)/100))});
  const reset=()=>{update({zoom:undefined});center();};
  const step=(n:number)=>update({depth:n});
  const label=(id:string)=>labelOf(net.nodes.get(id)!,net);
  return <section className="canvas" aria-label="关系画布">
    <div className="canvas-toolbar">
      <button className="icon" disabled={!back} onClick={back} title="上一节点" aria-label="上一节点"><ArrowLeft size={16}/></button>
      <button aria-pressed={depth===1} onClick={()=>step(1)}><GitFork size={15}/>单条证据链</button>
      <button onClick={()=>step(depth+1)} disabled={!scope.more||depth>=5}><Layers size={15}/>展开一层</button>
      {depth>1&&<button onClick={()=>step(depth-1)} title="收起一层" aria-label="收起一层"><Minus size={15}/>{depth} 层</button>}
      <button className="directory-trigger" onClick={directory}><ListTree size={16}/>关联目录 <b>{scope.steps.size}</b></button>
      <div className="push"/>
      <div className="zoom-panel">
        <button className="icon" onClick={()=>adjust(-.15)} disabled={zoom<=.5} title="缩小" aria-label="缩小"><Minus size={16}/></button>
        <small>{Math.round(zoom*100)}%</small>
        <button className="icon" onClick={()=>adjust(.15)} disabled={zoom>=2} aria-label="放大" title="放大"><Plus size={16}/></button>
        <button className="icon" title="适应画布并居中" onClick={reset} aria-label="自适应居中"><Focus size={16}/></button>
        <button className="icon" onClick={full} aria-label={wide?'退出全屏':'全屏展示'} title={wide?'退出全屏':'全屏展示'}>{wide?<Minimize2 size={16}/>:<Maximize2 size={16}/>}</button>
      </div>
    </div>
    <div className="network" ref={root} aria-label="所选结论的证据关系">
      <div ref={port} className="pan-port" tabIndex={0} aria-label="证据路径，用方向键平移，加减键缩放，数字 0 居中" {...handlers}
        onKeyDown={e=>{if(e.ctrlKey||e.metaKey)return;if(e.key==='+'||e.key==='=')adjust(.15);if(e.key==='-')adjust(-.15);if(e.key==='0')reset();}}>
        <div className="pan-space" style={{width:layout.width*zoom,height:layout.height*zoom}}>
          <div className={'graph-scene'+(active.size>1?' tracing':'')} style={{width:layout.width,height:layout.height,transform:'scale('+zoom+')'}}>
            <svg aria-hidden="true" width={layout.width} height={layout.height}>
              <defs>{[...markers].map(k=><marker key={k} id={prefix+k} markerUnits="userSpaceOnUse" markerWidth="9" markerHeight="10" refX="9" refY="5" orient="auto-start-reverse"><path fill={lineTone(k)} d="M0 0L9 5L0 10Z"/></marker>)}</defs>
              {points.filter(p=>p.step).map(p=><Connector key={p.id} item={p} layout={layout} prefix={prefix} choose={choose} lit={edge===p.step?.edge||active.has(p.id)}/>)}
            </svg>
            {points.map(pos=><NodeCard key={pos.id} pos={pos} net={net} pivot={pivot} changed={changed}
              lit={active.has(pos.id)} highlight={highlight} focus={focus} read={read}/>)}
          </div>
        </div>
      </div>
      {edge&&net.nodes.has(edge.source)&&net.nodes.has(edge.target)&&<div className="edge-description" role="status">
        <span>{excerpt(label(edge.source),31)} <b style={{color:lineTone(edge.kind)}}>{!view.relation&&net.mixed.has(edge)?'支持、反驳':relations[edge.kind]??edge.kind} →</b> {excerpt(label(edge.target),31)}</span>
        <button className="icon" aria-label="关闭关系说明" onClick={()=>choose(undefined)}><X size={15}/></button></div>}
    </div>
    <div className="path-footer" aria-live="polite">
      <span className="shown">当前展开 <b>{points.length}</b> 个节点</span>
      {scope.steps.size===0?<span>当前节点没有{view.relation?'这类':''}关系</span>:
        <div className="line-key">{[...markers].map(k=><span key={k}><i style={{borderColor:lineTone(k),borderStyle:k==='depends_on'?'dashed':'solid'}}/>{relations[k]??k}</span>)}</div>}
      <div className="push"/>
      {ends.left||ends.right||ends.vertical?<div className="pan-controls">
        {(ends.left||ends.right)&&<button className="icon" disabled={!ends.left} aria-label="向左查看路径" onClick={()=>port.current!.scrollBy({left:-width*.58})}><ArrowLeft size={15}/></button>}
        <span className="map-help"><ChevronsLeftRight size={15}/>{ends.vertical?'滚动或拖动查看 · 关联目录可定位':'拖动画布查看'}</span>
        {(ends.left||ends.right)&&<button className="icon" disabled={!ends.right} aria-label="向右查看路径" onClick={()=>port.current!.scrollBy({left:width*.58})}><ArrowRight size={15}/></button>}
      </div>:<span className="map-help">点击中心卡放大阅读{scope.steps.size>0?' · 点击其他节点追溯':''}</span>}
    </div>
  </section>;
}

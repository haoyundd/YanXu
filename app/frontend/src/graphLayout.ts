import type {Graph, GraphEdge, GraphNode} from './ui';

export const nodeKinds:Record<string,string>={Source:'材料',Evidence:'原文证据',Finding:'研究发现',Claim:'正文主张',Paragraph:'报告段落',Audit:'审阅记录'};
export type Side='left'|'right';
export type Step={id:string; parent:string; edge:GraphEdge; paired:boolean; side:Side; depth:number};
type Branch=Step[];
export type Scope={steps:Map<string,Step>; paths:Record<Side,Branch[]>; more:boolean};
export type Point={id:string;x:number;y:number;w:number;h:number;elbow?:number;portY?:number;trunk?:boolean;step?:Step};
export type Geometry={width:number;height:number;vertical:boolean;points:Map<string,Point>};
const ranks=Object.keys(nodeKinds);
const priority=['contradicts','supports','qualifies','derived_from','references'];
export function opposite(e:GraphEdge,id:string){return e.source===id?e.target:e.source;}

// 双向索引用于追溯，仍保存原边及其方向。缺少端点的旧档案不补造关系。
export function indexGraph(graph:Graph){
  const nodes=new Map(graph.nodes.map(n=>[n.id,n]));
  const links=new Map(graph.nodes.map(n=>[n.id,[] as GraphEdge[]]));
  const positive=new Set<string>();
  const key=(edge:GraphEdge)=>JSON.stringify([edge.source,edge.target]);
  const rank=(e:GraphEdge)=>priority.includes(e.kind)?priority.indexOf(e.kind):priority.length;
  for(const e of graph.edges){
    if(e.source===e.target||!nodes.has(e.source)||!nodes.has(e.target))continue;
    links.get(e.source)!.push(e);
    links.get(e.target)!.push(e);
    if(e.kind==='supports')positive.add(key(e));
  }
  // 原始标识按字符串排序会出现第 1、10、100 页相邻，材料内按实际位置自然排序。
  const byLocation=new Intl.Collator('zh-CN',{numeric:true});
  for(const [id,group] of links){
    const material=nodes.get(id)!.kind==='Source';
    const position=(e:GraphEdge)=>nodes.get(opposite(e,id))!.data.location??opposite(e,id);
    group.sort((a,b)=>rank(a)-rank(b)||(material?byLocation.compare(position(a),position(b)):0));
  }
  // 一段原文可能支持数值却反驳其归属，保留同一方向的两种判断。
  const mixed=new Set(graph.edges.filter(e=>e.kind==='contradicts'&&positive.has(key(e))));
  return {nodes,links,mixed};
}
export type Network=ReturnType<typeof indexGraph>;

// 按实际距离逐层追溯。每个节点只画一条最短路径，完整多重关系留在详情和目录。
// 单链默认附上原文所属材料。指定关系后严格沿该种边前进，不能混入其他边。
export function traceScope(net:Network,pivot:GraphNode,depth:number,relation:string,chain:boolean):Scope{
  const steps=new Map<string,Step>();
  const children=new Map<string,Step[]>();
  let more=false;
  let frontier=[pivot.id];
  for(let level=1;frontier.length;level++){
    const next:string[]=[];
    for(const parent of frontier){
      for(const edge of net.links.get(parent)??[]){
        if(relation&&edge.kind!==relation)continue;
        const id=opposite(edge,parent);
        if(id===pivot.id||steps.has(id))continue;
        const node=net.nodes.get(id)!;
        const sourceLink=chain&&!relation&&level===2&&edge.kind==='derived_from'&&
          net.nodes.get(parent)?.kind==='Evidence'&&node.kind==='Source';
        if(level>depth&&!sourceLink){more=true;continue;}
        const side=steps.get(parent)?.side??(ranks.indexOf(node.kind)<ranks.indexOf(pivot.kind)?'left':'right');
        const step:Step={id,parent,edge,side,depth:level,paired:!relation&&net.mixed.has(edge)};
        steps.set(id,step);
        if(!children.has(parent))children.set(parent,[]);
        children.get(parent)!.push(step);
        next.push(id);
      }
    }
    frontier=next;
  }
  // 大型材料通常只有右侧分支，将原文与依赖这份材料的审阅分开，便于分辨来源和审阅。
  const direct=children.get(pivot.id)??[];
  if(pivot.kind==='Source'&&direct.length>4&&direct.some(step=>net.nodes.get(step.id)?.kind==='Audit')){
    for(const step of steps.values()){
      if(step.depth===1&&net.nodes.get(step.id)?.kind==='Evidence')step.side='left';
      if(step.depth>1)step.side=steps.get(step.parent)!.side;
    }
  }
  // 叶子路径按原文顺序连续展开，子树之间保持相对顺序。
  function branches(side:Side){
    const paths:Branch[]=[];
    function visit(step:Step,path:Branch){
      const next=[...path,step],group=children.get(step.id);
      if(group)for(const child of group)visit(child,next);
      else paths.push(next);
    }
    for(const root of direct)if(root.side===side)visit(root,[]);
    return paths;
  }
  return {steps,paths:{left:branches('left'),right:branches('right')},more};
}

// 每个深度只登记一次节点，同一父节点的子项保持相邻，避免共享路径重复占位。
function levels(paths:Branch[]){
  const columns:Step[][]=[];
  const seen=new Set<string>();
  for(const path of paths)for(const step of path){
    if(seen.has(step.id))continue;
    seen.add(step.id);
    (columns[step.depth-1]??=[]).push(step);
  }
  return columns;
}

// 窄屏沿原有分支顺序向下阅读，左侧预留引线通道。视口高度固定，长图可在画布内连续滚动。
function verticalTree(pivot:string,paths:Branch[],width:number,height:number):Geometry{
  const points=new Map<string,Point>();
  const margin=Math.max(10,Math.floor((width-482)/2));
  const indent=Math.min(14,Math.max(4,Math.floor((width-239)/4)));
  const core=119,row=89;
  let y=12;
  points.set(pivot,{id:pivot,x:margin,y,w:width-margin*2,h:core});
  y+=core+18;
  for(const path of paths)for(const step of path){
    if(points.has(step.id))continue;
    const x=margin+61+(step.depth-1)*indent;
    points.set(step.id,{id:step.id,x,y,w:width-margin-x,h:row,step});
    y+=row+14;
  }
  return {width,height:Math.max(height,y),vertical:true,points};
}

type Layer={items:Step[];double:boolean;gap:number;stack?:Step};
const minCard=158,minMain=210,margin=14,minRow=78,rowGap=14,minScale=.84;
const rowsOf=(l:Layer)=>l.stack?2.5:l.double?(l.items.length+1)/2:l.items.length;
function layer(items:Step[]):Layer{
  // 四字关系也要在卡片外完整显示。
  const long=items.some(s=>['qualifies','background','context','candidate','citation','review','finding','selected'].includes(s.edge.kind));
  return {items,double:false,gap:long?90:64};
}

// 仅将同层末端横向错开。远列的连线穿过近列行间的空隙，不借用相邻节点作中转。
export function arrange(pivot:string,left:Branch[],right:Branch[],width:number,height:number):Geometry{
  if(width<680)return verticalTree(pivot,[...left,...right],width,height);
  const sides=[levels(left).map(layer),levels(right).map(layer)];
  const layers=()=>sides.flat();
  const minWidth=()=>2*margin+minMain+layers().reduce((n,l)=>n+(minCard+l.gap)*(l.double?2:1)+(l.double?58:0),0);
  const capacity=Math.max(3,Math.floor((height-10)/114));
  const tails=sides.flatMap(side=>side.slice(-1)).sort((a,b)=>b.items.length-a.items.length);
  for(const tail of tails){
    if(tail.items.length<=capacity)continue;
    // 来源单链竖排，给对侧的多条平级关系留出更宽的分叉区域。
    const single=sides.find(side=>side.length===2&&side[1]!==tail&&side.every(l=>l.items.length===1)
      &&side[1].items[0].edge.kind==='derived_from');
    if(single)single[0].stack=single.pop()!.items[0];
    tail.double=true;
    // 若加列后仍不能整图适配，优先保证原有宽度，避免又横滚又竖滚。
    const minHeight=Math.max(...layers().map(rowsOf))*(minRow+rowGap)+10;
    if(minWidth()>width&&(minWidth()*minScale>width||minHeight*minScale>height))tail.double=false;
  }
  const all=layers();
  const slots=all.reduce((n,l)=>n+(l.double?2:1),1);
  const room=Math.max(0,width-minWidth());
  const extra=Math.min(110,Math.floor(room*.68/slots));
  const gapExtra=slots>1?Math.min(75,Math.floor((room-extra*slots)/(slots-1))):0;
  const box=minCard+extra,main=minMain+extra,core=174;
  const span=(l:Layer)=>(box+l.gap+gapExtra)*(l.double?2:1)+(l.double?58:0);
  const sizes=sides.map(side=>side.reduce((n,l)=>n+span(l),0));
  const w=Math.max(width,minWidth());
  const x=Math.round((w-main+sizes[0]-sizes[1])/2);
  // 优先保留字号。行高只压缩到两行摘要，更多内容沿同一张画布平移查看。
  const units=Math.max(1,...all.map(rowsOf));
  const row=Math.min(110,Math.max(minRow,Math.floor((height-10)/units)-rowGap));
  const h=Math.max(height,all.some(l=>l.stack)?346:core+32,Math.ceil(units*(row+rowGap)+10));
  const points=new Map<string,Point>();
  points.set(pivot,{id:pivot,x,y:Math.round((h-core)/2),w:main,h:core});
  sides.forEach((side,index)=>{
    const sign=index===0?-1:1;
    let start=index===0?x:x+main;
    for(const l of side){
      const pitch=Math.min(186,(h-10)/rowsOf(l));
      const gap=l.gap+gapExtra;
      const near=start+sign*(gap+(l.double?58:0))-(sign===1?0:box);
      const elbow=near+(sign===1?0:box)-sign*(l.gap-17);
      const stepSize=l.double?pitch/2:pitch;
      l.items.forEach((step,i)=>{
        const px=near+(l.double&&i%2?sign*(box+gap):0);
        const dy=l.stack?104:(i-(l.items.length-1)/2)*stepSize;
        const ph=l.stack?110:row;
        points.set(step.id,{id:step.id,x:px,y:Math.round((h-ph)/2+dy),w:box,h:ph,step,elbow});
      });
      if(l.stack){
        const step=l.stack;
        points.set(step.id,{id:step.id,x:near,y:Math.round((h-110)/2-104),w:box,h:110,step});
      }
      // 按同一父节点的实际子项数均分箭头位置，避免顶端和底端的箭头挤在一起。
      for(let first=0;first<l.items.length;){
        const parent=points.get(l.items[first].parent)!;
        let end=first+1;
        while(end<l.items.length&&l.items[end].parent===parent.id)end++;
        const count=end-first;
        const spacing=Math.min(44,(parent.h-26)/Math.max(1,count-1));
        for(let k=first;k<end;k++){
          const item=points.get(l.items[k].id)!;
          item.trunk=count>16;
          item.portY=parent.y+parent.h/2+(k-first-(count-1)/2)*spacing;
        }
        first=end;
      }
      start+=sign*span(l);
    }
  });
  return {width:w,height:h,vertical:false,points};
}

// 从父节点到子节点计算路径；原边若指向父节点，绘制时只换箭头端点，方向与审阅数据一致。
export function connector(p:Point,layout:Geometry){
  const parent=layout.points.get(p.step!.parent)!;
  const cy=p.y+p.h/2,py=parent.y+parent.h/2;
  if(layout.vertical){
    const x=p.x-51,top=parent.y+parent.h;
    const start=parent.step?`M${parent.x} ${top-14} H${x}`:`M${x} ${top}`;
    return {line:`${start} V${cy-9} Q${x} ${cy} ${x+9} ${cy} H${p.x}`,x:p.x-32,y:cy};
  }
  if(p.x===parent.x){
    const x=p.x+p.w/2;
    return {line:`M${x} ${parent.y} V${p.y+p.h}`,x,y:(parent.y+p.y+p.h)/2};
  }
  const sign=p.x>parent.x?1:-1;
  const from=parent.x+(sign===1?parent.w:0),to=p.x+(sign===1?0:p.w);
  const bend=p.elbow!;
  const mid=(from+bend)/2;
  // 超过一屏的远端路径沿列间通道转弯，避免数百条长曲线叠成色带。
  const distant=p.trunk||Math.abs(cy-py)>420;
  const start=p.trunk?py:p.portY!;
  const line=distant
    ?`M${from} ${start} H${mid} V${cy} H${to}`
    :`M${from} ${start} C${mid} ${start} ${mid} ${cy} ${bend} ${cy} H${to}`;
  const distance=Math.min(45,Math.abs(to-from)/2,Math.abs(to-bend)/2+5);
  return {line,x:to-sign*distance,y:cy};
}

// 仅在略微缩小就能看全时自动适配。特大图保留可读字号，手动缩放优先。
export function scaleFor(layout:Geometry,width:number,height:number,manual?:number){
  if(manual)return manual;
  const fit=Math.floor(Math.min(width/layout.width,height/layout.height)*100)/100;
  return !layout.vertical&&fit>=minScale?Math.min(1,fit):1;
}

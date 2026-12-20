// 正文切片以 Unicode 码点计数，与 Python 的 len 和切片保持一致。
type Row=Record<string,any>;

export function intersect(item:Row,start:number,end:number){
  const right=item.end??item.start+Array.from(item.text??'').length;
  return item.start<end&&right>start;
}

// 同时切分跨行、引文、重叠主张和正文搜索。每个原字符只输出一次。
export function segments(text:string,citations:Row[],claims:Row[],query:string,selected?:Row){
  const chars=Array.from(text);
  const limits=new Set([0,chars.length]);
  const clips:Row[]=[];
  for(const c of citations){
    const end=c.start+Array.from(c.text).length;
    if(c.start<0||end>chars.length||chars.slice(c.start,end).join('')!==c.text)continue;
    limits.add(c.start);limits.add(end);clips.push({...c,end});
  }
  for(const c of [...claims,...(selected?[selected]:[])]){
    if(c.start!=null&&c.end<=chars.length&&c.start>=0){limits.add(c.start);limits.add(c.end);}
  }
  const hits:{start:number;end:number}[]=[];
  if(query){
    const target=Array.from(query);
    for(let i=0;i+target.length<=chars.length;i++){
      if(chars.slice(i,i+target.length).join('').toLowerCase()!==query.toLowerCase())continue;
      limits.add(i);limits.add(i+target.length);hits.push({start:i,end:i+target.length});i+=target.length-1;
    }
  }
  const sorted=[...limits].sort((a,b)=>a-b);
  return sorted.slice(1).map((end,i)=>{
    const start=sorted[i];
    return {text:chars.slice(start,end).join(''),start,end,claims:claims.filter(c=>intersect(c,start,end)),
      cites:clips.filter(c=>c.end===end),hit:hits.some(c=>intersect(c,start,end)),
      selected:!!selected&&intersect(selected,start,end)};
  });
}

// 从段首到端点克隆可见正文并剔除 UI，避免引文编号、按钮和 UTF-16 代理对造成定位漂移。
export function offsetOf(body:HTMLElement,node:Node,offset:number){
  const range=document.createRange();
  range.setStart(body,0);range.setEnd(node,offset);
  const content=range.cloneContents();
  content.querySelectorAll('[data-ui]').forEach(n=>n.remove());
  return Array.from(content.textContent??'').length;
}

export function paragraphIndex(report:Row|null){
  const result=new Map<string,{content:Row;chapter:string;index:number}>();
  for(const chapter of report?.chapters??[]){
    chapter.paragraphs.forEach((p:Row,index:number)=>result.set(p.paragraph_id,{content:p,chapter:chapter.title,index:index+1}));
  }
  return result;
}

// 引文和研究依据的变化独立统计，不会把审阅状态号变化显示成正文修改。
export function compareReports(before:Row,after:Row){
  const a=paragraphIndex(before),b=paragraphIndex(after);
  return [...new Set([...a.keys(),...b.keys()])].map(id=>{
    const x=a.get(id),y=b.get(id);
    const changes=[];
    if(!x||!y)changes.push(x?'删除':'新增');
    else{
      if(x.chapter!==y.chapter)changes.push('章节');
      if(x.content.text!==y.content.text)changes.push('正文');
      if(JSON.stringify(x.content.citations)!==JSON.stringify(y.content.citations))changes.push('引文');
      if(JSON.stringify(x.content.finding_ids)!==JSON.stringify(y.content.finding_ids))changes.push('研究关联');
    }
    return {id,x,y,changes};
  }).filter(diff=>diff.changes.length>0);
}

// 只比较段落正文。长段先裁去公共前后缀，剩余文本过长时整段标色，限制内存与耗时。
export function textDiff(before:string,after:string){
  const a=Array.from(before),b=Array.from(after);
  let start=0,end=0;
  while(start<a.length&&start<b.length&&a[start]===b[start])start++;
  while(start+end<Math.min(a.length,b.length)&&a[a.length-1-end]===b[b.length-1-end])end++;
  const x=a.slice(start,a.length-end),y=b.slice(start,b.length-end);
  type Run={changed:boolean;text:string};
  const left:Run[]=[],right:Run[]=[];
  function append(runs:Run[],text:string,changed=false){
    if(!text)return;
    const last=runs.at(-1);
    if(last?.changed===changed)last.text+=text;
    else runs.push({changed,text});
  }
  const both=(s:string)=>{append(left,s);append(right,s);};
  both(a.slice(0,start).join(''));
  if(!x.length||!y.length||x.length*y.length>350000){
    append(left,x.join(''),true);append(right,y.join(''),true);
  }else{
    // 以最长公共子序列对齐，中文、数字及补充平面字符都按完整码点显示。
    const width=y.length+1;
    const table=new Uint32Array((x.length+1)*width);
    for(let i=x.length-1;i>=0;i--)for(let j=y.length-1;j>=0;j--){
      const k=i*width+j;
      table[k]=x[i]===y[j]?1+table[k+width+1]:Math.max(table[k+width],table[k+1]);
    }
    let i=0,j=0;
    while(i<x.length||j<y.length){
      const k=i*width+j;
      if(i<x.length&&j<y.length&&x[i]===y[j]){both(x[i++]);j++;}
      else if(i<x.length&&(j===y.length||table[k+width]>=table[k+1]))append(left,x[i++],true);
      else append(right,y[j++],true);
    }
  }
  both(a.slice(a.length-end).join(''));
  return {left,right};
}

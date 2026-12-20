import {excerpt} from './ui';

// 在命中词两侧截取上下文，避免把长文件开头误当成搜索结果。
export function preview(text:string,term:string){
  const start=text.toLowerCase().indexOf(term.toLowerCase());
  if(!term||start<0)return excerpt(text,170);
  return <>{start>42?'…':''}{text.slice(Math.max(0,start-42),start)}<mark>{text.slice(start,start+term.length)}</mark>{excerpt(text.slice(start+term.length),115)}</>;
}

// 仅按校验过的 Unicode 字符区间高亮，保留同一原文块中其他相同字面值。
export function Highlight({text,start,end,query}:{text:string;start?:number;end?:number;query?:string}){
  if(query&&start==null){
    const n=text.toLowerCase().indexOf(query.toLowerCase());
    if(n>=0){start=Array.from(text.slice(0,n)).length;end=start+Array.from(query).length;}
  }
  if(start==null||end==null||end<=start)return <>{text}</>;
  const chars=Array.from(text);
  return <>{chars.slice(0,start).join('')}<mark>{chars.slice(start,end).join('')}</mark>{chars.slice(end).join('')}</>;
}

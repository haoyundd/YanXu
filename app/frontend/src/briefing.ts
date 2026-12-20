import type {Global, Overview, Row, Source} from './ui';

export type Passage = {
  evidence_id:string; source_id:string; source_name:string; location:string;
  quote?:string; start?:number; end?:number; relation?:string;
};
export type Paragraph = {id:string; chapter:string; title:string; number:number; text:string; citations:Passage[]; findings:string[]};
export type Judgment = {
  id:string; paragraph:Paragraph; text:string; reason:string; verdict:string;
  evidence:Passage[]; numbers:Row[]; literal:boolean;
};
export type Chapter = {id:string; title:string; paragraphs:Paragraph[]};
export type CoverageCell = {source:Source; chapter:Chapter; cited:Paragraph[]; gap?:Row};
export type BriefIndex = ReturnType<typeof buildIndex>;
export type Step='study'|'coverage'|'claim'|'graph'|'impact'|'delivery';
export type SectionProps={
  d:Overview; index:BriefIndex; root:string; claim?:Judgment; body:Row;
  go:Global['go']; open:(ref:Passage)=>void; step:(name:Step,node?:string)=>void;
};

// 依据登记的材料标识解析来源，未知坐标保留为未定位，不能把文件名相似当成同一份材料。
export function locatePassage(id:string,locations:Record<string,Row>,sources:Source[]):Passage{
  const location=locations[id];
  const source=location?.source_id?sources.find(s=>s.source_id===location.source_id):
    sources.find(s=>id.startsWith(s.source_id+':'));
  return {evidence_id:id,source_id:location?.source_id??source?.source_id??'',
    source_name:location?.source_name??source?.name??'未定位材料',location:location?.location??'查看原文'};
}

// Python 证据坐标按 Unicode 码点计数。回查时核实原文一致后才能标色。
export function exactSpan(text:string,ref:Pick<Passage,'quote'|'start'|'end'>){
  const {start,end,quote}=ref;
  if(!quote||start==null||end==null||!Number.isInteger(start)||!Number.isInteger(end)||start<0||end<=start)return;
  const chars=Array.from(text);
  if(end<=chars.length&&chars.slice(start,end).join('')===quote)return {start,end};
}

// 正文引用与审阅依据分别建索引，同一段多处引用同一来源时，覆盖矩阵只计一段。
export function buildIndex(d:Overview,body:Row,review:Row){
  const locations=body.locations??{};
  const allSources=d.corpus.sources;
  const sources=allSources.filter(s=>s.role==='reference');
  const sourceIds=new Set(sources.map(s=>s.source_id));
  const resolve=(id:string)=>locatePassage(id,locations,allSources);
  const chapters:Chapter[]=(body.report?.chapters??[]).map((ch:Row)=>({
    id:ch.chapter_id,title:ch.title,
    paragraphs:(ch.paragraphs??[]).map((p:Row,i:number)=>{
      const ids:string[]=(p.citations??[]).flatMap((c:Row)=>c.evidence_ids??[]);
      return {id:p.paragraph_id,chapter:ch.chapter_id,title:ch.title,number:i+1,text:p.text??'',
        citations:[...new Set(ids)].filter(Boolean).map(resolve),findings:p.finding_ids??[]};
    })
  }));
  const paragraphs=chapters.flatMap(ch=>ch.paragraphs);
  const byId=new Map(paragraphs.map((p,i)=>[p.id,{p,i}]));
  const columns=chapters.map(chapter=>sources.map((source):CoverageCell=>({
    source,chapter,cited:chapter.paragraphs.filter(p=>p.citations.some(c=>c.source_id===source.source_id)),
    gap:(d.coverage?.missing??[]).find((g:Row)=>g.target===chapter.id&&g.missing?.includes(source.name))
  })));
  const cited=new Set(paragraphs.flatMap(p=>p.citations.map(c=>c.source_id)).filter(id=>sourceIds.has(id)));
  const seen=new Set<string>();
  const claims:Judgment[]=[];
  for(const record of Object.values<Row>(review.audits??{})){
    const paragraph=byId.get(record.target)?.p;
    if(record.kind!=='forward'||record.status!=='current'||!paragraph)continue;
    for(const c of record.claims??[]){
      if(!c.claim_id||seen.has(c.claim_id)||c.status==='stale')continue;
      seen.add(c.claim_id);
      const evidence:Passage[]=(c.evidence??[]).filter((e:Row)=>!!e.evidence_id).map((e:Row)=>({
        ...resolve(e.evidence_id),quote:e.quote,start:e.start,end:e.end,relation:e.relation
      }));
      claims.push({id:c.claim_id,paragraph,text:c.quote||c.statement||'',literal:!!exactSpan(paragraph.text,c),
        verdict:c.verdict||'pending',reason:c.reason??'',evidence,numbers:c.numeric_results??[]});
    }
  }
  // 优先打开同时具有正反依据的争议句，再按正文顺序排列，同一版本每次展示保持稳定。
  const priority=(c:Judgment)=>c.verdict==='contradicted'?
    (c.evidence.some(e=>e.relation==='supports')&&c.evidence.some(e=>e.relation==='contradicts')?0:1):
    ['unsupported','insufficient','needs_human','not_verifiable'].includes(c.verdict)?2:
    c.verdict==='qualified'||c.verdict==='limited'?3:4;
  claims.sort((a,b)=>priority(a)-priority(b)||byId.get(a.paragraph.id)!.i-byId.get(b.paragraph.id)!.i);
  return {chapters,paragraphs,claims,sources,sourceIds,columns,cited,resolve};
}

// 研究发现只与明确登记过该发现的段落联动，不能由题名相似或同章关系猜测支持。
export function claimsForFinding(index:BriefIndex,findingId?:string){
  return findingId?index.claims.filter(c=>c.paragraph.findings.includes(findingId)):[];
}

// 只计算当前正审登记的直接关系。候选、背景及双向图边都不能算作独立支持。
export function dependency(e:Passage,index:BriefIndex){
  return index.sourceIds.has(e.source_id)&&['supports','contradicts','qualifies'].includes(e.relation??'');
}
export function simulate(index:BriefIndex,focus:Passage,scope:'passage'|'source'){
  const affected=(e:Passage)=>scope==='source'?!!focus.source_id&&e.source_id===focus.source_id:
    e.evidence_id===focus.evidence_id;
  const citations=index.paragraphs.filter(p=>p.citations.some(affected));
  const changes=index.claims.flatMap(claim=>{
    const direct=claim.evidence.filter(e=>dependency(e,index));
    const removed=direct.filter(affected);
    if(!removed.length)return [];
    const supports=new Set(direct.filter(e=>e.relation==='supports').map(e=>e.evidence_id));
    const left=new Set(supports);
    for(const e of removed)left.delete(e.evidence_id);
    const roles=[...new Set(removed.map(e=>e.relation!))];
    return [{claim,before:supports.size,after:left.size,roles,losesAll:supports.size>0&&!left.size}];
  });
  const impacted=new Set(changes.map(c=>c.claim.paragraph.id));
  return {changes,citations,paragraphs:impacted.size,lost:changes.filter(c=>c.losesAll).length,
    remaining:changes.filter(c=>c.before>c.after&&c.after>0).length,
    other:changes.filter(c=>c.before===c.after).length};
}

// 两次读取间若应用提交了新一版，阻止混用旧正文和新审阅。
export function sameSnapshot(d:Overview,...items:Row[]){
  return items.every(x=>x.revision===d.revision&&x.report_revision===d.report_revision);
}

// 支持按数字、正文、判断理由或原文筛选。只检索本次快照，不把搜索词写入地址。
export function findClaims(claims:Judgment[],filter:string,query:string){
  const word=query.trim().toLowerCase();
  return claims.filter(c=>(filter==='all'||(filter==='numeric'?c.numbers.length>0:judgmentGroup(c)===filter))&&
    (!word||[c.text,c.reason,c.paragraph.title,...c.evidence.flatMap(e=>[e.quote,e.source_name,e.location])]
      .some(x=>x?.toLowerCase().includes(word))));
}

// 每条主张按审阅结论只进入一组，数值检查可能一条多项，另在数值弹窗统计。
export const judgmentGroups=[
  {id:'supported',name:'原文支持',values:['supported']},
  {id:'qualified',name:'有限定',values:['qualified','limited']},
  {id:'uncertain',name:'待核实',values:['unsupported','insufficient','not_verifiable','needs_human']},
  {id:'contradicted',name:'存在反证',values:['contradicted']},
  {id:'other',name:'其他',values:[]}
];
export function judgmentGroup(c:Judgment){
  return judgmentGroups.find(g=>g.values.includes(c.verdict))?.id??'other';
}
export function chapterJudgments(index:BriefIndex){
  function group(id:string,title:string,claims:Judgment[]){
    const totals:Record<string,number>={};
    for(const c of claims){
      const key=judgmentGroup(c);
      totals[key]=(totals[key]??0)+1;
    }
    return {id,title,claims,totals};
  }
  return [group('','全部章节',index.claims),...index.chapters.map((ch,i)=>
    group(ch.id,(i+1)+' · '+ch.title,index.claims.filter(c=>c.paragraph.chapter===ch.id)))];
}

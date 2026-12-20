/** 本机离线回归。样例只用于验证索引、版本边界和展示计算，不作为科研成果。 */
import test from 'node:test';
import assert from 'node:assert/strict';
import {buildIndex, chapterJudgments, claimsForFinding, dependency, exactSpan, findClaims, sameSnapshot, simulate} from '../app/frontend/src/briefing.ts';
import {textDiff} from '../app/frontend/src/reading.ts';

const ref=(evidence_id,relation='supports')=>({evidence_id,relation,quote:'原文 3.2'});
const a=ref('src:a:p1'),a2=ref('src:a:p2'),b=ref('src:b:r1');
const base={revision:42,report_revision:6};
const overview={...base,corpus:{sources:[
  {source_id:'src:a',name:'样本甲.pdf',role:'reference'},
  {source_id:'src:b',name:'样本乙.xlsx',role:'reference'},
  {source_id:'src:x',name:'要求.docx',role:'requirements'}
]},coverage:{missing:[{target:'c2',mode:'all_of',missing:['样本乙.xlsx']}]}};
const body={...base,locations:{'src:a:p1':{source_id:'src:a',source_name:'样本甲.pdf',location:'第 1 页'}},
  report:{chapters:[{chapter_id:'c1',title:'研究问题',paragraphs:[
    {paragraph_id:'p1',text:'😀证据甲',finding_ids:['f1'],citations:[{evidence_ids:['src:a:p1','src:a:p2']},{evidence_ids:['src:a:p1','src:x:p2']}]},
    {paragraph_id:'p2',text:'乙',citations:[{evidence_ids:['src:a:p2','src:b:r1']}]}
  ]},{chapter_id:'c2',title:'待补充',paragraphs:[{paragraph_id:'p3',text:'没有引文'}]}]}};
const claim=(id,evidence,verdict='supported')=>({claim_id:id,evidence,verdict,quote:'证据',start:1,end:3,reason:'注意计量单位'});
const record=(target,claims)=>({kind:'forward',status:'current',target,claims});
const review={...base,audits:{
  now:record('p1',[claim('c1',[a,a,a2]),{...claim('c2',[a,b]),numeric_results:[{status:'pass'}]},
    claim('c3',[a,ref('src:b:r1','contradicts')],'contradicted'),claim('c4',[ref('src:a:p1','candidate'),b]),
    claim('c5',[ref('src:a:p1','contradicts'),b],'qualified')]),
  second:record('p2',[claim('c6',[ref('src:a:p1','qualifies')]),claim('c7',[a,ref('src:x:p2'),ref('bad')])]),
  duplicate:record('p1',[claim('c1',[a])]),
  stale:{...record('p1',[claim('retired',[a])]),status:'stale'},
  staleClaim:record('p2',[{...claim('retired-2',[a]),status:'stale'}]),
  reverse:{...record('p1',[claim('chapter',[b])]),kind:'reverse'},
  deleted:record('gone',[claim('removed',[b])])
}};
const index=buildIndex(overview,body,review);

test('章节覆盖按段落和来源去重，文件名缺项只标记规则指向的单元格',()=>{
  assert.deepEqual(index.columns.map(col=>col.map(cell=>cell.cited.length)),[[2,1],[0,0]]);
  assert.equal(index.cited.size,2);
  assert.equal(index.sources.length,2);
  assert.equal(index.columns[1][0].gap,undefined);
  assert.deepEqual(index.columns[1][1].gap.missing,['样本乙.xlsx']);
  assert.equal(index.resolve('src:a:p2').source_name,'样本甲.pdf');
  assert.equal(index.resolve('src:ab:p1').source_id,'');
});
test('排除过期审阅、反审、已删除段落与重复登记，优先展示并存正反依据的主张',()=>{
  assert.equal(index.claims.length,7);
  assert.equal(index.claims[0].id,'c3');
  assert.equal(index.claims[0].literal,true);
  assert.equal(index.claims.find(c=>c.id==='c7').literal,false);
  assert.equal(claimsForFinding(index,'f1').length,5);
  assert.equal(claimsForFinding(index,'f2').length,0);
  assert.equal(claimsForFinding(index).length,0);
});
test('单块模拟按不同原文块计支持数，正文引用与正审依赖分别计数',()=>{
  const original=JSON.stringify(index.claims);
  const v=simulate(index,index.resolve('src:a:p1'),'passage');
  assert.equal(v.paragraphs,2);
  assert.equal(v.changes.length,6);
  assert.deepEqual([v.lost,v.remaining,v.other],[2,2,2]);
  assert.deepEqual(v.citations.map(p=>p.id),['p1']);
  assert.equal(v.changes.some(x=>x.claim.id==='c4'),false);
  const one=v.changes.find(x=>x.claim.id==='c1');
  assert.deepEqual([one.before,one.after],[2,1]);
  assert.equal(JSON.stringify(index.claims),original);
});
test('撤下整份材料不把同源的其他段落算成剩余支持，不把反驳算成支持',()=>{
  const v=simulate(index,index.resolve('src:a:p1'),'source');
  assert.deepEqual([v.lost,v.remaining,v.other],[3,1,2]);
  assert.equal(v.citations.length,2);
  assert.equal(v.changes.find(x=>x.claim.id==='c5').losesAll,false);
  assert.equal(v.changes.find(x=>x.claim.id==='c6').before,0);
  assert.equal(dependency({...index.resolve('bad'),relation:'supports'},index),false);
  assert.equal(dependency({...index.resolve('src:x:p2'),relation:'supports'},index),false);
});
test('一个原文块有多个关系时支持只计一次，保留其他关系',()=>{
  const c=claim('mix',[a,ref(a.evidence_id,'contradicts'),a]);
  const x=buildIndex(overview,body,{audits:{r:record('p1',[c])}});
  const v=simulate(x,index.resolve(a.evidence_id),'passage');
  assert.equal(v.changes.length,1);
  assert.deepEqual(v.changes[0].roles,['supports','contradicts']);
  assert.deepEqual([v.changes[0].before,v.changes[0].after],[1,0]);
});
test('字段联合筛选支持整句、数值、材料名与判断理由',()=>{
  assert.deepEqual(findClaims(index.claims,'numeric','3.2').map(c=>c.id),['c2']);
  assert.equal(findClaims(index.claims,'qualified','乙.XLSX').length,1);
  assert.equal(findClaims(index.claims,'contradicted','计量单位').length,1);
  assert.equal(findClaims(index.claims,'all','无此材料').length,0);
  assert.equal(findClaims(index.claims,'uncertain','').length,0);
});
test('章节目录的结论分类互斥且完整，空章节及旧版未识别判断不会被漏掉',()=>{
  const rows=chapterJudgments(index);
  assert.deepEqual(rows.map(r=>r.claims.length),[7,7,0]);
  assert.deepEqual(rows[0].totals,{contradicted:1,qualified:1,supported:5});
  const extra=buildIndex(overview,body,{audits:{f:record('p3',[claim('x',[],'other_kind'),claim('y',[],'insufficient')])}});
  assert.deepEqual(chapterJudgments(extra)[2].totals,{other:1,uncertain:1});
});
test('正文版本与任务修订号都要一致，旧版和无报告任务允许空索引',()=>{
  assert.equal(sameSnapshot(overview,body,review),true);
  assert.equal(sameSnapshot(overview,body,{...review,revision:43}),false);
  assert.equal(sameSnapshot(overview,{...body,report_revision:5},review),false);
  const empty=buildIndex({...overview,corpus:{sources:[]}},{report:null},{audits:{}});
  assert.deepEqual([empty.sources,empty.claims,empty.columns],[[],[],[]]);
});
test('不能错标同词其他出现位置或越界的 Unicode 坐标',()=>{
  const text='甲😀甲乙';
  assert.deepEqual(exactSpan(text,{quote:'甲',start:2,end:3}),{start:2,end:3});
  assert.equal(exactSpan(text,{quote:'甲',start:1,end:2}),undefined);
  assert.equal(exactSpan(text,{quote:'乙',start:3,end:20}),undefined);
  assert.equal(exactSpan(text,{quote:'乙',start:-1,end:4}),undefined);
});
test('差异高亮不改原文，支持重复数值、换行、增删、补充平面字符与超长段落',()=>{
  for(const [a,b] of [['甲😀3.2\n乙3.2','甲😀3.8\n乙3.2'],['机理','机理'],['','新增'],['删除',''],['同😀尾','同🐟尾'],['甲'.repeat(12000),'乙'.repeat(12000)]]){
    const {left,right}=textDiff(a,b);
    assert.equal(left.map(x=>x.text).join(''),a);
    assert.equal(right.map(x=>x.text).join(''),b);
    assert.equal([...left,...right].some(x=>x.changed),a!==b);
  }
  assert.equal(textDiff('成本 3.2','成本 3.8').left.find(x=>x.changed).text,'2');
});

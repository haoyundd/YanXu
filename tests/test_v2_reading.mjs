/** 用 Node 自带测试覆盖 Unicode 分段、重叠引文和修订差异。DOM 端点另由 Edge 实测。 */
import test from 'node:test';
import assert from 'node:assert/strict';
import {segments, compareReports, paragraphIndex} from '../app/frontend/src/reading.ts';

test('按码点精确定位跨行重复数字，不把引文按钮加入正文',()=>{
  const body='室内😀3秒\n室外3秒';
  const result=segments(body,[{start:3,text:'3秒'},{start:8,text:'3秒'}],
    [{start:0,end:5,claim_id:'a'},{start:6,end:10,claim_id:'b'}],'3秒',{start:8,end:10});
  assert.equal(result.map(r=>r.text).join(''),body);
  assert.deepEqual(result.filter(r=>r.hit).map(r=>r.start),[3,8]);
  assert.deepEqual(result.filter(r=>r.selected).map(r=>r.claims[0].claim_id),['b']);
  assert.deepEqual(result.flatMap(r=>r.cites).map(c=>c.end),[5,10]);
});

test('重叠主张、同端点引文、英文搜索与失效坐标分别处理',()=>{
  const body='AaBb后续';
  const result=segments(body,[{start:0,text:'AaBb'},{start:2,text:'Bb'},{start:2,text:'错误'},{start:8,text:'后续'}],
    [{start:0,end:3},{start:2,end:4}],'ab');
  assert.equal(result.map(r=>r.text).join(''),body);
  assert.equal(result.find(r=>r.start===2).claims.length,2);
  assert.equal(result.find(r=>r.end===4).cites.length,2);
  assert.equal(result.filter(r=>r.hit).map(r=>r.text).join(''),'aB');
});

test('只改引文、研究关联和正文分别计入差异，单独的审阅状态变化不算改稿',()=>{
  const p=(id,more={})=>({paragraph_id:id,text:'不变',citations:[{evidence_ids:['a']}],finding_ids:['f1'],...more});
  const paper=rows=>({chapters:[{title:'范围',paragraphs:rows}]});
  const old=paper(['a','b','c','d','e'].map(id=>p(id)));
  const newer=paper([p('a',{audit:'current'}),p('b',{citations:[{evidence_ids:['b']}]}),
    p('c',{finding_ids:['f2']}),p('d',{text:'有变化'}),p('f')]);
  assert.equal(paragraphIndex(newer).get('c').index,3);
  assert.deepEqual(compareReports(old,newer).map(i=>[i.id,...i.changes]),
    [['b','引文'],['c','研究关联'],['d','正文'],['e','删除'],['f','新增']]);
  assert.deepEqual(compareReports(old,old),[]);
});

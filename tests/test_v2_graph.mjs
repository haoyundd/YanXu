/** 不依赖浏览器或模型。用真实的边方向覆盖密集材料、冲突关系、增量展开和窄屏布局。 */
import assert from 'node:assert/strict';
import test from 'node:test';
import {arrange,connector,indexGraph,scaleFor,traceScope} from '../app/frontend/src/graphLayout.ts';

function fixture(){
  const graph={nodes:[],edges:[]};
  function add(id,kind){const node={id,kind,data:{}}; graph.nodes.push(node);return node;}
  function link(source,target,kind='depends_on'){graph.edges.push({source,target,kind});}
  const pivot=add('q','Claim');
  for(const [i,k] of ['supports','contradicts'].entries()){
    add('s'+i,'Source');add('e'+i,'Evidence');
    link('e'+i,'s'+i,'derived_from');link('q','e'+i);link('e'+i,'q',k);
  }
  add('p','Paragraph');add('a','Audit');
  link('q','p');link('q','p','derived_from');link('a','q');
  return {graph,pivot,add,link};
}

test('主张的两类依据同时可见，附上真正的材料，优先显示明确判断，不反转依赖方向',()=>{
  const {graph,pivot}=fixture();
  const net=indexGraph(graph),scope=traceScope(net,pivot,1,'',true);
  assert.equal(scope.steps.size,6);
  const {left,right}=scope.paths;
  assert.deepEqual(left.map(path=>path.map(x=>x.id)),[['e1','s1'],['e0','s0']]);
  assert.equal(left[0][0].edge.kind,'contradicts');
  assert.equal(left[1][0].edge.kind,'supports');
  assert.deepEqual(right.map(path=>path[0].edge.kind),['derived_from','depends_on']);
  assert.equal(scope.steps.get('a').edge.source,'a');
  assert.equal(net.links.get('q').length,7);
  assert.equal(scope.more,false);
});

test('同一证据同时支持和反驳，筛选后不会把其他类型带入视图',()=>{
  const {graph,pivot,link}=fixture();
  link('e1','q','supports');
  link('missing','q','supports');
  link('q','q','supports');
  const net=indexGraph(graph);
  assert.equal(traceScope(net,pivot,1,'',true).steps.get('e1').paired,true);
  for(const kind of ['supports','contradicts']){
    const filtered=traceScope(net,pivot,1,kind,true);
    assert.equal(filtered.steps.size,kind==='supports'?2:1);
    for(const item of filtered.steps.values()){
      assert.equal(item.paired,false);
      assert.equal(item.edge.kind,kind);
      assert.equal(item.edge.target,pivot.id);
    }
  }
});

test('305 页材料和 35 条审阅全部在连续画布中，缩窄和放大不丢失任何卡片',()=>{
  const {graph,add,link}=fixture();
  const source=add('volume','Source');
  for(let i=0;i<340;i++){
    const n=add('part'+i,i<305?'Evidence':'Audit');
    if(i<305)n.data.location='第'+(305-i)+'页';
    link(n.id,source.id,i<305?'derived_from':'depends_on');
  }
  const scope=traceScope(indexGraph(graph),source,1,'',true);
  assert.equal(scope.paths.left.length,305);
  assert.equal(scope.paths.right.length,35);
  assert.equal(scope.paths.left[0][0].id,'part304');
  assert.equal(scope.paths.left[9][0].id,'part295');
  assert.equal(scope.paths.left.at(-1)[0].id,'part0');
  for(const width of [345,910,1400]){
    const layout=arrange('volume',scope.paths.left,scope.paths.right,width,560);
    assert.equal(layout.points.size,341);
    assert.equal(scaleFor(layout,width,560),1);
    for(const id of scope.steps.keys())assert.ok(layout.points.has(id));
    assert.ok(layout.height>560);
    if(width>=680)assert.match(connector(layout.points.get('part0'),layout).line,/ V/);
  }
});

test('展开后每个可达节点都有通向焦点的真实路径；共享依赖、环和重复边不会复制卡片',()=>{
  const {graph,pivot,link,add}=fixture();
  for(let i=0;i<22;i++){
    const n=add('peer'+i,'Evidence');link('a',n.id);link('p',n.id,'references');
    link(n.id,'s0','derived_from');link('a',n.id);
  }
  const net=indexGraph(graph);
  assert.equal(traceScope(net,pivot,1,'',true).more,true);
  for(const depth of [2,3,4,5]){
    const scope=traceScope(net,pivot,depth,'',false);
    const reached=new Set([pivot.id]);
    for(const branch of [...scope.paths.left,...scope.paths.right]){
      let parent=pivot.id;
      for(const step of branch){
        assert.equal(step.parent,parent);
        assert.ok(graph.edges.includes(step.edge));
        assert.deepEqual(new Set([parent,step.id]),new Set([step.edge.source,step.edge.target]));
        assert.ok(step.depth<=depth);
        reached.add(step.id);parent=step.id;
      }
    }
    assert.equal(reached.size,29);
    assert.equal(scope.steps.size,28);
  }
});

test('从窄屏到大屏：节点不重叠、不超出图面，全部路径成链',()=>{
  const {graph,pivot,link,add}=fixture();
  for(let i=0;i<17;i++){
    const n=add('claim'+i,'Claim');link('a',n.id);
    link('e0',n.id,'supports');
    const sibling=add('audit'+i,'Audit');link(sibling.id,'p');
  }
  const net=indexGraph(graph);
  for(const [w,h] of [[264,512],[340,512],[660,512],[680,386],[812,410],[1138,414],[1230,600],[1700,840]]){
    for(const depth of [1,2,4]){
      const {steps,paths}=traceScope(net,pivot,depth,'',depth===1);
      const layout=arrange('q',paths.left,paths.right,w,h);
      if(w>=1138&&depth<=2)assert.equal(layout.width,w);
      assert.equal(layout.vertical,w<680);
      assert.equal(layout.points.size,steps.size+1);
      const points=[...layout.points.values()];
      for(const p of points){
        assert.ok(p.w>=158&&p.h>=(layout.vertical?89:78));
        assert.ok(p.x>=0&&p.y>=0&&p.x+p.w<=layout.width&&p.y+p.h<=layout.height);
        if(p.step){
          assert.ok(layout.points.has(p.step.parent));
          const edge=connector(p,layout);
          assert.doesNotMatch(edge.line,/undefined|NaN/);
          assert.ok(Number.isFinite(edge.x)&&Number.isFinite(edge.y));
        }
        for(const q of points)if(p!==q){
          assert.ok(p.x+p.w+10<=q.x||q.x+q.w+10<=p.x||p.y+p.h+10<=q.y||q.y+q.h+10<=p.y);
        }
      }
    }
  }
});

// 模拟官方 A 首条研究发现的真实结构，近列与远列均是同级子节点。
test('十条右侧依赖同时可见；长线处于卡片间隙，箭头方向及父节点不变',()=>{
  const {graph,add,link}=fixture();
  const focus=add('f','Finding');
  link('e0','f','supports');
  for(let i=0;i<10;i++){
    const n=add('tail'+i,i<7?'Audit':i<9?'Claim':'Paragraph');
    link(n.id,'f');
  }
  const {paths}=traceScope(indexGraph(graph),focus,1,'',true);
  for(const [width,height] of [[1139,516],[1221,516],[1447,621],[1670,801],[930,520]]){
    const layout=arrange('f',paths.left,paths.right,width,height);
    const zoom=scaleFor(layout,width,height);
    assert.equal(layout.points.size,13);
    assert.equal(zoom,width>=1139?1:Math.floor(width/layout.width*100)/100);
    assert.ok(layout.height*zoom<=height&&layout.width*zoom<=width);
    const items=[...layout.points.values()].filter(p=>p.id.startsWith('tail'));
    const columns=new Set(items.map(p=>p.x));
    assert.equal(columns.size,2);
    assert.equal(new Set(items.map(p=>p.portY)).size,10);
    for(const p of items){
      assert.equal(p.step.parent,focus.id);
      assert.equal(p.step.edge.target,focus.id);
      const edge=connector(p,layout);
      assert.ok(edge.x+18<p.x);
      const y=p.y+p.h/2;
      for(const q of items)if(q.x<p.x){
        assert.ok(p.elbow<q.x);
        assert.ok(y<q.y-4||y>q.y+q.h+4);
        assert.ok(edge.x-18>q.x+q.w);
      }
    }
  }
});

test('自动适配能放下的图，特大图和手机不强行缩小，手动缩放优先',()=>{
  const scene={width:1200,height:600,vertical:false};
  assert.equal(scaleFor(scene,1110,600),.92);
  assert.equal(scaleFor(scene,1110,600,1.3),1.3);
  assert.equal(scaleFor({...scene,height:13000},1200,600),1);
  assert.equal(scaleFor({...scene,vertical:true},1110,600),1);
});

test('没有邻接项时仍可阅读中心节点，筛选空集不引入虚构路径',()=>{
  const {graph,pivot}=fixture();
  const net=indexGraph(graph),empty=traceScope(net,pivot,3,'background',false);
  assert.equal(empty.steps.size,0);
  assert.equal(empty.more,false);
  assert.deepEqual(empty.paths,{left:[],right:[]});
  assert.equal(arrange(pivot.id,[],[],800,388).points.size,1);
});

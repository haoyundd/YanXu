// 审阅列表是当前稿的只读视图。归组只影响展示，原始问题和审阅裁决都保留。
type Row = Record<string, any>;
export type ReviewGroup = {
  key:string; target:string; location:string; quote:string; claims:Row[]; issues:Row[];
};

// 只解释宿主已登记的查证策略。历史记录缺少策略信息时保持原有展示。
export function reviewPlanLabel(plan?:Row){
  if(!plan)return '';
  const modes:Record<string,string>={direct:'随稿原文核对',compare:'对照核查',investigate:'扩展取证'};
  const names:Record<string,string>={absence:'材料缺失断言',comparison:'比较或归属',quantity:'数值',multiple_sources:'多来源',incomplete:'原文待补读'};
  const signals=(plan.signals??[]).map((key:string)=>names[key]).filter(Boolean);
  return [modes[plan.mode],signals.join('、')].filter(Boolean).join(' · ');
}

export const problemNames:Record<string,string> = {
  semantic_contradicted:'原文反驳', numeric_fail:'数值核验失败', semantic_unsupported:'原文不支持',
  semantic_insufficient:'证据不足', semantic_needs_human:'需人工判断', semantic_not_verifiable:'无法验证', missing_limitation:'缺少限定条件',
  numeric_undetermined:'数值待核实', uncited_fact:'事实未标来源', unreviewed_citation:'引文尚未核查',
  analysis_basis_missing:'分析缺少依据', reverse_issue:'存在关键遗漏', global_issue:'全篇一致性问题',
  required_sources:'缺少指定来源', minimum_length:'篇幅不足', citation_span:'引文位置有误',
  citation_evidence:'引文依据不可用', missing_finding:'研究依据已变化', unreadable_material:'原件无法完整读取',
  required_chapters:'章节不符合要求', empty_body:'缺少章节正文', duplicate_report_id:'章节或段落标识重复',
};

// 反证与明确失败优先，其次是证据和归属问题。数值待核实不代表已判错。
function priority(issue:Row){
  if(issue.code==='semantic_contradicted')return 0;
  if(issue.code==='numeric_fail')return 1;
  if(issue.code==='numeric_undetermined')return 3;
  return 2;
}

// 保留检查器对同一原句的全部记录，避免把详情中再次投影的同一批问题计入两次。
export function reviewGroups(report:Row|null, audits:Row[], errors:Row[], issues:Row[]){
  const included=new Set(errors.map(item=>JSON.stringify(item)));
  const all=[...errors,...issues.filter(item=>!included.has(JSON.stringify(item)))];
  const problems=all.filter(item=>!['work_pending','missing_report'].includes(item.code));
  const locations=new Map<string,{label:string,paragraph:Row}>();
  for(const chapter of report?.chapters??[]){
    (chapter.paragraphs??[]).forEach((paragraph:Row,index:number)=>{
      locations.set(paragraph.paragraph_id,{label:chapter.title+' · 第 '+(index+1)+' 段',paragraph});
    });
  }
  const claims=new Map<string,Row>();
  for(const record of audits){
    if(record.status!=='current'||record.kind!=='forward')continue;
    for(const claim of record.claims??[])claims.set(claim.claim_id,claim);
  }
  const groups=new Map<string,ReviewGroup>();
  for(const [index,issue] of problems.sort((a,b)=>priority(a)-priority(b)).entries()){
    const target=issue.target??issue.paragraph_id??'';
    const location=locations.get(target);
    const claim=claims.get(issue.claim_id);
    // 历史记录有时只有引文起点。起点重叠时不猜是哪一条来源。
    const candidates=issue.code==='unreviewed_citation'
      ? location?.paragraph.citations?.filter((item:Row)=>item.start===issue.start) : undefined;
    const citation=candidates?.length===1?candidates[0]:undefined;
    // 同值数字或相同措辞出现在别处时不得合并。没有坐标的旧记录按原条目单列。
    const key=claim&&target&&Number.isInteger(claim.start)&&Number.isInteger(claim.end)
      ? JSON.stringify([target,claim.start,claim.end]) : 'issue-'+index;
    let group=groups.get(key);
    if(!group){
      group={key,target,location:location?.label||(target==='report'?'全文':target||'全文'),
        quote:claim?.quote??citation?.text??(typeof issue.claim==='string'?issue.claim:''),claims:[],issues:[]};
      groups.set(key,group);
    }
    group.issues.push(citation?{...issue,evidence_ids:citation.evidence_ids}:issue);
    if(claim&&!group.claims.includes(claim))group.claims.push(claim);
  }
  return {groups:[...groups.values()],problems,pending:all.find(item=>item.code==='work_pending')};
}

// 一句话可能既有反证又有数值问题。切换分类时先展示命中的判断，仍可查看同处其他意见。
export function matchingGroups(groups:ReviewGroup[],code:string){
  if(!code)return groups;
  return groups.filter(group=>group.issues.some(item=>item.code===code)).map(group=>{
    const ids=new Set(group.issues.filter(item=>item.code===code).map(item=>item.claim_id));
    return {...group,claims:[...group.claims].sort((a,b)=>Number(ids.has(b.claim_id))-Number(ids.has(a.claim_id)))};
  });
}

// 变更影响是修订时的快照。完成补审后，用实际的审阅状态区分已重审和仍待复审。
export function reviewImpact(impact:Row, audits:Row[],report:Row|null){
  const valid=new Set<string>();
  if(report)valid.add('global:report');
  for(const chapter of report?.chapters??[]){
    valid.add('reverse:'+chapter.chapter_id);
    for(const paragraph of chapter.paragraphs??[])valid.add('forward:'+paragraph.paragraph_id);
  }
  const status=new Map(audits.map(item=>[item.kind+':'+item.target,item.status]));
  const affected:string[]=impact.stale_audits??[];
  // 连续修订会覆盖上次快照。旧的未完成项仍算待复审，已删段落不再产生待办。
  const pending=[...valid].filter(id=>status.get(id)==='stale');
  const completed=affected.filter(id=>valid.has(id)&&status.get(id)==='current').length;
  return {affected:affected.length,completed,pending,reused:(impact.reused_audits??[]).length};
}

// 旧主张仍可追溯，但只有其所属审阅仍有效时，才能作为当前稿的支持依据。
export function staleClaims(audits:Row[]){
  const ids=new Set<string>();
  for(const audit of audits){
    if(audit.status==='stale')for(const claim of audit.claims??[])ids.add(claim.claim_id);
  }
  return ids;
}

// 呈现优先级和问题性质只用于工作台，不参与科研门控判定。
export function nature(issue:Row){
  if(['input_count','invalid_spec','invalid_span','partial_quantity','numeric_binding_missing'].includes(issue.detail?.code))
    return {rank:2,name:'核验输入',label:'核验格式待修',action:'重新绑定输入量与原文位置，复算后再判断数值。'};
  if(issue.code==='semantic_contradicted')
    return {rank:0,name:'事实与归属',label:'原文反证',action:'逐条核对原文和发言主体，纠正归属或改写冲突陈述。'};
  if(issue.code==='numeric_fail')
    return {rank:0,name:'数值核验',label:'核验未通过',action:'核对量值、单位和统计口径后再修改数字。'};
  if(['global_issue','reverse_issue','required_sources','unreviewed_citation'].includes(issue.code))
    return {rank:issue.code==='unreviewed_citation'?2:1,name:'审阅覆盖',label:problemNames[issue.code],action:'补查遗漏的原始材料，核实后再补引或申请复审。'};
  if(issue.code==='numeric_undetermined')
    return {rank:1,name:'数值核验',label:'数值待核实',action:'核对原表单位、时间和计算条件，补齐可复算输入。'};
  return {rank:['missing_limitation','analysis_basis_missing'].includes(issue.code)?2:issue.severity==='advisory'?3:1,
    name:'证据与表达',label:problemNames[issue.code]??issue.code,action:'补充直接依据或收窄结论，写明成立条件和适用范围。'};
}

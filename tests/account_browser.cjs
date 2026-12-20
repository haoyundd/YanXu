// 三个隔离的浏览器会话走登录和业务流程。所有凭据只在测试进程内生成，不写入文件和日志。
const {chromium}=require(process.env.RESEARCH_PLAYWRIGHT_PATH||'playwright');
const assert=require('node:assert/strict');
const {randomBytes}=require('node:crypto');
const path=require('node:path');
const fs=require('node:fs');
const {YX_BASE:base,YX_DIR:dir,YX_SETUP:setup,YX_OUT:output}=process.env;
const key=()=>randomBytes(22).toString('hex');
const personal=key(),manager=key(),member=key();
const button=(page,name)=>page.getByRole('button',{name,exact:true}).first();
const field=(page,name)=>page.locator('input[name="'+name+'"]');
const snap=(page,name)=>page.screenshot({path:path.join(output,name+'.png')});
const errors=[];
let phase='启动';
function step(label){phase=label;console.log(label);}
function watch(page){
  page.setDefaultTimeout(12000);
  page.on('pageerror',e=>errors.push(e.name));
  page.on('request',req=>{if(/^https?:/.test(req.url())&&new URL(req.url()).origin!==base)errors.push('external request');});
}
async function fits(page,name){
  const ok=await page.evaluate(()=>[document.documentElement,...document.querySelectorAll('.entry-page,.entry-window,.entry-fields,.account-admin,.app-main,.personal-center,.member-row,.account-stats')]
    .every(e=>e.scrollWidth<=e.clientWidth+2));
  assert.ok(ok,'horizontal overflow: '+name);
}
async function login(page,user,password){
  await field(page,'name').fill(user);
  await field(page,'password').fill(password);
  const result=page.waitForResponse(r=>r.url()===base+'/api/auth/login');
  await button(page,'登录').click();
  assert.equal((await result).status(),200,'登录请求未通过');
}
// 用测试目录内的同步标记等到模型实际进入调用，不依赖固定的机器速度。
async function marker(name){
  const end=Date.now()+25000;
  while(!fs.existsSync(path.join(dir,name))){
    if(Date.now()>end)throw Error('未观察到模型调用 '+name);
    await new Promise(r=>setTimeout(r,75));
  }
}
async function finished(page,tid){
  // 用同一个已登录会话轮询，保留作出终态判断的那次回执，避免页面导航打断等待。
  let view,previous;
  const end=Date.now()+100000;
  do{
    const result=await page.request.get(base+'/api/workspace/'+tid);
    assert.equal(result.status(),200);
    view=await result.json();
    if(view.task.status!==previous)console.log('研究状态',view.task.status,view.task.error_type||'');
    previous=view.task.status;
    if(!['ready','queued','running','pausing','cancelling'].includes(previous))break;
    await page.waitForTimeout(500);
  }while(Date.now()<end);
  assert.equal(view.task.status,'completed','离线研究未完成');
  assert.ok(view.task.usage.tokens>0);
  return view;
}
// 同时检查口令和各类一次性码都未写入页面地址、持久缓存或会话缓存。
async function privateBrowser(page,values){
  const saved=await page.evaluate(()=>location.href+JSON.stringify(localStorage)+JSON.stringify(sessionStorage));
  assert.ok(values.every(v=>!saved.includes(v)),'前端缓存中出现敏感内容');
}
async function run(){
  assert.ok(/^http:\/\/127\.0\.0\.1:\d+$/.test(base)&&setup&&dir&&output,'只能通过 account_browser.py 启动');
  const browser=await chromium.launch({headless:true});
  try{
    const a=await browser.newContext({viewport:{width:1380,height:870},acceptDownloads:true});
    const owner=await a.newPage();watch(owner);
    const admin=await browser.newPage({viewport:{width:1310,height:820}});watch(admin);
    const alt=await browser.newPage({viewport:{width:390,height:844}});watch(alt);
    step('首次设置与恢复码');
    await owner.goto(base);
    await field(owner,'admin').waitFor();
    await fits(owner,'setup');await snap(owner,'01-setup');
    await owner.setViewportSize({width:360,height:795});await fits(owner,'setup-mobile');
    await snap(owner,'01-setup-mobile');
    await owner.setViewportSize({width:1380,height:870});
    for(const [name,value] of Object.entries({code:setup,admin:'manager',admin_password:manager,personal:'researcher',personal_password:personal})){
      await field(owner,name).fill(value);
    }
    await button(owner,'创建账号并关联历史记录').click();
    await button(owner,'我已保存').waitFor();
    assert.equal(await owner.locator('.one-code code').count(),2);
    await button(owner,'我已保存').click();
    await field(owner,'name').waitFor();
    await fits(owner,'login');await snap(owner,'02-login');
    step('管理员开通账号和追加额度');
    await admin.goto(base);await login(admin,'manager',manager);
    await button(admin,'新增账号').click();
    await field(admin,'name').fill('guest');
    await button(admin,'创建并生成激活码').click();
    const code=await admin.locator('.one-code code').innerText();
    await button(admin,'完成').click();
    const row=admin.locator('.member-row').filter({hasText:'guest'});
    await button(row,'追加额度').click();
    await admin.locator('dialog input[type=number]').fill('750000');
    await button(admin,'确认追加额度').click();
    await row.getByText('750,000',{exact:false}).first().waitFor();
    await fits(admin,'admin');await snap(admin,'03-admin');
    await admin.setViewportSize({width:375,height:804});
    await fits(admin,'admin-mobile');await snap(admin,'03-admin-mobile');
    await admin.setViewportSize({width:1310,height:820});
    step('窄屏激活与登录');
    await alt.goto(base);
    await button(alt,'激活账号').waitFor();await fits(alt,'login-mobile');await snap(alt,'02-login-mobile');
    await button(alt,'激活账号').click();
    for(const [name,value] of Object.entries({name:'guest',code,password:member,confirm:member})){
      await field(alt,name).fill(value);
    }
    await button(alt,'激活账号').click();
    const recovery=await alt.locator('.one-code code').innerText();
    await button(alt,'我已保存').click();await login(alt,'guest',member);
    await button(alt,'打开个人中心').click();
    await alt.locator('.balance-summary').getByText('750,000',{exact:true}).waitFor();
    await fits(alt,'personal-mobile');await snap(alt,'04-profile-mobile');
    step('桌面研究账号上传、预算与启动');
    await login(owner,'researcher',personal);
    await button(owner,'新建研究').click();
    await owner.locator('input[type=file]').setInputFiles(path.join(dir,'sample.docx'));
    await button(owner,'下一步').click();
    await owner.locator('dialog input[maxlength="200"]').fill('测量记录');
    await owner.locator('dialog textarea').fill('核对原始记录。');
    await owner.locator('dialog input[type=number]').fill('100');
    await button(owner,'下一步').click();
    assert.equal(await owner.getByLabel('单项研究预算',{exact:true}).inputValue(),'3000000');
    await owner.getByLabel('单项研究预算',{exact:true}).fill('2500000');
    await snap(owner,'05-budget');
    await button(owner,'创建并解析').click();
    await button(owner,'调整预算').click();
    await owner.locator('dialog input[type=number]').fill('2700000');
    await button(owner,'保存预算').click();
    await owner.locator('.research-budget').getByText('2,700,000',{exact:true}).waitFor();
    const tid=owner.url().match(/task\/([a-f0-9]{32})/)[1];
    const original=owner.url();
    await button(owner,'启动研究').click();
    await button(owner,'确认启动研究').click();
    step('运行中退出、撤销事件流与离线继续');
    await marker('model-started');
    const running=await (await a.request.get(base+'/api/workspace/'+tid)).json();
    assert.equal(running.task.status,'running');
    await owner.evaluate(async id=>{
      const response=await fetch('/api/tasks/'+id+'/events');
      if(!response.ok)throw Error('无法打开进度连接');
      const reader=response.body.getReader();
      await reader.read();
      window.streamClosed=false;
      void (async()=>{while(!(await reader.read()).done){}window.streamClosed=true;})();
    },tid);
    await button(owner,'打开个人中心').click();
    await button(owner,'退出登录').click();
    await button(owner,'登录').waitFor();
    await owner.waitForFunction(()=>window.streamClosed);
    assert.equal((await a.request.get(base+'/api/tasks/'+tid+'/events')).status(),401);
    fs.writeFileSync(path.join(dir,'continue'),'');
    await marker('next-call');
    assert.equal((await a.request.get(base+'/api/workspace/'+tid)).status(),401);
    await login(owner,'researcher',personal);
    step('独立审阅、报告预览与下载');
    const view=await finished(owner,tid);
    assert.equal(view.task.run_id,running.task.run_id);
    await owner.goto(base+'/#/task/'+tid+'/overview');
    await owner.reload();
    const download=owner.getByRole('link',{name:'下载 Word',exact:true}).first();
    await download.waitFor();
    const file=owner.waitForEvent('download');await download.click();await (await file).saveAs(path.join(dir,'download.docx'));
    await snap(owner,'06-report');
    step('助手解读和个人共享额度');
    if(await button(owner,'打开研序助手').isVisible())await button(owner,'打开研序助手').click();
    await owner.getByLabel('本轮用模型').check();
    await owner.getByLabel('向研序提问',{exact:true}).fill('等待时间');
    await button(owner,'发送提问').click();
    await owner.getByText('原件注明室内。',{exact:true}).first().waitFor();
    const quota=(await (await a.request.get(base+'/api/auth/session')).json()).quota;
    assert.equal(quota.chat,106);
    assert.equal(quota.research,view.task.usage.tokens);
    assert.equal(quota.available,3000000-view.task.usage.tokens-106);
    const members=(await (await admin.request.get(base+'/api/admin/users')).json()).users;
    assert.deepEqual(members.find(m=>m.name==='researcher').quota,quota);
    await button(owner,'收起研序助手').click();
    await button(owner,'阅读报告').click();
    await owner.getByText(/这份记录所讨论的测量/).first().waitFor();
    for(const p of [admin,alt]){
      const response=await p.request.get(base+'/api/workspace/'+tid+'/download');
      assert.equal(response.status(),404);
    }
    await button(owner,'打开个人中心').click();
    await owner.locator('.balance-summary').waitFor();
    await fits(owner,'personal');await snap(owner,'04-profile');
    step('窄屏独立上传、查看进度、下载和数据隔离');
    await button(alt,'新建研究').click();
    await alt.locator('input[type=file]').setInputFiles(path.join(dir,'sample.docx'));
    await button(alt,'下一步').click();
    await alt.locator('dialog input[maxlength="200"]').fill('第二组测量');
    await alt.locator('dialog input[type=number]').fill('100');
    await button(alt,'下一步').click();
    assert.equal(await alt.getByLabel('单项研究预算',{exact:true}).inputValue(),'750000');
    await fits(alt,'mobile-budget');
    await button(alt,'创建并解析').click();
    await button(alt,'启动研究').click();
    await button(alt,'确认启动研究').click();
    const second=alt.url().match(/task\/([a-f0-9]{32})/)[1];
    const secondView=await finished(alt,second);
    assert.notEqual(second,tid);
    assert.notEqual(secondView.task.run_id,view.task.run_id);
    await alt.goto(base+'/#/task/'+second+'/overview');
    await alt.reload();
    const mobileLink=alt.getByRole('link',{name:'下载 Word',exact:true}).first();
    await mobileLink.waitFor();await fits(alt,'mobile-report');await snap(alt,'06-report-mobile');
    const mobileFile=alt.waitForEvent('download');
    await mobileLink.click();await (await mobileFile).saveAs(path.join(dir,'mobile.docx'));
    await button(alt,'阅读报告').click();
    await alt.getByText(/这份记录所讨论的测量/).first().waitFor();
    assert.equal((await a.request.get(base+'/api/workspace/'+second+'/report')).status(),404);
    await privateBrowser(owner,[personal,manager,setup]);
    await privateBrowser(admin,[manager,code]);
    await privateBrowser(alt,[code,recovery,member]);
    step('换号、退出、旧标签页与账号停用');
    const old=await a.newPage();watch(old);await old.goto(original);
    await old.getByRole('heading',{name:'测量记录',exact:true}).first().waitFor();
    await button(owner,'退出登录').click();
    await button(old,'登录').waitFor();
    assert.equal(await old.getByText('测量记录',{exact:true}).count(),0);
    // 模拟登录页长时间停留导致匿名验证过期，两个标签页仍应能换号。
    await a.clearCookies({name:/^yx_init_/});
    await login(owner,'guest',member);
    await owner.locator('.app-main').waitFor();
    assert.ok(!(await owner.locator('body').innerText()).includes('测量记录'));
    await owner.goBack();await owner.waitForTimeout(180);
    assert.ok(!(await owner.locator('body').innerText()).includes('测量记录'));
    await button(admin,'刷新账号列表').click();
    await row.getByText('已启用',{exact:true}).waitFor();
    await button(row,'停用').click();
    await button(admin,'确认停用账号').click();
    await row.getByText('已停用',{exact:true}).waitFor();
    await alt.bringToFront();
    await button(alt,'登录').waitFor({timeout:18000});
    await button(row,'启用').click();await button(admin,'确认启用账号').click();
    await row.getByText('已启用',{exact:true}).waitFor();
    step('找回、换领恢复码和更改密码');
    await button(alt,'忘记密码').click();
    const changed=key(),again=key();
    for(const [name,value] of Object.entries({name:'guest',code:recovery,password:changed,confirm:changed})){
      await field(alt,name).fill(value);
    }
    await button(alt,'重置密码').click();await button(alt,'我已保存').click();
    await login(alt,'guest',changed);await button(alt,'打开个人中心').click();
    await button(alt,'换领恢复码').click();
    await field(alt,'current').fill(changed);await button(alt,'确认换领').click();
    await button(alt,'我已保存').click();await button(alt,'修改密码').click();
    await field(alt,'current').fill(changed);await field(alt,'new').fill(again);await field(alt,'confirm').fill(again);
    await button(alt,'确认修改').click();await button(alt,'我已保存').click();
    await login(alt,'guest',again);await button(alt,'打开个人中心').click();
    const expected=(750000-secondView.task.usage.tokens).toLocaleString('en-US');
    await alt.locator('.balance-summary').getByText(expected,{exact:true}).waitFor();
    await privateBrowser(alt,[changed,again,member,recovery]);
    assert.deepEqual(errors,[]);
    console.log('OK 浏览器测试已通过，未发起任何外部网络请求');
  }finally{await browser.close();}
}
run().catch(e=>{console.error('失败环节',phase,e.name,(e.message||'').split('\\n')[0],e.stack?.split('\\n').filter(l=>l.includes('account_browser.cjs')).slice(0,2));process.exitCode=1;});

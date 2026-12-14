const $=s=>document.querySelector(s);
const $$=s=>[...document.querySelectorAll(s)];

let currentPlan=null;
let transactions=[];
let currentUser=null;
let previewCycleKey=null;
let previewPlanVersion=null;
let authMode='login';

const esc=value=>String(value??'').replace(/[&<>"']/g,character=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[character]));
const fmt=n=>new Intl.NumberFormat('en-NG',{style:'currency',currency:'NGN',maximumFractionDigits:0}).format(n||0);
const dateFmt=s=>new Intl.DateTimeFormat('en-NG',{dateStyle:'medium',timeStyle:'short'}).format(new Date(s));

function toast(message,error=false){
  const el=$('#toast');
  el.textContent=message;
  el.className=`toast show${error?' error':''}`;
  setTimeout(()=>el.className='toast',3500);
}

async function api(url,options={}){
  const res=await fetch(url,{
    headers:{'Content-Type':'application/json',...(options.headers||{})},
    ...options
  });
  let data={};
  try{data=await res.json()}catch{}
  if(res.status===401){
    showAuth();
    throw new Error('Please sign in to continue.');
  }
  if(!res.ok)throw new Error(data.error||'Something went wrong');
  return data;
}

function showAuth(){
  $('#appShell').classList.add('hidden');
  $('#authView').classList.remove('hidden');
}

function showApp(){
  $('#authView').classList.add('hidden');
  $('#appShell').classList.remove('hidden');
}

function setView(view){
  $$('.view').forEach(x=>x.classList.add('hidden'));
  $(`#${view}View`).classList.remove('hidden');
  $$('.nav-item').forEach(x=>x.classList.toggle('active',x.dataset.view===view));
  if(view==='history')renderHistory();
}

function initials(name){
  return String(name||'PS').split(/\s+/).filter(Boolean).slice(0,2).map(x=>x[0]).join('').toUpperCase()||'PS';
}

function renderProfile(){
  if(!currentUser)return;

  const name=esc(currentUser.name||'PaySplit user');
  const email=esc(currentUser.email||'Demo workspace');

  $('#profileName').textContent=name;
  $('#profileEmail').textContent=email;
  $('#menuUserName').textContent=name;
  $('#profileInitials').textContent=initials(currentUser.name);

  // Administrator navigation is visible only to admin accounts.
  const adminLink=$('#adminNavLink');
  if(adminLink){
    adminLink.classList.toggle('hidden',currentUser.role!=='admin');
  }
}

function renderPlan(){
  if(!currentPlan)return;
  $('#planNameDisplay').textContent=currentPlan.name;
  $('#salaryStat').textContent=fmt(currentPlan.salary);
  $('#heroRemaining').textContent=fmt(currentPlan.remaining_balance);
  $('#allocatedStat').textContent=fmt(currentPlan.total_allocated);
  $('#remainingStat').textContent=fmt(currentPlan.remaining_balance);
  $('#coverageLabel').textContent=`${currentPlan.allocation_percent}%`;
  $('#coverageBar').style.width=`${currentPlan.allocation_percent}%`;
  $('.progress').setAttribute('aria-valuenow',currentPlan.allocation_percent);
  $('#frequencyLabel').textContent=currentPlan.frequency;

  const deg=currentPlan.allocation_percent*3.6;
  $('#donut').style.background=`conic-gradient(var(--mint) 0deg ${Math.min(deg,360)*.55}deg,var(--purple) ${Math.min(deg,360)*.55}deg ${Math.min(deg,360)*.8}deg,var(--amber) ${Math.min(deg,360)*.8}deg ${Math.min(deg,360)}deg,#343831 ${Math.min(deg,360)}deg)`;

  $('#legend').innerHTML=currentPlan.items.map(i=>`<div class="legend-row"><i style="background:${esc(i.color)}"></i><span>${esc(i.label)}</span><strong>${fmt(i.amount)}</strong></div>`).join('');

  $('#rulesList').innerHTML=currentPlan.items.map(i=>`<div class="rule"><i class="rule-mark" style="background:${esc(i.color)}"></i><div><label>${esc(i.label)}</label><small>${Math.round(i.amount/currentPlan.salary*100)}% of salary</small></div><strong>${fmt(i.amount)}</strong></div>`).join('');
}

function renderActivity(){
  const list=$('#activityList');
  if(!transactions.length){
    list.innerHTML='<div class="empty-state"><strong>No simulations yet.</strong><span>Review your plan, then run the first simulation.</span></div>';
    return;
  }
  list.innerHTML=transactions.slice(0,3).map(t=>`<div class="activity-item"><div class="activity-icon">↗</div><div><strong>${esc(t.plan_name)}</strong><small>${dateFmt(t.executed_at)} · ${esc(t.status)}</small></div><strong>${fmt(t.total_allocated)}</strong></div>`).join('');
}

function renderHistory(){
  const filter=$('#historyFilter').value;
  const rows=transactions.filter(t=>filter==='all'||t.status===filter);
  $('#historySummary').textContent=`${rows.length} execution${rows.length===1?'':'s'}`;

  $('#fullHistoryList').innerHTML=rows.length?rows.map(t=>`<div class="history-row"><div><strong>${esc(t.plan_name)}</strong><small>${dateFmt(t.executed_at)}</small></div><div><small>Allocated</small><strong>${fmt(t.total_allocated)}</strong></div><div><small>Remaining</small><strong>${fmt(t.remaining_balance)}</strong></div><div class="completed">● ${esc(t.status)}</div><button class="icon-btn transaction-view" data-id="${Number(t.id)}" title="View breakdown for ${esc(t.plan_name)}" aria-label="View breakdown for ${esc(t.plan_name)}">↗</button></div>`).join(''):'<div class="empty-state"><strong>No matching transactions.</strong><span>Run a simulation to see activity here.</span></div>';

  $$('.transaction-view').forEach(button=>button.onclick=()=>showTransaction(transactions.find(t=>t.id===Number(button.dataset.id))));
}

function showTransaction(t){
  if(!t)return;
  $('#previewContent').innerHTML=`<div class="preview-summary"><div><span>Plan</span><strong>${esc(t.plan_name)}</strong></div><div><span>Executed</span><strong>${dateFmt(t.executed_at)}</strong></div><div><span>Total moved</span><strong>${fmt(t.total_allocated)}</strong></div><div><span>Remaining</span><strong>${fmt(t.remaining_balance)}</strong></div></div><div class="preview-items">${t.breakdown.map(i=>`<div class="rule"><i class="rule-mark" style="background:${esc(i.color||'var(--mint)')}"></i><div><label>${esc(i.label)}</label></div><strong>${fmt(i.amount)}</strong></div>`).join('')}</div>`;
  $('#confirmExecute').classList.add('hidden');
  $('#cancelPreview').textContent='Close';
  $('#previewDialog').showModal();
}

function addBeneficiary(person={name:'',amount:''}){
  const row=document.createElement('div');
  row.className='beneficiary-row';
  row.innerHTML='<input class="person-name" placeholder="Person or purpose" aria-label="Beneficiary name"><input class="person-bank" placeholder="Bank name" aria-label="Beneficiary bank" required><input class="person-account" type="text" inputmode="numeric" maxlength="10" pattern="[0-9]{10}" placeholder="10-digit account no." aria-label="Beneficiary account number" required><input class="person-amount" type="number" min="0" step="0.01" placeholder="Amount" aria-label="Beneficiary amount"><button type="button" class="remove-person" aria-label="Remove beneficiary">×</button>';
  row.querySelector('.person-name').value=person.name||'';
  row.querySelector('.person-bank').value=person.bank_name||'PaySplit Demo Bank';
  row.querySelector('.person-account').value=person.account_number||'';
  row.querySelector('.person-amount').value=person.amount||'';
  row.querySelector('.remove-person').onclick=()=>row.remove();
  $('#beneficiaryFields').appendChild(row);
}

function openEditor(plan=currentPlan){
  $('#planId').value=plan?.id||'';
  $('#planName').value=plan?.name||'';
  $('#salary').value=plan?.salary||'';
  $('#frequency').value=plan?.frequency||'Monthly';
  $('#destinationName').value=plan?.destination_name||'Everyday account';
  $('#destinationPercentage').value=plan?.destination_percentage||'';
  $('#savings').value=plan?.savings||'';
  $('#beneficiaryFields').innerHTML='';
  (plan?.beneficiaries||[]).forEach(addBeneficiary);
  $('#formError').textContent='';
  $('#planDialog').showModal();
}

async function load(){
  showApp();
  $('#loadingState').classList.remove('hidden');
  $('#errorState').classList.add('hidden');
  $('#overviewView').classList.add('hidden');

  try{
    const me=await api('/api/auth/me');
    currentUser=me.user;
    renderProfile();

    const [plans,txs]=await Promise.all([
      api('/api/plans'),
      api('/api/transactions')
    ]);

    if(plans.length)currentPlan=plans[0];
    else currentPlan=await api('/api/plans',{
      method:'POST',
      body:JSON.stringify({
        name:'My monthly flow',
        salary:600000,
        destination_name:'Everyday account',
        destination_percentage:15,
        savings:200000,
        beneficiaries:[
          {name:'Mum',amount:100000,bank_name:'PaySplit Demo Bank',account_number:'0000000001'},
          {name:'Brother',amount:50000,bank_name:'PaySplit Demo Bank',account_number:'0000000002'}
        ],
        frequency:'Monthly'
      })
    });

    transactions=txs;
    renderPlan();
    renderActivity();
    $('#historyCount').textContent=transactions.length;
    $('#loadingState').classList.add('hidden');
    $('#overviewView').classList.remove('hidden');
  }catch(e){
    $('#loadingState').classList.add('hidden');
    $('#loadErrorMessage').textContent=e.message;
    $('#errorState').classList.remove('hidden');
    toast(e.message,true);
  }
}

function setAuthMode(mode){
  authMode=mode;
  const register=mode==='register';
  $('#authTitle').textContent=register?'Create your demo workspace.':'Give your money a route.';
  $('#authSubtitle').textContent=register?'Set up an account to explore PaySplit.':'Sign in to explore your salary routing workspace.';
  $('#authNameLabel').classList.toggle('hidden',!register);
  $('#authPassword').autocomplete=register?'new-password':'current-password';
  $('#authSubmit').innerHTML=register?'Create account <span>→</span>':'Sign in <span>→</span>';
  $('#authSwitch').textContent=register?'Already have an account? Sign in':'Create an account';
  $('#authError').textContent='';
}

$('#authSwitch').onclick=()=>setAuthMode(authMode==='login'?'register':'login');

$('#authForm').onsubmit=async e=>{
  e.preventDefault();
  const register=authMode==='register';
  const payload={email:$('#authEmail').value.trim(),password:$('#authPassword').value};
  if(register)payload.name=$('#authName').value.trim();

  $('#authSubmit').disabled=true;
  $('#authError').textContent='';

  try{
    const data=await api(register?'/api/auth/register':'/api/auth/login',{
      method:'POST',
      body:JSON.stringify(payload)
    });
    currentUser=data.user;
    setAuthMode('login');
    await load();
    toast(register?'Demo account created.':'Welcome back.');
  }catch(err){
    $('#authError').textContent=err.message;
  }finally{
    $('#authSubmit').disabled=false;
  }
};

$('#logoutBtn').onclick=async()=>{
  try{
    await api('/api/auth/logout',{method:'POST'});
    currentUser=null;

    const adminLink=$('#adminNavLink');
    if(adminLink)adminLink.classList.add('hidden');

    $('#accountMenu').classList.add('hidden');
    showAuth();
    setAuthMode('login');
    toast('You have been signed out.');
  }catch(e){
    toast(e.message,true);
  }
};

$('#profileTrigger').onclick=()=>{
  const menu=$('#accountMenu');
  const open=menu.classList.toggle('hidden')===false;
  $('#profileTrigger').setAttribute('aria-expanded',String(open));
};

$('#retryLoadBtn').onclick=load;

$('#planForm').onsubmit=async e=>{
  e.preventDefault();

  const beneficiaries=$$('.beneficiary-row').map(r=>({
    name:r.querySelector('.person-name').value,
    bank_name:r.querySelector('.person-bank').value,
    account_number:r.querySelector('.person-account').value,
    amount:r.querySelector('.person-amount').value
  }));

  const payload={
    name:$('#planName').value,
    salary:$('#salary').value,
    frequency:$('#frequency').value,
    destination_name:$('#destinationName').value,
    destination_percentage:$('#destinationPercentage').value,
    savings:$('#savings').value,
    beneficiaries
  };

  try{
    currentPlan=await api($('#planId').value?`/api/plans/${$('#planId').value}`:'/api/plans',{
      method:$('#planId').value?'PUT':'POST',
      body:JSON.stringify(payload)
    });
    $('#planDialog').close();
    renderPlan();
    toast('Allocation plan saved.');
    loadChecklist();
  }catch(err){
    $('#formError').textContent=err.message;
  }
};

$('#previewBtn').onclick=async()=>{
  try{
    const data=await api(`/api/plans/${currentPlan.id}/preview`);
    previewCycleKey=data.cycle_key;
    previewPlanVersion=data.plan.plan_version;
    const p=data.plan;

    $('#previewContent').innerHTML=`<div class="preview-note">Preview only — salary transfers are not live.</div><div class="preview-summary"><div><span>Plan</span><strong>${esc(p.name)}</strong></div><div><span>Salary</span><strong>${fmt(p.salary)}</strong></div><div><span>Allocated</span><strong>${fmt(p.total_allocated)}</strong></div><div><span>Remaining</span><strong>${fmt(p.remaining_balance)}</strong></div></div><div class="preview-items">${p.items.map(i=>`<div class="rule"><i class="rule-mark" style="background:${esc(i.color)}"></i><div><label>${esc(i.label)}</label><small>${Math.round(i.amount/p.salary*100)}% of salary</small></div><strong>${fmt(i.amount)}</strong></div>`).join('')}</div>`;

    $('#confirmExecute').classList.remove('hidden');
    $('#cancelPreview').textContent='Not yet';
    $('#previewDialog').showModal();
  }catch(err){
    toast(err.message,true);
  }
};

async function execute(){
  try{
    await api(`/api/plans/${currentPlan.id}/execute`,{
      method:'POST',
      body:JSON.stringify({cycle_key:previewCycleKey,plan_version:previewPlanVersion})
    });
    transactions=await api('/api/transactions');
    $('#previewDialog').close();
    renderActivity();
    $('#historyCount').textContent=transactions.length;
    toast('Simulation completed and recorded.');
    loadChecklist();
  }catch(err){
    toast(err.message,true);
  }
}

$('#executeBtn').onclick=()=>$('#previewBtn').click();
$('#confirmExecute').onclick=execute;
$('#editPlanBtn').onclick=()=>openEditor();
$('#quickEditBtn').onclick=()=>openEditor();
$('#newPlanBtn').onclick=()=>openEditor(null);
$('#historyNewBtn').onclick=()=>openEditor(null);
$('#addBeneficiary').onclick=()=>addBeneficiary();
$('#closeDialog').onclick=()=>$('#planDialog').close();
$('#closePreview').onclick=()=>$('#previewDialog').close();
$('#cancelPreview').onclick=()=>$('#previewDialog').close();
$('#historyFilter').onchange=renderHistory;

$$('[data-view]').forEach(x=>x.onclick=()=>setView(x.dataset.view));

$('#todayLabel').textContent=new Intl.DateTimeFormat('en',{month:'short',day:'numeric',year:'numeric'}).format(new Date());

const requestedAuth=document.body.dataset.authIntent;
if(requestedAuth){
  showAuth();
  setAuthMode(requestedAuth);
}else{
  setAuthMode('login');
  load();
}

/* Guided authentication and setup checklist */

function authStep(step){
  const emailStep=step===1;
  $('#authStepEmail').classList.toggle('hidden',!emailStep);
  $('#authStepDetails').classList.toggle('hidden',emailStep);
  $('#authStepLabel').textContent=`Step ${step} of 2`;
  $$('.auth-progress i').forEach((el,i)=>el.classList.toggle('active',i<step));
  if(!emailStep)$('#authPassword').focus();
}

const originalSetAuthMode=setAuthMode;

setAuthMode=function(mode){
  originalSetAuthMode(mode);
  $('#authStepEmail').classList.remove('hidden');
  $('#authStepDetails').classList.add('hidden');
  $('#authStepLabel').textContent='Step 1 of 2';
  $$('.auth-progress i').forEach((el,i)=>el.classList.toggle('active',i===0));
};

$('#authContinue').onclick=()=>{
  const email=$('#authEmail').value.trim();
  if(!email||!email.includes('@')){
    $('#authError').textContent='Enter a valid email to continue.';
    return;
  }
  $('#authError').textContent='';
  authStep(2);
};

$('#authBack').onclick=()=>authStep(1);

$('#authSwitch').onclick=()=>{
  authMode=authMode==='login'?'register':'login';
  setAuthMode(authMode);
};

$('#authForm').onsubmit=async e=>{
  e.preventDefault();
  const register=authMode==='register';
  const payload={email:$('#authEmail').value.trim(),password:$('#authPassword').value};
  if(register)payload.name=$('#authName').value.trim();

  $('#authSubmit').disabled=true;
  $('#authError').textContent='';

  try{
    const data=await api(register?'/api/auth/register':'/api/auth/login',{
      method:'POST',
      body:JSON.stringify(payload)
    });
    currentUser=data.user;
    showApp();
    await load();
    await loadChecklist();
    toast(register?'Workspace created.':'Welcome back.');
  }catch(err){
    $('#authError').textContent=err.message;
  }finally{
    $('#authSubmit').disabled=false;
  }
};

function renderChecklist(data){
  if(!data)return;
  $('#setupPercent').textContent=`${data.percent}%`;
  $('#setupSummary').textContent=`${data.completed} of ${data.total} complete`;
  $('#setupBar').style.width=`${data.percent}%`;

  $('#setupItems').innerHTML=data.items.map(item=>{
    const complete=item.status==='complete';
    const action=complete?'Done':item.kind==='plan'?'Create plan':item.kind==='preview'?'Review step':'Get started';
    return `<div class="setup-item ${complete?'is-complete':''}"><span class="setup-icon">${complete?'✓':item.kind==='preview'?'◌':'○'}</span><div><strong>${esc(item.title)}</strong><small>${esc(item.description)}</small></div><button type="button" class="setup-action" data-checklist-action="${esc(item.id)}" ${complete?'disabled':''}>${action}</button></div>`;
  }).join('');

  $$('[data-checklist-action]').forEach(btn=>btn.onclick=()=>checklistAction(btn.dataset.checklistAction));
}

async function loadChecklist(){
  try{
    const data=await api('/api/setup-checklist');
    renderChecklist(data);
    $('#setupSection').classList.toggle('hidden',data.percent>=100);
  }catch(e){
    /* checklist is supplementary; dashboard remains usable */
  }
}

async function checklistAction(key){
  if(key==='plan'){
    openEditor(null);
    return;
  }
  if(key==='first_preview'){
    if(currentPlan)$('#previewBtn').click();
    return;
  }
  if(key==='account'){
    try{
      await api('/api/setup-checklist/account/complete',{method:'POST'});
      await loadChecklist();
    }catch(e){
      toast(e.message,true);
    }
    return;
  }
  if(key==='kyc'||key==='collection_account'||key==='email'){
    toast('This provider step is available as a preview and is not connected yet.',true);
  }
}

const previousLoad=load;

load=async function(){
  await previousLoad();
  if(!$('#appShell').classList.contains('hidden'))await loadChecklist();
};

if(requestedAuth){
  showAuth();
  setAuthMode(requestedAuth);
}else{
  setAuthMode('login');
  setTimeout(()=>{
    if(!$('#appShell').classList.contains('hidden'))loadChecklist();
  },100);
}

/* Wallet and split-rule workspace views */

async function loadWallets(){
  const list=$('#walletList');
  list.innerHTML='<div class="empty-state">Loading wallets…</div>';

  try{
    const wallets=await api('/api/wallets');
    $('#walletCount').textContent=wallets.length;
    $('#walletBalance').textContent=fmt(wallets.reduce((sum,w)=>sum+Number(w.balance||0),0));

    list.innerHTML=wallets.length?wallets.map(w=>{
      const target=Number(w.target||0);
      const balance=Number(w.balance||0);
      const pct=target>0?Math.min(100,balance/target*100):0;
      return `<article class="wallet-card"><div class="wallet-card-top"><span class="wallet-icon">▣</span><span class="wallet-category">${esc(w.category)}</span></div><h4>${esc(w.name)}</h4><strong>${fmt(balance)}</strong><small>${target>0?`${fmt(balance)} of ${fmt(target)} target`:'No target set'}</small><small class="account-meta">Demo account no. · ${esc(w.account_number||'—')}</small>${target>0?`<div class="wallet-progress"><i style="width:${pct}%"></i></div>`:''}</article>`;
    }).join(''):'<div class="empty-state"><strong>No wallets yet.</strong><span>Create a wallet to organise your savings and destinations.</span></div>';
  }catch(e){
    list.innerHTML=`<div class="empty-state">${esc(e.message)}</div>`;
  }
}

function renderSplitRules(){
  if(!currentPlan)return;
  $('#rulesPlanName').textContent=currentPlan.name;
  $('#rulesFrequency').textContent=currentPlan.frequency;
  $('#rulesRemaining').textContent=fmt(currentPlan.remaining_balance);
  $('#splitRulesList').innerHTML=currentPlan.items.length?currentPlan.items.map(i=>`<div class="rule"><i class="rule-mark" style="background:${esc(i.color)}"></i><div><label>${esc(i.label)}</label><small>${Math.round(i.amount/currentPlan.salary*100)}% of salary</small></div><strong>${fmt(i.amount)}</strong></div>`).join(''):'<div class="empty-state">No split rules have been configured.</div>';
}

async function loadCollectionAccount(){
  try{
    const a=await api('/api/collection-account');
    $('#collectionAccountName').textContent=a.account_name||'PaySplit demo account';
    $('#collectionAccountNumber').textContent=a.account_number||'Unavailable';
  }catch(e){
    $('#collectionAccountName').textContent='Demo account unavailable';
    $('#collectionAccountNumber').textContent='Unavailable';
  }
}

$('#copyCollectionAccount').onclick=async()=>{
  const n=$('#collectionAccountNumber').textContent;
  if(n&&n!=='Loading…'&&n!=='Unavailable'){
    try{
      await navigator.clipboard.writeText(n);
      toast('Demo account number copied.');
    }catch(e){
      toast(n);
    }
  }
};

const baseSetView=setView;

setView=function(view){
  if(view==='wallets'){
    $$('.view').forEach(x=>x.classList.add('hidden'));
    $('#walletsView').classList.remove('hidden');
    $$('.nav-item').forEach(x=>x.classList.toggle('active',x.dataset.view===view));
    loadWallets();
    loadCollectionAccount();
    return;
  }
  if(view==='rules'){
    $$('.view').forEach(x=>x.classList.add('hidden'));
    $('#rulesView').classList.remove('hidden');
    $$('.nav-item').forEach(x=>x.classList.toggle('active',x.dataset.view===view));
    renderSplitRules();
    return;
  }
  baseSetView(view);
};

$('#createWalletBtn').onclick=()=>{
  $('#walletError').textContent='';
  $('#walletName').value='';
  $('#walletTarget').value='';
  $('#walletDialog').showModal();
};

$('#closeWalletDialog').onclick=()=>$('#walletDialog').close();

$('#walletForm').onsubmit=async e=>{
  e.preventDefault();
  const payload={
    name:$('#walletName').value.trim(),
    category:$('#walletCategory').value,
    target:$('#walletTarget').value||null
  };

  try{
    await api('/api/wallets',{method:'POST',body:JSON.stringify(payload)});
    $('#walletDialog').close();
    await loadWallets();
    toast('Wallet created.');
  }catch(err){
    $('#walletError').textContent=err.message;
  }
};

$('#rulesEditBtn').onclick=()=>openEditor();

/* Dashboard summary and beneficiary views */

const referenceRenderProfile=renderProfile;

renderProfile=function(){
  referenceRenderProfile();
  const first=(currentUser?.name||'Paul').trim().split(/\s+/)[0];
  $('#welcomeName').textContent=first;
};

const referenceRenderPlan=renderPlan;

renderPlan=function(){
  referenceRenderPlan();
  if(!currentPlan)return;

  $('#salaryBalanceMini').textContent=fmt(currentPlan.salary);
  $('#allocationMini').textContent=fmt(currentPlan.total_allocated);
  $('#miniCoverage').textContent=`${currentPlan.allocation_percent}%`;
  $('#heroRemainingCopy').textContent=fmt(currentPlan.remaining_balance);

  const d=new Date();
  d.setMonth(d.getMonth()+1,25);
  $('#nextSplitDate').textContent=new Intl.DateTimeFormat('en-NG',{month:'short',day:'numeric'}).format(d);

  renderBeneficiaries();
};

function renderBeneficiaries(){
  const list=$('#beneficiaryList');
  if(!list)return;

  const people=currentPlan?.beneficiaries||[];

  list.innerHTML=people.length?`<div class="beneficiary-table"><div class="beneficiary-table-head"><span>RECIPIENT</span><span>BANK / ACCOUNT NUMBER</span><span>ALLOCATION</span><span>CATEGORY</span></div>${people.map(p=>`<div class="beneficiary-table-row"><span><i>↗</i><strong>${esc(p.name)}</strong></span><span><strong>${esc(p.bank_name||'PaySplit Demo Bank')}</strong><small class="account-meta">${esc(p.account_number||'Not provided')}</small></span><strong>${fmt(p.amount)}</strong><span>Salary beneficiary</span></div>`).join('')}</div>`:'<div class="empty-state"><strong>No beneficiaries added yet.</strong><span>Edit your salary plan to add a person or purpose.</span></div>';
}

const referenceLoad=load;

load=async function(){
  await referenceLoad();
  loadWalletSummary();
};

async function loadWalletSummary(){
  try{
    const wallets=await api('/api/wallets');
    $('#walletSummaryDashboard').textContent=fmt(wallets.reduce((sum,w)=>sum+Number(w.balance||0),0));
  }catch(e){
    /* dashboard metrics remain available if wallets are unavailable */
  }
}

$$('[data-destination-tab]').forEach(button=>button.addEventListener('click',()=>{
  $$('[data-destination-tab]').forEach(b=>b.classList.toggle('active',b===button));
  $('#walletTab').classList.toggle('hidden',button.dataset.destinationTab!=='wallets');
  $('#beneficiaryTab').classList.toggle('hidden',button.dataset.destinationTab!=='beneficiaries');
  if(button.dataset.destinationTab==='beneficiaries')renderBeneficiaries();
}));

$('#beneficiaryPlanBtn').onclick=()=>openEditor();
$('#heroNoticeView').onclick=()=>$('#previewBtn').click();
$('#noticeTrigger').onclick=()=>toast('You’re all caught up. Your next split is ready to preview.');

$('#closeKyc').onclick=()=>$('#kycDialog').close();
$('#cancelKyc').onclick=()=>$('#kycDialog').close();

async function openKyc(){
  try{
    const current=await api('/api/kyc');
    $('#kycStatus').textContent=current.status||'Not started';
    $('#startKyc').textContent=current.status==='In progress'?'Verification in progress':'Start verification →';
    $('#startKyc').disabled=current.status==='In progress';
    $('#kycDialog').showModal();
  }catch(e){
    toast(e.message,true);
  }
}

$('#startKyc').onclick=async()=>{
  try{
    const result=await api('/api/kyc/start',{method:'POST',body:JSON.stringify({})});
    $('#kycStatus').textContent=result.status;
    $('#startKyc').textContent='Verification in progress';
    $('#startKyc').disabled=true;
    toast('Demo verification request recorded.');
    await loadChecklist();
  }catch(e){
    toast(e.message,true);
  }
};

if(new URLSearchParams(window.location.search).get('onboarding')==='kyc'){
  setTimeout(()=>openKyc(),250);
}

const originalChecklistAction=checklistAction;

checklistAction=async function(key){
  if(key==='kyc'){
    openKyc();
    return;
  }
  if(key==='collection_account'){
    try{
      const a=await api('/api/collection-account');
      toast(`Preview collection account ready · ${a.account_number}`);
      await api('/api/setup-checklist/collection_account/complete',{method:'POST'});
      await loadChecklist();
    }catch(e){
      toast(e.message,true);
    }
    return;
  }
  if(key==='email'){
    toast('Your email is verified through Supabase Auth.');
    await loadChecklist();
    return;
  }
  return originalChecklistAction(key);
};

/* Paystack Test Mode funding */

const paystackFundForm=$('#paystackFundForm');

if(paystackFundForm){
  paystackFundForm.addEventListener('submit',async e=>{
    e.preventDefault();

    const amount=Number($('#paystackAmount').value);
    const button=$('#paystackFundButton');
    const message=$('#paystackFundMessage');

    if(!Number.isFinite(amount)||amount<100||amount>1000000){
      message.textContent='Enter an amount between ₦100 and ₦1,000,000.';
      return;
    }

    button.disabled=true;
    button.textContent='Connecting to Paystack…';
    message.textContent='Preparing your secure test checkout…';

    try{
      const result=await api('/api/paystack/initialize',{
        method:'POST',
        body:JSON.stringify({amount})
      });

      if(!result.authorization_url){
        throw new Error('Paystack did not return a checkout link.');
      }

      message.textContent='Redirecting to Paystack checkout…';
      window.location.assign(result.authorization_url);

    }catch(error){
      message.textContent=error.message;
      button.disabled=false;
      button.innerHTML='Fund with Paystack <span>→</span>';
    }
  });
}

/* Display the result after Paystack returns to PaySplit */

function handlePaystackReturn(){
  const params=new URLSearchParams(window.location.search);
  const result=params.get('paystack');

  if(!result)return;

  if(result==='success'){
    toast('Your Paystack test payment was verified and recorded. Wallet balances have not been changed.');
  }else if(result==='failed'){
    toast('The Paystack payment was not successful. No funds were credited.',true);
  }

  params.delete('paystack');

  const remaining=params.toString();
  const cleanUrl=window.location.pathname+(remaining?'?'+remaining:'');
  window.history.replaceState({},document.title,cleanUrl);
}

loadWalletSummary();

if(requestedAuth){
  showAuth();
  setAuthMode(requestedAuth);
}else{
  handlePaystackReturn();
}

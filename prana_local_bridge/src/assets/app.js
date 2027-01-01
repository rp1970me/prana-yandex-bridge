// FILE_BUILD: bld-20270101T1135Z-9d4e2b1c | prana_local_bridge/src/assets/app.js
if('serviceWorker' in navigator){var mfLink=document.querySelector('link[rel="manifest"]');var mfHref=mfLink?(mfLink.getAttribute('href')||''):'';var swBase=mfHref.replace(/\/manifest\.json.*$/,'');navigator.serviceWorker.register((swBase||'')+'/sw.js',{scope:(swBase||'')+'/'}).catch(function(){});}
(function(){
  var isStandalone=(window.matchMedia&&window.matchMedia('(display-mode: standalone)').matches)||window.navigator.standalone===true;
  if(isStandalone){
    document.body.classList.add('is-pwa');
    var activeTabLink=document.querySelector('.tabs .tab.active');
    var activeHref=activeTabLink?(activeTabLink.getAttribute('href')||''):'';
    var isSettingsTab=activeTabLink&&(activeHref==='/settings'||activeHref.indexOf('tab=settings')!==-1);
    if(isSettingsTab){document.body.classList.add('pwa-tab-settings');}
    return;
  }
  var wrap=document.getElementById('pwaInstallWrap');
  var btn=document.getElementById('pwaInstallBtn');
  var iosHint=document.getElementById('pwaIosHint');
  var iosClose=document.getElementById('pwaIosClose');
  var deferredPrompt=null;
  window.addEventListener('beforeinstallprompt',function(e){
    e.preventDefault();
    deferredPrompt=e;
    if(wrap)wrap.classList.add('show');
    if(iosHint)iosHint.classList.remove('show');
  });
  if(btn){
    btn.addEventListener('click',function(){
      if(!deferredPrompt)return;
      deferredPrompt.prompt();
      deferredPrompt.userChoice.then(function(){deferredPrompt=null;if(wrap)wrap.classList.remove('show');}).catch(function(){});
    });
  }
  var isIos=/iphone|ipad|ipod/i.test(navigator.userAgent||'');
  var dismissed=false;
  try{dismissed=localStorage.getItem('prana_pwa_ios_dismissed')==='1';}catch(_e){}
  if(isIos&&!dismissed&&iosHint){iosHint.classList.add('show');}
  if(iosClose&&iosHint){
    iosClose.addEventListener('click',function(){
      iosHint.classList.remove('show');
      try{localStorage.setItem('prana_pwa_ios_dismissed','1');}catch(_e){}
    });
  }
})();
(function(){
  var wraps=document.querySelectorAll('.toast-wrap');
  function clearToasts(){
    document.querySelectorAll('.toast-wrap').forEach(function(w){if(w&&w.parentNode)w.parentNode.removeChild(w);});
  }
  window.addEventListener('pageshow',function(e){if(e.persisted)clearToasts();});
  try{
    var nav=window.performance&&performance.getEntriesByType?performance.getEntriesByType('navigation')[0]:null;
    if(nav&&nav.type==='back_forward'){clearToasts();}
  }catch(_e){}
  wraps.forEach(function(w){
    var t=w.querySelector('.toast');
    if(!t)return;
    var closeBtn=t.querySelector('.toast-close');
    function dismiss(){t.classList.add('hide');setTimeout(function(){if(w&&w.parentNode)w.parentNode.removeChild(w);},320);}
    if(closeBtn)closeBtn.addEventListener('click',function(e){e.stopPropagation();dismiss();});
    t.addEventListener('click',dismiss);
    if(t.getAttribute('data-toast-kind')==='ok'){setTimeout(dismiss,3500);}
  });
})();
document.querySelectorAll('form[data-dirty-guard="1"]').forEach(function(form){
  var btn=form.querySelector('button[type="submit"]');
  if(!btn)return;
  var fields=Array.prototype.slice.call(form.querySelectorAll('select,input:not([type=hidden])'));
  var init=fields.map(function(el){return el.type==='checkbox'?String(el.checked):String(el.value);});
  function sync(){
    var dirty=fields.some(function(el,i){
      var cur=el.type==='checkbox'?String(el.checked):String(el.value);
      return cur!==init[i];
    });
    btn.disabled=!dirty;
  }
  fields.forEach(function(el){
    el.addEventListener('change',sync);
    el.addEventListener('input',sync);
  });
  sync();
});
(function(){
  var ov=document.getElementById('histZoomOverlay');
  var st=document.getElementById('histZoomStage');
  var cl=document.getElementById('histZoomClose');
  if(!ov||!st)return;
  function closeOv(){ov.classList.remove('open');st.innerHTML='';}
  document.querySelectorAll('.hist-chart-wrap svg').forEach(function(svg){
    svg.addEventListener('click',function(){
      st.innerHTML='';
      st.appendChild(svg.cloneNode(true));
      ov.classList.add('open');
    });
  });
  if(cl)cl.addEventListener('click',closeOv);
  ov.addEventListener('click',function(e){if(e.target===ov)closeOv();});
  document.addEventListener('keydown',function(e){if(e.key==='Escape'&&ov.classList.contains('open'))closeOv();});
})();
(function(){
  var sp=document.getElementById('navSpinner');
  if(!sp)return;
  var tm=null;
  function startSpin(){
    if(tm)clearTimeout(tm);
    tm=setTimeout(function(){sp.classList.add('show');},180);
  }
  function stopSpin(){
    if(tm){clearTimeout(tm);tm=null;}
    sp.classList.remove('show');
  }
  document.querySelectorAll('.tabs .tab').forEach(function(a){
    a.addEventListener('click',function(e){
      if(e.metaKey||e.ctrlKey||e.shiftKey||e.altKey||e.button!==0)return;
      startSpin();
    });
  });
  document.querySelectorAll('form').forEach(function(f){
    f.addEventListener('submit',startSpin);
  });
  document.querySelectorAll('form.hist-box select').forEach(function(s){
    s.addEventListener('change',startSpin);
  });
  window.addEventListener('pageshow',stopSpin);
})();
function toggleProfileBox(boxId) {
  const el = document.getElementById(boxId);
  if (el) el.classList.toggle('open');
}
function onProfileSelectChange(sel) {
  const m = JSON.parse(sel.getAttribute('data-profiles') || '{}');
  const x = m[sel.value] || {};
  const d = document.getElementById('ctrl_profile_desc');
  if (d) d.textContent = x.desc || '';
  const c = document.getElementById('ctrl_profile_created');
  if (c) c.textContent = x.created || '—';
  const b = document.getElementById('ctrl_profile_apply_btn');
  if (b) b.disabled = !sel.value;
}
async function submitProfileRestore(form) {
  const inp = document.getElementById('profile-restore-input');
  if (!inp || !inp.files || inp.files.length === 0) { alert('Выберите файл бэкапа профилей (.json или .txt)'); return false; }
  form.querySelector('input[name="profiles_backup_text"]').value = await inp.files[0].text();
  form.submit();
  return false;
}
async function submitAllSettingsRestore(form) {
  const inp = document.getElementById('settings-restore-input');
  if (!inp || !inp.files || inp.files.length === 0) { alert('Выберите файл настроек (.json)'); return false; }
  if (!confirm('Перезаписать все текущие пары, правила и профили?')) return false;
  form.querySelector('input[name="settings_backup_text"]').value = await inp.files[0].text();
  form.submit();
  return false;
}

(function() {
  const activeTab = document.body ? (document.body.getAttribute('data-active-tab') || '') : '';
  if (activeTab !== 'control' && activeTab !== 'history') return;
  const ov = document.getElementById('histZoomOverlay');
  let refreshTimer = null;
  let refreshing = false;
  const getRefreshTargetMs = () => {
    const ivSec = Math.max(30, parseInt(document.body.getAttribute('data-cron-interval') || '300', 10) || 300);
    const rawLast = document.body.getAttribute('data-last-cron-at') || '';
    const parsedLast = rawLast ? Date.parse(rawLast) : NaN;
    if (Number.isFinite(parsedLast)) return parsedLast + ivSec * 1000 + 5000;
    return Date.now() + ivSec * 1000;
  };
  const canAutoRefreshNow = () => {
    if (document.hidden || refreshing) return false;
    if (ov && ov.classList.contains('open')) return false;
    const ae = document.activeElement;
    if (ae && /^(INPUT|SELECT|TEXTAREA)$/.test(ae.tagName)) return false;
    return true;
  };
  const buildCleanRefreshUrl = () => {
    const u = new URL(window.location.href);
    u.searchParams.delete('msg');
    u.searchParams.delete('kind');
    return u.toString();
  };
  const rebindCardHandlers = (cardEl) => {
    if (!cardEl) return;
    cardEl.querySelectorAll('.hist-chart-wrap svg').forEach((svg) => {
      svg.addEventListener('click', () => {
        const stage = document.getElementById('histZoomStage');
        if (!ov || !stage) return;
        stage.innerHTML = '';
        const clone = svg.cloneNode(true);
        clone.removeAttribute('width');
        clone.removeAttribute('height');
        clone.style.width = '100%';
        clone.style.height = 'auto';
        clone.style.display = 'block';
        stage.appendChild(clone);
        ov.classList.add('open');
      });
    });
  };
  const runAutoRefresh = async () => {
    if (!canAutoRefreshNow()) {
      scheduleAutoRefresh(10000);
      return;
    }
    refreshing = true;
    try {
      const resp = await fetch(buildCleanRefreshUrl(), { credentials: 'same-origin', cache: 'no-store' });
      if (resp.ok) {
        const htmlText = await resp.text();
        const doc = new DOMParser().parseFromString(htmlText, 'text/html');
        const newCard = doc.querySelector('body > .card');
        const curCard = document.querySelector('body > .card');
        if (newCard && curCard && doc.body && doc.body.getAttribute('data-active-tab') === activeTab) {
          const newLast = doc.body.getAttribute('data-last-cron-at') || '';
          if (newLast) document.body.setAttribute('data-last-cron-at', newLast);
          curCard.innerHTML = newCard.innerHTML;
          rebindCardHandlers(curCard);
        }
      }
    } catch (_e) {
    } finally {
      refreshing = false;
      scheduleAutoRefresh();
    }
  };
  const scheduleAutoRefresh = (overrideDelayMs) => {
    if (refreshTimer) clearTimeout(refreshTimer);
    const delay = (typeof overrideDelayMs === 'number')
      ? overrideDelayMs
      : Math.max(10000, getRefreshTargetMs() - Date.now());
    refreshTimer = setTimeout(runAutoRefresh, delay);
  };
  scheduleAutoRefresh();
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && Date.now() >= getRefreshTargetMs()) {
      runAutoRefresh();
    }
  });
})();

function onWeatherSourceChange(sel) {
  const v = sel ? sel.value : 'sensor';
  const sWrap = document.getElementById('weather-sensor-wrap');
  const fWrap = document.getElementById('weather-forecast-wrap');
  const mWrap = document.getElementById('weather-manual-wrap');
  if (sWrap) sWrap.style.display = (v === 'sensor') ? 'block' : 'none';
  if (fWrap) fWrap.style.display = (v === 'weather') ? 'block' : 'none';
  if (mWrap) mWrap.style.display = (v === 'manual') ? 'block' : 'none';
}

function onWeatherBlockToggle(chkId, fieldsId) {
  const chk = document.getElementById(chkId);
  const box = document.getElementById(fieldsId);
  const ignoreChk = document.getElementById('chk-weather-ignore');
  const ignored = ignoreChk ? ignoreChk.checked : false;
  if (!box) return;
  const enabled = !ignored && (chk ? chk.checked : false);
  box.classList.toggle('weather-disabled', !enabled);
  box.querySelectorAll('input, select').forEach((el) => {
    el.disabled = !enabled;
  });
}

function onWeatherIgnoreChange(chk) {
  const ignored = chk ? chk.checked : false;
  const body = document.getElementById('weather-form-body');
  if (!body) return;
  body.classList.toggle('weather-disabled', ignored);
  body.querySelectorAll('input, select').forEach((el) => {
    el.disabled = ignored;
  });
  if (!ignored) {
    onWeatherBlockToggle('chk-weather-devctrl', 'weather-devctrl-fields');
    onWeatherBlockToggle('chk-weather-limit', 'weather-limit-fields');
    onWeatherBlockToggle('chk-weather-comfort', 'weather-comfort-fields');
  }
}

function onManualRunToggle(chk){
  var ws=document.getElementById('inp-win-start');
  if(!ws||!chk)return;
  ws.disabled=!!chk.checked;
}
function openAppConfirm(msg,onOk,okLabel){
  var m=document.getElementById('appConfirmModal');
  if(!m){if(window.confirm(msg))onOk();return;}
  var msgEl=document.getElementById('appConfirmMsg');
  var okBtn=document.getElementById('appConfirmOk');
  var cancelBtn=document.getElementById('appConfirmCancel');
  if(msgEl)msgEl.textContent=msg||'Подтвердить действие?';
  if(okBtn){
    okBtn.textContent=okLabel||'Удалить';
    okBtn.onclick=function(){closeAppConfirm();if(onOk)onOk();};
  }
  if(cancelBtn){cancelBtn.onclick=closeAppConfirm;}
  m.style.display='flex';
}
function closeAppConfirm(){
  var m=document.getElementById('appConfirmModal');
  if(m)m.style.display='none';
}
function confirmDeleteProfile(form){
  if(!form)return false;
  var msg=form.getAttribute('data-confirm-msg')||'Удалить профиль?';
  openAppConfirm(msg,function(){form.submit();},'Удалить');
  return false;
}
function toggleLogHealthPop(btn,popId){
  var p=document.getElementById(popId||'logHealthPop');
  if(!p)return;
  var o=p.classList.toggle('open');
  if(btn)btn.setAttribute('aria-expanded',o?'true':'false');
}
// BUILD_END: bld-20270101T1135Z-9d4e2b1c | prana_local_bridge/src/assets/app.js | support popId parameter in toggleLogHealthPop

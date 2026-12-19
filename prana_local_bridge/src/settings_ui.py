# FILE_BUILD: bld-20261219T0310Z-f7a8b9c0 | src/settings_ui.py
import html
import json
import math
import urllib.parse
from datetime import date, datetime, time as dt_time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from utils import normalize_hhmm, parse_hhmm_tuple, parse_utc_dt
from config import (
    AUTO_SPEED_BLACK,
    AUTO_SPEED_GREEN,
    AUTO_SPEED_RED,
    AUTO_SPEED_YELLOW,
    CO2_BLACK_PPM,
    CO2_HYSTERESIS_PPM,
    CO2_IGNORE_NEGATIVE_SLOPE,
    CO2_LOOK_AHEAD_MINUTES,
    CO2_MIN_HOLD_MINUTES,
    CO2_MIN_POINTS,
    CO2_MIN_R2,
    CO2_MIN_SLOPE_PPM_H,
    CO2_PREDICTIVE_ENABLED,
    CO2_RED_PPM,
    CO2_WINDOW_MINUTES,
    CO2_YELLOW_PPM,
    SUPPORTED_TIMEZONES,
    TZ as DEFAULT_TZ,
)
from local_storage import (
    diff_prana_rule_from_profile,
    is_prana_rule_matching_profile,
    resolve_effective_window,
)


def get_user_tz(_user_id: str = "local") -> Any:
    return DEFAULT_TZ


def load_co2_telemetry_bounds(*_args: Any, **_kwargs: Any) -> tuple[Any, Any]:
    return None, None


def load_co2_telemetry_range(*_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
    return []


def load_prana_room_profiles(*_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
    return []


def _html_page(title: str, body_html: str, extra_headers: dict[str, str] | None = None) -> dict[str, Any]:
    page = f"""<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="theme-color" content="#1f6feb">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="default">
<meta name="apple-mobile-web-app-title" content="Prana">
<link rel="manifest" href="/manifest.json">
<link rel="icon" type="image/x-icon" href="/favicon.ico">
<link rel="shortcut icon" type="image/x-icon" href="/favicon.ico">
<link rel="apple-touch-icon" href="/prana-192.png">
<title>{html.escape(title)}</title>
<style>
body{{font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,sans-serif;max-width:600px;margin:24px auto;padding:0 16px;background:#f7f8fa;color:#1f2328}}
.card{{background:#fff;border:1px solid #d0d7de;border-radius:12px;padding:20px;box-shadow:0 2px 8px rgba(0,0,0,.04)}}
h1{{font-size:20px;margin:0 0 14px}}
h2{{font-size:15px;margin:16px 0 8px;color:#0969da}}
label{{display:block;font-size:13px;font-weight:600;margin:12px 0 4px}}
input[type=text],input[type=password],input[type=email],input[type=number],input[type=time],input[type=date],select{{width:100%;box-sizing:border-box;padding:9px 10px;border:1px solid #d0d7de;border-radius:8px;font-size:14px}}
.row{{display:grid;grid-template-columns:1fr 1fr;gap:8px}}
.meta{{font-size:12px;color:#57606a;margin-top:4px}}
.dev{{border:1px solid #e5e8ec;border-radius:10px;padding:12px;margin:12px 0;background:#fbfcfd}}
button{{margin-top:16px;width:100%;padding:11px;border:0;border-radius:8px;background:#1f6feb;color:#fff;font-size:15px;font-weight:600;cursor:pointer}}
button.sec{{background:#6e7781}}
.err{{color:#cf222e;font-size:13px;margin-bottom:10px}}
.ok{{color:#1a7f37;font-size:13px;margin-bottom:10px}}
.tabs{{display:flex;gap:8px;margin:12px 0 14px;border-bottom:1px solid #d0d7de;padding-bottom:8px}}
.tab{{font-size:13px;font-weight:600;padding:6px 12px;border-radius:6px;text-decoration:none;color:#57606a;background:#f6f8fa;border:1px solid #d0d7de}}
.tab.active{{color:#fff;background:#1f6feb;border-color:#1f6feb}}
.tbl-wrap{{overflow-x:auto;-webkit-overflow-scrolling:touch}}
.ptbl{{width:max-content;min-width:100%;border-collapse:collapse;margin:8px 0 16px;font-size:11px;line-height:1.35}}
.ptbl th,.ptbl td{{border:1px solid #d0d7de;padding:4px 8px;text-align:left;vertical-align:middle;white-space:nowrap}}
.ptbl th{{background:#f6f8fa;font-size:11px;font-weight:600}}
.ptbl tr.sec td{{background:#f0f3f6;font-weight:600;font-size:10.5px;color:#24292f}}
.ptbl code{{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:10.5px;white-space:nowrap}}
.ptbl td.val{{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:10.5px;white-space:nowrap}}
.ptbl td.desc{{font-size:11px;color:#424a53;white-space:nowrap}}
.hist-box{{border:1px solid #d0d7de;border-radius:10px;padding:12px;margin:10px 0 14px;background:#f6f8fa}}
.hist-sub{{font-size:11.5px;color:#57606a;margin:4px 0 10px}}
.hist-chart-wrap{{border:1px solid #d0d7de;border-radius:10px;padding:8px;background:#fff;margin-bottom:10px}}
.hist-legend{{display:flex;flex-wrap:wrap;gap:10px;font-size:10.5px;color:#57606a;margin:6px 4px 2px}}
.hist-legend span{{display:inline-flex;align-items:center;gap:4px}}
.leg-sw{{display:inline-block;width:10px;height:10px;border-radius:2px}}
.hist-stats{{display:grid;grid-template-columns:repeat(4,1fr);gap:8px;margin-top:8px}}
@media (max-width:520px){{.hist-stats{{grid-template-columns:repeat(2,1fr)}}}}
.stat-card{{border:1px solid #d0d7de;border-radius:8px;padding:8px 10px;background:#f6f8fa}}
.stat-lbl{{font-size:10px;color:#57606a;margin-bottom:2px}}
.stat-val{{font-size:13px;font-weight:700;color:#1f2328}}
.tabs{{flex-wrap:wrap}}
.btn-grid{{display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-top:8px}}
.btn-grid button{{margin-top:0}}
button.ok-btn{{background:#1a7f37}}
button.warn-btn{{background:#bf8700}}
button.off-btn{{background:#cf222e}}
button.btn-neutral{{background:#f6f8fa;color:#24292f;border:2px solid #d0d7de}}
button.btn-neutral.is-active{{background:#ddf4ff;color:#0969da;border-color:#1f6feb;box-shadow:0 0 0 1px rgba(31,111,235,.25)}}
button:disabled{{opacity:0.48;cursor:not-allowed}}
.badge{{display:inline-block;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:600;background:#eef1f4;color:#24292f}}
.badge.on{{background:#dafbe1;color:#1a7f37}}
.badge.vac{{background:#fff8c5;color:#9a6700}}
.badge-btn{{cursor:pointer;border:1px solid #d4a72c;margin:0;width:auto;display:inline-flex;align-items:center;gap:4px;padding:3px 9px;font-size:11px;font-weight:600}}
.diff-pop{{display:none;margin-top:6px;padding:8px 10px;border:1px solid #d4a72c;border-radius:8px;background:#fffdf2;font-size:11.5px;color:#24292f}}
.diff-pop.open{{display:block}}
.diff-pop ul{{margin:4px 0 0;padding-left:16px}}
.diff-pop li{{margin:2px 0}}
.toast-wrap{{position:fixed;top:12px;left:50%;transform:translateX(-50%);width:calc(100% - 24px);max-width:560px;z-index:9999;pointer-events:none}}
.toast{{pointer-events:auto;display:flex;align-items:flex-start;justify-content:space-between;gap:10px;padding:11px 14px;border-radius:10px;font-size:13px;font-weight:600;box-shadow:0 6px 20px rgba(0,0,0,.16);border:1px solid transparent;transition:opacity .3s ease,transform .3s ease}}
.toast.ok{{background:#dafbe1;color:#116329;border-color:#4ac26b}}
.toast.err{{background:#ffebe9;color:#a40e26;border-color:#ff8182}}
.toast.hide{{opacity:0;transform:translateY(-8px);pointer-events:none}}
.toast-close{{margin:0;padding:0 4px;width:auto;background:transparent;color:inherit;font-size:16px;line-height:1;font-weight:700;cursor:pointer;border:0;flex-shrink:0}}
.pwa-bar{{display:none;align-items:center;justify-content:space-between;gap:10px;margin:0 0 12px;padding:8px 12px;border:1px solid #bfdbfe;border-radius:10px;background:#eff6ff;font-size:12.5px;color:#1e3a8a}}
.pwa-bar.show{{display:flex}}
.pwa-btn{{margin:0;width:auto;padding:6px 12px;font-size:12.5px;border-radius:7px;background:#1f6feb;color:#fff;flex-shrink:0}}
.pwa-close{{margin:0;width:auto;padding:2px 6px;background:transparent;color:#1e3a8a;font-size:15px;line-height:1;border:0}}
@media (display-mode: standalone){{[data-pwa-hide="1"]{{display:none}}}}
body.is-pwa{{max-width:100%;margin:0;padding:0}}
body.is-pwa .card{{border:0;border-radius:0;padding:12px;min-height:100vh;box-shadow:none}}
body.is-pwa [data-pwa-hide="1"]{{display:none}}
body.is-pwa .tabs{{flex-wrap:nowrap;overflow-x:auto;gap:6px;padding-bottom:8px}}
body.is-pwa .tab{{flex:1 0 auto;text-align:center;padding:8px 10px}}
body.is-pwa .row{{grid-template-columns:1fr}}
body.is-pwa input[type=text],body.is-pwa input[type=password],body.is-pwa input[type=email],body.is-pwa input[type=number],body.is-pwa input[type=time],body.is-pwa input[type=date],body.is-pwa select{{font-size:16px;padding:10px 12px}}
.hist-chart-wrap svg{{cursor:zoom-in}}
.hist-zoom-ov{{display:none;position:fixed;inset:0;z-index:9998;background:rgba(15,23,42,.92);align-items:center;justify-content:center;padding:14px}}
.hist-zoom-ov.open{{display:flex}}
.hist-zoom-stage{{position:relative;background:#fff;border-radius:10px;padding:10px 12px;width:94vw;max-width:1100px;max-height:92vh;overflow:auto;box-shadow:0 12px 32px rgba(0,0,0,.35)}}
.hist-zoom-stage svg{{width:100%;height:auto;display:block}}
.hist-zoom-close{{position:fixed;top:12px;right:14px;z-index:9999;width:36px;height:36px;margin:0;padding:0;border-radius:999px;background:#fff;color:#1f2328;font-size:22px;line-height:1;font-weight:700;border:1px solid #d0d7de;box-shadow:0 4px 12px rgba(0,0,0,.22)}}
@media (orientation:portrait){{
  .hist-zoom-stage{{width:92vh;max-width:none;max-height:92vw;transform:rotate(90deg)}}
}}
.nav-spin-ov{{display:none;position:fixed;inset:0;z-index:9998;background:rgba(255,255,255,.55);align-items:center;justify-content:center}}
.nav-spin-ov.show{{display:flex}}
.nav-spin-ring{{width:34px;height:34px;border:3px solid #d0d7de;border-top-color:#1f6feb;border-radius:50%;animation:navspin .7s linear infinite}}
@keyframes navspin{{to{{transform:rotate(360deg)}}}}
</style>
</head>
<body><div class="card"><div id="pwaInstallWrap" class="pwa-bar"><span>Установить Prana как приложение</span><button type="button" id="pwaInstallBtn" class="pwa-btn">Установить</button></div><div id="pwaIosHint" class="pwa-bar"><span>Для установки на iPhone: <b>Поделиться</b> &rarr; <b>На экран &laquo;Домой&raquo;</b></span><button type="button" id="pwaIosClose" class="pwa-close" aria-label="Скрыть">&times;</button></div>{body_html}</div>
<div id="histZoomOverlay" class="hist-zoom-ov" role="dialog" aria-modal="true" aria-label="Увеличенный график"><button type="button" id="histZoomClose" class="hist-zoom-close" aria-label="Закрыть">&times;</button><div id="histZoomStage" class="hist-zoom-stage"></div></div>
<div id="navSpinner" class="nav-spin-ov" aria-hidden="true"><div class="nav-spin-ring"></div></div>
<script>
if('serviceWorker' in navigator){{navigator.serviceWorker.register('/sw.js',{{scope:'/'}}).catch(function(){{}});}}
(function(){{
  var isStandalone=(window.matchMedia&&window.matchMedia('(display-mode: standalone)').matches)||window.navigator.standalone===true;
  if(isStandalone){{
    document.body.classList.add('is-pwa');
    var activeTabLink=document.querySelector('.tabs .tab.active');
    var activeHref=activeTabLink?(activeTabLink.getAttribute('href')||''):'';
    var isSettingsTab=activeTabLink&&(activeHref==='/settings'||activeHref.indexOf('tab=settings')!==-1);
    if(isSettingsTab){{document.body.classList.add('pwa-tab-settings');}}
    return;
  }}
  var wrap=document.getElementById('pwaInstallWrap');
  var btn=document.getElementById('pwaInstallBtn');
  var iosHint=document.getElementById('pwaIosHint');
  var iosClose=document.getElementById('pwaIosClose');
  var deferredPrompt=null;
  window.addEventListener('beforeinstallprompt',function(e){{
    e.preventDefault();
    deferredPrompt=e;
    if(wrap)wrap.classList.add('show');
    if(iosHint)iosHint.classList.remove('show');
  }});
  if(btn){{
    btn.addEventListener('click',function(){{
      if(!deferredPrompt)return;
      deferredPrompt.prompt();
      deferredPrompt.userChoice.then(function(){{deferredPrompt=null;if(wrap)wrap.classList.remove('show');}}).catch(function(){{}});
    }});
  }}
  var isIos=/iphone|ipad|ipod/i.test(navigator.userAgent||'');
  var dismissed=false;
  try{{dismissed=localStorage.getItem('prana_pwa_ios_dismissed')==='1';}}catch(_e){{}}
  if(isIos&&!dismissed&&iosHint){{iosHint.classList.add('show');}}
  if(iosClose&&iosHint){{
    iosClose.addEventListener('click',function(){{
      iosHint.classList.remove('show');
      try{{localStorage.setItem('prana_pwa_ios_dismissed','1');}}catch(_e){{}}
    }});
  }}
}})();
(function(){{
  var wraps=document.querySelectorAll('.toast-wrap');
  function clearToasts(){{
    document.querySelectorAll('.toast-wrap').forEach(function(w){{if(w&&w.parentNode)w.parentNode.removeChild(w);}});
  }}
  window.addEventListener('pageshow',function(e){{if(e.persisted)clearToasts();}});
  try{{
    var nav=window.performance&&performance.getEntriesByType?performance.getEntriesByType('navigation')[0]:null;
    if(nav&&nav.type==='back_forward'){{clearToasts();}}
  }}catch(_e){{}}
  wraps.forEach(function(w){{
    var t=w.querySelector('.toast');
    if(!t)return;
    var closeBtn=t.querySelector('.toast-close');
    function dismiss(){{t.classList.add('hide');setTimeout(function(){{if(w&&w.parentNode)w.parentNode.removeChild(w);}},320);}}
    if(closeBtn)closeBtn.addEventListener('click',function(e){{e.stopPropagation();dismiss();}});
    t.addEventListener('click',dismiss);
    if(t.getAttribute('data-toast-kind')==='ok'){{setTimeout(dismiss,3500);}}
  }});
}})();
document.querySelectorAll('form[data-dirty-guard="1"]').forEach(function(form){{
  var btn=form.querySelector('button[type="submit"]');
  if(!btn)return;
  var fields=Array.prototype.slice.call(form.querySelectorAll('select,input:not([type=hidden])'));
  var init=fields.map(function(el){{return el.type==='checkbox'?String(el.checked):String(el.value);}});
  function sync(){{
    var dirty=fields.some(function(el,i){{
      var cur=el.type==='checkbox'?String(el.checked):String(el.value);
      return cur!==init[i];
    }});
    btn.disabled=!dirty;
  }}
  fields.forEach(function(el){{
    el.addEventListener('change',sync);
    el.addEventListener('input',sync);
  }});
  sync();
}});
(function(){{
  var ov=document.getElementById('histZoomOverlay');
  var st=document.getElementById('histZoomStage');
  var cl=document.getElementById('histZoomClose');
  if(!ov||!st)return;
  function closeOv(){{ov.classList.remove('open');st.innerHTML='';}}
  document.querySelectorAll('.hist-chart-wrap svg').forEach(function(svg){{
    svg.addEventListener('click',function(){{
      st.innerHTML='';
      st.appendChild(svg.cloneNode(true));
      ov.classList.add('open');
    }});
  }});
  if(cl)cl.addEventListener('click',closeOv);
  ov.addEventListener('click',function(e){{if(e.target===ov)closeOv();}});
  document.addEventListener('keydown',function(e){{if(e.key==='Escape'&&ov.classList.contains('open'))closeOv();}});
}})();
(function(){{
  var sp=document.getElementById('navSpinner');
  if(!sp)return;
  var tm=null;
  function startSpin(){{
    if(tm)clearTimeout(tm);
    tm=setTimeout(function(){{sp.classList.add('show');}},180);
  }}
  function stopSpin(){{
    if(tm){{clearTimeout(tm);tm=null;}}
    sp.classList.remove('show');
  }}
  document.querySelectorAll('.tabs .tab').forEach(function(a){{
    a.addEventListener('click',function(e){{
      if(e.metaKey||e.ctrlKey||e.shiftKey||e.altKey||e.button!==0)return;
      startSpin();
    }});
  }});
  document.querySelectorAll('form').forEach(function(f){{
    f.addEventListener('submit',startSpin);
  }});
  document.querySelectorAll('form.hist-box select').forEach(function(s){{
    s.addEventListener('change',startSpin);
  }});
  window.addEventListener('pageshow',stopSpin);
}})();
</script>
</body>
</html>"""
    headers = {"Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store", **(extra_headers or {})}
    return {"statusCode": 200, "headers": headers, "body": page}


def _render_timezone_select(active_tz_name: str) -> str:
    options_list = list(SUPPORTED_TIMEZONES)
    if active_tz_name and active_tz_name not in options_list:
        options_list.insert(0, active_tz_name)
    opts_html = []
    for tz_item in options_list:
        sel = "selected" if tz_item == active_tz_name else ""
        opts_html.append(f'<option value="{html.escape(tz_item)}" {sel}>{html.escape(tz_item)}</option>')
    return "".join(opts_html)




def _fmt_num(val: Any, suffix: str = "", signed: bool = False, digits: int = 2) -> str:
    if val is None or isinstance(val, bool):
        return "—"
    try:
        num = float(val)
    except (ValueError, TypeError):
        return "—"
    if not math.isfinite(num):
        return "—"
    if digits == 0:
        txt = f"{int(round(num)):+d}" if signed else f"{int(round(num))}"
    else:
        fmt = f"{{:{'+' if signed else ''}.{digits}f}}"
        txt = fmt.format(num).rstrip("0").rstrip(".")
        if txt in ("", "-", "+"):
            txt = "0"
    return f"{txt}{suffix}"


def _fmt_bool(val: Any) -> str:
    if val is None:
        return "—"
    return "true" if bool(val) else "false"


def _fmt_local_ts(ts_iso: Any, tz: ZoneInfo, fmt: str = "%Y-%m-%d %H:%M:%S %Z") -> str:
    s = str(ts_iso or "").strip()
    if not s:
        return "—"
    dt = parse_utc_dt(s)
    return dt.astimezone(tz).strftime(fmt) if dt is not None else s


def _select_active_device(
    devices: list[dict[str, Any]],
    req_dev_id: str,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None, str]:
    ordered = sorted(
        devices,
        key=lambda d: (str(d.get("name") or "").lower(), str(d.get("id") or "")),
    )
    if not ordered:
        return [], None, ""
    req_id = str(req_dev_id or "").strip()
    selected = next((d for d in ordered if str(d.get("id") or "").strip() == req_id), ordered[0])
    dev_id = str(selected.get("id") or "").strip()
    return ordered, selected, dev_id


def _render_device_selector_form(
    tab_name: str,
    ordered: list[dict[str, Any]],
    selected_dev_id: str,
    label_text: str = "Рекуператор",
) -> str:
    opts = []
    for d in ordered:
        did = str(d.get("id") or "").strip()
        dname = str(d.get("name") or did or "Prana").strip()
        sel = "selected" if did == selected_dev_id else ""
        opts.append(f'<option value="{html.escape(did)}" {sel}>{html.escape(dname)}</option>')
    return f"""<form method="get" action="/settings" class="hist-box">
<input type="hidden" name="tab" value="{html.escape(tab_name)}">
<label for="sel_dev_{html.escape(tab_name)}" style="margin-top:0">{html.escape(label_text)}</label>
<select id="sel_dev_{html.escape(tab_name)}" name="device_id" onchange="this.form.submit()">{"".join(opts)}</select>
<noscript><button type="submit" style="margin-top:8px">Выбрать</button></noscript>
</form>"""


def _render_no_devices_notice() -> str:
    return (
        '<div class="dev">'
        '<p class="meta" style="margin:0 0 8px">Устройства ещё не привязаны. Сначала выполните привязку пары «рекуператор–датчик».</p>'
        '<a class="tab" href="/settings">Перейти в Настройки</a>'
        '</div>'
    )


def _format_override_badge(win_info: dict[str, Any], user_tz: Any) -> str:
    ov_mode = str(win_info.get("override_mode") or "")
    ov_until_iso = win_info.get("override_until")
    if not (win_info.get("override_active") and ov_until_iso):
        return ""
    ov_dt = parse_utc_dt(ov_until_iso)
    ov_hhmm = ov_dt.astimezone(user_tz).strftime("%H:%M") if ov_dt is not None else str(ov_until_iso)
    if ov_mode == "force_in":
        return f' <span class="badge on">Досрочный старт до {html.escape(ov_hhmm)}</span>'
    if ov_mode == "force_out":
        return f' <span class="badge vac">Досрочный стоп до {html.escape(ov_hhmm)}</span>'
    return ""


def _render_control_tab(
    devices: list[dict[str, Any]],
    rules_by_id: dict[str, dict[str, Any]],
    lookahead_by_id: dict[str, dict[str, Any]],
    req_dev_id: str,
    active_tz: Any = None,
) -> str:
    ordered, dev, dev_id = _select_active_device(devices, req_dev_id)
    if not dev:
        return _render_no_devices_notice()

    selector_html = _render_device_selector_form("control", ordered, dev_id)
    rule = rules_by_id.get(dev_id) or {}
    st = dev.get("state") if isinstance(dev.get("state"), dict) else {}
    ls = dev.get("last_sensor") if isinstance(dev.get("last_sensor"), dict) else {}

    is_on = bool(st.get("is_on", False))
    cur_speed = str(st.get("speed") or "low").strip()
    mini_heater = bool(st.get("mini_heater", False))
    auto_co2 = bool(dev.get("auto_co2", True))
    vacation_mode = bool(dev.get("vacation_mode", False))

    win_start = normalize_hhmm(rule.get("window_start"))
    win_end = normalize_hhmm(rule.get("window_end"))

    co2_str = f"{_fmt_num(ls.get('co2_ppm'), ' ppm', digits=0)}"
    temp_str = f"{_fmt_num(ls.get('temperature'), ' °C', digits=1)}"

    now_utc = datetime.now(timezone.utc)
    user_tz = active_tz if active_tz is not None else get_user_tz(str(dev.get("user_id") or rule.get("user_id") or ""))
    now_local = now_utc.astimezone(user_tz)
    lh_state = lookahead_by_id.get(dev_id) or {}
    win_info = resolve_effective_window(now_local, win_start, win_end, lh_state, now_utc=now_utc)
    eff_in_window = bool(win_info.get("in_window"))
    has_window = bool(win_info.get("has_window"))
    ov_badge = _format_override_badge(win_info, user_tz)

    on_badge = '<span class="badge on">ВКЛ</span>' if is_on else '<span class="badge">ВЫКЛ</span>'
    auto_badge = '<span class="badge on">Авто CO₂: ВКЛ</span>' if auto_co2 else '<span class="badge vac">Авто CO₂: ВЫКЛ</span>'
    vac_badge = '<span class="badge vac">Отпуск: ВКЛ</span>' if vacation_mode else '<span class="badge">Отпуск: ВЫКЛ</span>'

    telemetry_ts_str = _fmt_local_ts(ls.get("updated_at") or dev.get("updated_at"), user_tz, fmt="%d.%m %H:%M")
    status_html = (
        '<div class="dev">'
        f'<div style="display:flex;flex-wrap:wrap;gap:6px;margin-bottom:6px">{on_badge} {auto_badge} {vac_badge}{ov_badge}</div>'
        f'<div class="meta">Скорость: <code>{html.escape(cur_speed)}</code> | Подогрев: <code>{_fmt_bool(mini_heater)}</code> | CO₂: <code>{html.escape(co2_str)}</code> | T: <code>{html.escape(temp_str)}</code> | Телеметрия: <code>{html.escape(telemetry_ts_str)}</code></div>'
        '</div>'
    )

    speed_opts = []
    for sp_val, sp_lbl in (
        ("quiet", "Тихая (quiet)"),
        ("low", "Низкая (low)"),
        ("medium", "Средняя (medium)"),
        ("high", "Высокая (high)"),
        ("turbo", "Турбо (turbo)"),
    ):
        sel = "selected" if cur_speed == sp_val else ""
        speed_opts.append(f'<option value="{sp_val}" {sel}>{sp_lbl}</option>')

    cmd_html = f"""<div class="dev">
<h2 style="margin-top:0">Оперативные команды</h2>
<form method="post" action="/settings?tab=control&device_id={urllib.parse.quote(dev_id)}">
<input type="hidden" name="action" value="control_cmd">
<input type="hidden" name="device_id" value="{html.escape(dev_id)}">
<div class="btn-grid">
  <button type="submit" name="power_cmd" value="on" class="btn-neutral{' is-active' if is_on else ''}">Включить</button>
  <button type="submit" name="power_cmd" value="off" class="btn-neutral{' is-active' if not is_on else ''}">Выключить</button>
</div>
</form>
<form method="post" action="/settings?tab=control&device_id={urllib.parse.quote(dev_id)}" style="margin-top:10px" data-dirty-guard="1">
<input type="hidden" name="action" value="control_cmd">
<input type="hidden" name="device_id" value="{html.escape(dev_id)}">
<div class="row">
  <div>
    <label for="ctrl_speed">Скорость (fan_speed)</label>
    <select id="ctrl_speed" name="speed_cmd">{"".join(speed_opts)}</select>
  </div>
  <div>
    <label for="ctrl_prog">Режим (program)</label>
    <select id="ctrl_prog" name="program_cmd">
      <option value="normal" {'selected' if not mini_heater else ''}>Обычный (normal)</option>
      <option value="heat" {'selected' if mini_heater else ''}>Подогрев (heat)</option>
    </select>
  </div>
</div>
<button type="submit" disabled>Применить скорость и подогрев</button>
</form>
</div>"""

    cycle_btn_html = ""
    if has_window:
        if eff_in_window:
            cycle_btn_html = '\n  <button type="submit" name="mode_cmd" value="cycle_stop" class="btn-neutral">Завершить цикл</button>'
        else:
            cycle_btn_html = '\n  <button type="submit" name="mode_cmd" value="cycle_start" class="btn-neutral">Запустить цикл</button>'

    modes_html = f"""<div class="dev">
<h2 style="margin-top:0">Режимы автоматики</h2>
<form method="post" action="/settings?tab=control&device_id={urllib.parse.quote(dev_id)}">
<input type="hidden" name="action" value="control_modes">
<input type="hidden" name="device_id" value="{html.escape(dev_id)}">
<div class="btn-grid">
  <button type="submit" name="mode_cmd" value="{'vac_off' if vacation_mode else 'vac_on'}" class="btn-neutral{' is-active' if vacation_mode else ''}">Отпуск</button>{cycle_btn_html}
</div>
</form>
</div>"""

    return selector_html + status_html + cmd_html + modes_html


def _render_profiles_tab(
    devices: list[dict[str, Any]],
    rules_by_id: dict[str, dict[str, Any]],
    user_id: str,
    req_dev_id: str,
    active_tz: ZoneInfo,
    load_profiles_fn: Any = None,
) -> str:
    ordered, dev, dev_id = _select_active_device(devices, req_dev_id)
    if not dev:
        return _render_no_devices_notice()

    selector_html = _render_device_selector_form("profiles", ordered, dev_id)
    dev_name = str(dev.get("name") or dev_id).strip()
    rule = rules_by_id.get(dev_id) or {}
    cur_profile_id = str(rule.get("profile_id") or "").strip()
    profiles_loader = load_profiles_fn or load_prana_room_profiles
    profiles = profiles_loader(user_id, wait_timeout=1.5)
    dev_q = urllib.parse.quote(dev_id)

    if profiles:
        matched_prof = next((p for p in profiles if str(p.get("profile_id") or "") == cur_profile_id), None)
        is_modified = bool(matched_prof and not is_prana_rule_matching_profile(rule, matched_prof))
        opts_list = [f'<option value="" {"selected" if not matched_prof else ""}>— Не выбран —</option>']
        prof_meta: dict[str, dict[str, str]] = {"": {"desc": "", "created": "—"}}
        for p in profiles:
            pid = str(p.get("profile_id") or "")
            pname = str(p.get("profile_name") or pid)
            sel = "selected" if matched_prof and pid == cur_profile_id else ""
            opts_list.append(f'<option value="{html.escape(pid)}" {sel}>{html.escape(pname)}</option>')
            c_lbl = _fmt_local_ts(p.get("created_at") or p.get("updated_at"), active_tz)
            prof_meta[pid] = {
                "desc": str(p.get("description") or ""),
                "created": c_lbl,
            }
        opts_html = "".join(opts_list)
        active_pid = cur_profile_id if matched_prof else ""
        first_info = prof_meta.get(active_pid, {"desc": "", "created": "—"})
        meta_json = html.escape(json.dumps(prof_meta, ensure_ascii=False))
        diffs = diff_prana_rule_from_profile(rule, matched_prof) if is_modified else []
        if is_modified:
            diff_items = "".join(
                f'<li><code>{html.escape(d["field"])}</code> ({html.escape(d["label"])}): '
                f'<b>{html.escape(d["old"])}</b> &rarr; <b>{html.escape(d["new"])}</b></li>'
                for d in diffs
            )
            diff_body = f'<ul>{diff_items}</ul>' if diff_items else '<div>Параметры отличаются от сохранённого профиля.</div>'
            cnt_lbl = f" ({len(diffs)})" if diffs else ""
            diff_badge = (
                '<div style="margin-top:6px">'
                f'<button type="button" class="badge vac badge-btn" aria-expanded="false" onclick="var p=document.getElementById(\'profDiffPop\');if(!p)return;var o=p.classList.toggle(\'open\');this.setAttribute(\'aria-expanded\',o?\'true\':\'false\');">Настройки изменены вручную{cnt_lbl} &#9662;</button>'
                f'<div id="profDiffPop" class="diff-pop"><div>Отличия от профиля (<b>было</b> &rarr; <b>стало</b>):</div>{diff_body}</div>'
                '</div>'
            )
        else:
            diff_badge = ""
        apply_disabled = "disabled" if not matched_prof else ""
        apply_html = f"""<div class="dev">
<h2 style="margin-top:0">Применить профиль комнаты</h2>
<form method="post" action="/settings?tab=profiles&device_id={dev_q}">
<input type="hidden" name="action" value="control_apply_profile">
<input type="hidden" name="device_id" value="{html.escape(dev_id)}">
<label for="ctrl_room_profile">Выберите профиль из БД</label>
<select id="ctrl_room_profile" name="profile_id" data-profiles="{meta_json}" onchange="var m=JSON.parse(this.getAttribute('data-profiles')||'{{}}');var x=m[this.value]||{{}};var d=document.getElementById('ctrl_profile_desc');if(d)d.textContent=x.desc||'';var c=document.getElementById('ctrl_profile_created');if(c)c.textContent=x.created||'—';var b=document.getElementById('ctrl_profile_apply_btn');if(b)b.disabled=!this.value;">
{opts_html}
</select>
{diff_badge}
<div class="meta" style="margin-top:8px">Создан: <strong id="ctrl_profile_created">{html.escape(first_info["created"])}</strong></div>
<div id="ctrl_profile_desc" class="meta" style="margin-top:4px">{html.escape(first_info["desc"])}</div>
<button id="ctrl_profile_apply_btn" type="submit" class="btn-neutral" style="margin-top:8px" {apply_disabled}>Применить профиль</button>
</form>
</div>"""
    else:
        apply_html = '<div class="dev"><h2 style="margin-top:0">Применить профиль комнаты</h2><div class="meta">Сохранённых профилей в БД пока нет.</div></div>'

    win_start = normalize_hhmm(rule.get("window_start"))
    win_end = normalize_hhmm(rule.get("window_end"))
    yellow_ppm = int(round(float(rule.get("yellow_ppm") if rule.get("yellow_ppm") is not None else CO2_YELLOW_PPM)))
    red_ppm = int(round(float(rule.get("red_ppm") if rule.get("red_ppm") is not None else CO2_RED_PPM)))
    black_ppm = int(round(float(rule.get("black_ppm") if rule.get("black_ppm") is not None else CO2_BLACK_PPM)))
    hyst_ppm = int(round(float(rule.get("hysteresis_ppm") if rule.get("hysteresis_ppm") is not None else CO2_HYSTERESIS_PPM)))
    auto_on = bool(rule.get("auto_co2") if rule.get("auto_co2") is not None else dev.get("auto_co2", True))
    pred_on = bool(rule.get("predictive_enabled") if rule.get("predictive_enabled") is not None else CO2_PREDICTIVE_ENABLED)
    ign_neg = bool(rule.get("ignore_negative_slope") if rule.get("ignore_negative_slope") is not None else CO2_IGNORE_NEGATIVE_SLOPE)
    win_min = int(rule.get("window_minutes") or CO2_WINDOW_MINUTES)
    la_min = int(rule.get("look_ahead_minutes") or CO2_LOOK_AHEAD_MINUTES)
    min_r2_val = float(rule.get("min_r2") if rule.get("min_r2") is not None else CO2_MIN_R2)
    min_slope_val = float(rule.get("min_slope_ppm_h") if rule.get("min_slope_ppm_h") is not None else CO2_MIN_SLOPE_PPM_H)
    min_hold_val = int(rule.get("min_hold_minutes") if rule.get("min_hold_minutes") is not None else CO2_MIN_HOLD_MINUTES)
    min_pts_val = int(rule.get("min_points") or CO2_MIN_POINTS)
    sp_g = str(rule.get("speed_green") or AUTO_SPEED_GREEN).strip()
    sp_y = str(rule.get("speed_yellow") or AUTO_SPEED_YELLOW).strip()
    sp_r = str(rule.get("speed_red") or AUTO_SPEED_RED).strip()
    sp_b = str(rule.get("speed_black") or AUTO_SPEED_BLACK).strip()

    def _sp_opts(selected: str) -> str:
        return "".join(
            f'<option value="{v}" {"selected" if selected == v else ""}>{lbl}</option>'
            for v, lbl in (
                ("quiet", "Тихая (quiet)"),
                ("low", "Низкая (low)"),
                ("medium", "Средняя (medium)"),
                ("high", "Высокая (high)"),
                ("turbo", "Турбо (turbo)"),
            )
        )

    save_html = f"""<div class="dev">
<h2 style="margin-top:0">Сохранить текущие настройки как профиль</h2>
<div class="meta">Будут сохранены все текущие правила контура устройства <code>{html.escape(dev_name)}</code>. Привязка текущего устройства к выбранному профилю при сохранении не меняется.</div>
<form method="post" action="/settings?tab=profiles&device_id={dev_q}">
<input type="hidden" name="action" value="profile_save">
<input type="hidden" name="device_id" value="{html.escape(dev_id)}">
<label for="prof_new_name">Название профиля</label>
<input id="prof_new_name" type="text" name="profile_name" required maxlength="80" placeholder="Например: Спальня (ночь)">
<label for="prof_new_desc">Описание</label>
<input id="prof_new_desc" type="text" name="description" maxlength="400" placeholder="Необязательно — если оставить пустым, заполнится сводкой параметров">
<button type="submit" style="margin-top:10px">Сохранить профиль</button>
</form>
</div>"""

    params_html = f"""<div class="dev">
<h2 style="margin-top:0">Параметры контура регулирования</h2>
<form method="post" action="/settings?tab=profiles&device_id={dev_q}">
<input type="hidden" name="action" value="control_params">
<input type="hidden" name="device_id" value="{html.escape(dev_id)}">
<div class="row">
  <div>
    <label for="ctrl_win_start">Начало окна регулирования</label>
    <input id="ctrl_win_start" type="time" name="win_start" value="{html.escape(win_start)}">
  </div>
  <div>
    <label for="ctrl_win_end">Конец окна регулирования</label>
    <input id="ctrl_win_end" type="time" name="win_end" value="{html.escape(win_end)}">
  </div>
</div>
<div class="meta">Пустые поля = круглосуточно 24/7; поддерживается ночное окно (например, 22:00 – 10:00).</div>
<div class="row">
  <div>
    <label for="ctrl_yellow">Порог Жёлтый (ppm)</label>
    <input id="ctrl_yellow" type="number" name="yellow_ppm" min="400" max="2000" step="10" value="{yellow_ppm}">
  </div>
  <div>
    <label for="ctrl_red">Порог Красный (ppm)</label>
    <input id="ctrl_red" type="number" name="red_ppm" min="500" max="3000" step="10" value="{red_ppm}">
  </div>
</div>
<div class="row">
  <div>
    <label for="ctrl_black">Порог Чёрный (ppm)</label>
    <input id="ctrl_black" type="number" name="black_ppm" min="600" max="5000" step="10" value="{black_ppm}">
  </div>
  <div>
    <label for="ctrl_hyst">Гистерезис CO₂ (ppm)</label>
    <input id="ctrl_hyst" type="number" name="hysteresis_ppm" min="10" max="300" step="5" value="{hyst_ppm}">
  </div>
</div>
<details class="mapping-box">
  <summary>Advanced: автоматика, предиктор и скорости по зонам</summary>
  <input type="hidden" name="has_advanced" value="1">
  <div style="margin-top:8px">
    <label style="display:flex;align-items:center;gap:8px;margin:6px 0;font-weight:600;cursor:pointer">
      <input type="checkbox" name="auto_co2" value="1" style="width:auto" {'checked' if auto_on else ''}>
      Включить автоматическое регулирование по CO₂
    </label>
    <label style="display:flex;align-items:center;gap:8px;margin:6px 0;font-weight:600;cursor:pointer">
      <input type="checkbox" name="predictive_enabled" value="1" style="width:auto" {'checked' if pred_on else ''}>
      Включить OLS-предиктор роста CO₂
    </label>
  </div>
  <div class="row">
    <div>
      <label for="ctrl_sp_green">Скорость: зелёная зона</label>
      <select id="ctrl_sp_green" name="speed_green">{_sp_opts(sp_g)}</select>
    </div>
    <div>
      <label for="ctrl_sp_yellow">Скорость: жёлтая зона</label>
      <select id="ctrl_sp_yellow" name="speed_yellow">{_sp_opts(sp_y)}</select>
    </div>
  </div>
  <div class="row">
    <div>
      <label for="ctrl_sp_red">Скорость: красная зона</label>
      <select id="ctrl_sp_red" name="speed_red">{_sp_opts(sp_r)}</select>
    </div>
    <div>
      <label for="ctrl_sp_black">Скорость: чёрная зона</label>
      <select id="ctrl_sp_black" name="speed_black">{_sp_opts(sp_b)}</select>
    </div>
  </div>
  <div class="row">
    <div>
      <label for="ctrl_win_min">Окно регрессии (мин)</label>
      <input id="ctrl_win_min" type="number" name="window_minutes" min="5" max="240" step="5" value="{win_min}">
    </div>
    <div>
      <label for="ctrl_la_min">Горизонт прогноза (мин)</label>
      <input id="ctrl_la_min" type="number" name="look_ahead_minutes" min="5" max="240" step="5" value="{la_min}">
    </div>
  </div>
  <div class="row">
    <div>
      <label for="ctrl_min_r2">Мин. достоверность R²</label>
      <input id="ctrl_min_r2" type="number" name="min_r2" min="0" max="1" step="0.05" value="{min_r2_val:.2f}">
    </div>
    <div>
      <label for="ctrl_min_slope">Мин. наклон (ppm/ч)</label>
      <input id="ctrl_min_slope" type="number" name="min_slope_ppm_h" min="0" max="500" step="5" value="{min_slope_val:.1f}">
    </div>
  </div>
  <div class="row">
    <div>
      <label for="ctrl_min_hold">Удержание (мин)</label>
      <input id="ctrl_min_hold" type="number" name="min_hold_minutes" min="0" max="240" step="5" value="{min_hold_val}">
    </div>
    <div>
      <label for="ctrl_min_pts">Мин. точек OLS</label>
      <input id="ctrl_min_pts" type="number" name="min_points" min="3" max="100" step="1" value="{min_pts_val}">
    </div>
  </div>
  <div style="margin-top:6px">
    <label style="display:flex;align-items:center;gap:8px;margin:4px 0;font-weight:600;cursor:pointer">
      <input type="checkbox" name="ignore_negative_slope" value="1" style="width:auto" {'checked' if ign_neg else ''}>
      Игнорировать отрицательный наклон тренда
    </label>
  </div>
</details>
<button type="submit">Сохранить параметры контура</button>
</form>
</div>"""

    return selector_html + apply_html + save_html + params_html


def _render_device_params_tables(
    devices: list[dict[str, Any]],
    rules_by_id: dict[str, dict[str, Any]],
    lookahead_by_id: dict[str, dict[str, Any]],
    active_tz: ZoneInfo,
    req_dev_id: str = "",
) -> str:
    ordered, dev, dev_id = _select_active_device(devices, req_dev_id)
    if not dev:
        return _render_no_devices_notice()

    selector_html = _render_device_selector_form("params", ordered, dev_id)
    dev_name = str(dev.get("name") or dev_id or "Prana").strip()
    rule = rules_by_id.get(dev_id) or {}
    lh = lookahead_by_id.get(dev_id) or {}
    st = dev.get("state") if isinstance(dev.get("state"), dict) else {}
    ls = dev.get("last_sensor") if isinstance(dev.get("last_sensor"), dict) else {}

    win_start = normalize_hhmm(rule.get("window_start"))
    win_end = normalize_hhmm(rule.get("window_end"))
    win_str = f"{win_start} – {win_end}" if (win_start and win_end) else "24/7"

    co2_str = f"{_fmt_num(ls.get('co2_ppm'), ' ppm', digits=0)} ({ls.get('co2_level') or '—'})"
    temp_hum = f"{_fmt_num(ls.get('temperature'), ' °C', digits=1)} / {_fmt_num(ls.get('humidity'), '%', digits=0)}"

    rows: list[tuple[str, str, str, bool]] = [
        ("Профиль устройства (prana_device_states)", "", "", True),
        ("prana_ha_device_id", str(dev.get("prana_ha_device_id") or "—"), "Идентификатор рекуператора Prana в Home Assistant", False),
        ("sensor_ha_device_id", str(dev.get("sensor_ha_device_id") or "—"), "Идентификатор датчика CO₂ в Home Assistant", False),
        ("auto_co2", _fmt_bool(rule.get("auto_co2") if rule.get("auto_co2") is not None else dev.get("auto_co2", True)), "Включено ли автоматическое регулирование скорости по CO₂", False),
        ("vacation_mode", _fmt_bool(dev.get("vacation_mode", False)), "Режим «Отпуск» (блокировка автоматики)", False),
        ("is_on / speed", f"{_fmt_bool(st.get('is_on', False))} / {st.get('speed') or '—'}", "Текущее питание и активная скорость", False),
        ("mini_heater", _fmt_bool(st.get("mini_heater", False)), "Состояние мини-догрева", False),
        ("co2_ppm (level)", co2_str, "Последнее измерение CO₂ и уровень", False),
        ("temperature / humidity", temp_hum, "Последние показания температуры и влажности", False),
        ("Пороги и скорости (prana_co2_regulation_rules)", "", "", True),
        ("profile_id", str(rule.get("profile_id") or "—"), "Идентификатор привязанного профиля комнаты", False),
        ("yellow / red / black", f"{_fmt_num(rule.get('yellow_ppm', CO2_YELLOW_PPM), digits=0)} / {_fmt_num(rule.get('red_ppm', CO2_RED_PPM), digits=0)} / {_fmt_num(rule.get('black_ppm', CO2_BLACK_PPM), digits=0)} ppm", "Пороги перехода в жёлтую, красную и чёрную зоны", False),
        ("hysteresis_ppm", _fmt_num(rule.get("hysteresis_ppm", CO2_HYSTERESIS_PPM), " ppm", digits=0), "Гистерезис при снижении CO₂", False),
        ("speed_green / yellow / red / black", f"{rule.get('speed_green') or AUTO_SPEED_GREEN} / {rule.get('speed_yellow') or AUTO_SPEED_YELLOW} / {rule.get('speed_red') or AUTO_SPEED_RED} / {rule.get('speed_black') or AUTO_SPEED_BLACK}", "Целевые скорости для зон CO₂", False),
        ("window_start / window_end", win_str, "Разрешённое окно работы (пустые поля = 24/7)", False),
        ("Предиктивное управление (OLS)", "", "", True),
        ("predictive_enabled", _fmt_bool(rule.get("predictive_enabled", CO2_PREDICTIVE_ENABLED)), "Упреждающее повышение скорости по тренду dCO₂/dt", False),
        ("window_minutes", _fmt_num(rule.get("window_minutes", CO2_WINDOW_MINUTES), " мин", digits=0), "Окно истории из prana_telemetry_points для расчёта тренда", False),
        ("look_ahead_minutes", _fmt_num(rule.get("look_ahead_minutes", CO2_LOOK_AHEAD_MINUTES), " мин", digits=0), "Горизонт прогноза CO₂ вперёд", False),
        ("min_r2 / min_slope_ppm_h", f"{_fmt_num(rule.get('min_r2', CO2_MIN_R2), digits=2)} / {_fmt_num(rule.get('min_slope_ppm_h', CO2_MIN_SLOPE_PPM_H), ' ppm/ч', digits=0)}", "Мин. достоверность R² и мин. наклон тренда", False),
        ("min_hold_minutes", _fmt_num(rule.get("min_hold_minutes", CO2_MIN_HOLD_MINUTES), " мин", digits=0), "Минимальное удержание повышенной скорости (и запас закрытия окна)", False),
        ("min_points / ignore_neg", f"{_fmt_num(rule.get('min_points', CO2_MIN_POINTS), digits=0)} / {_fmt_bool(rule.get('ignore_negative_slope', CO2_IGNORE_NEGATIVE_SLOPE))}", "Мин. точек в окне и игнорирование падения CO₂", False),
        ("Состояние предиктора (prana_co2_lookahead_state)", "", "", True),
        ("hold_until", _fmt_local_ts(lh.get("hold_until"), active_tz), "Время окончания активного удержания (hold)", False),
        ("last_slope_ppm_h", _fmt_num(lh.get("last_slope_ppm_h"), " ppm/ч", signed=True, digits=1), "Последняя оценённая скорость изменения CO₂", False),
        ("last_predicted_co2", _fmt_num(lh.get("last_predicted_co2"), " ppm", digits=0), "Последний прогноз CO₂ на горизонте", False),
        ("last_target_speed", str(lh.get("last_target_speed") or "—"), "Последняя целевая скорость автоматики", False),
    ]

    tr_html: list[str] = []
    for var_name, val_str, desc_str, is_sec in rows:
        if is_sec:
            tr_html.append(f'<tr class="sec"><td colspan="3">{html.escape(var_name)}</td></tr>')
        else:
            tr_html.append(
                f'<tr><td><code>{html.escape(var_name)}</code></td>'
                f'<td class="val">{html.escape(val_str)}</td>'
                f'<td class="desc">{html.escape(desc_str)}</td></tr>'
            )

    return (
        selector_html
        + f'<h2>{html.escape(dev_name)} (<code>{html.escape(dev_id)}</code>)</h2>'
        '<div class="tbl-wrap"><table class="ptbl">'
        '<thead><tr><th>Переменная</th><th>Значение</th><th>Описание</th></tr></thead>'
        f'<tbody>{"".join(tr_html)}</tbody>'
        '</table></div>'
    )


_parse_hhmm_tuple = parse_hhmm_tuple


def _telemetry_dt_to_interval_date(local_dt: datetime, win_start: str, win_end: str) -> date:
    st = _parse_hhmm_tuple(win_start)
    en = _parse_hhmm_tuple(win_end)
    if st and en and st > en:
        start_t = dt_time(st[0], st[1])
        if local_dt.time() >= start_t:
            return local_dt.date() + timedelta(days=1)
    return local_dt.date()


def _interval_bounds_for_date(
    target_date: date,
    win_start: str,
    win_end: str,
    active_tz: ZoneInfo,
) -> tuple[datetime, datetime, str]:
    st = _parse_hhmm_tuple(win_start)
    en = _parse_hhmm_tuple(win_end)
    if st and en:
        if st > en:
            start_local = datetime.combine(target_date - timedelta(days=1), dt_time(st[0], st[1]), tzinfo=active_tz)
            end_local = datetime.combine(target_date, dt_time(en[0], en[1]), tzinfo=active_tz)
        elif st < en:
            start_local = datetime.combine(target_date, dt_time(st[0], st[1]), tzinfo=active_tz)
            end_local = datetime.combine(target_date, dt_time(en[0], en[1]), tzinfo=active_tz)
        else:
            start_local = datetime.combine(target_date, dt_time(0, 0), tzinfo=active_tz)
            end_local = start_local + timedelta(days=1)
    else:
        start_local = datetime.combine(target_date, dt_time(0, 0), tzinfo=active_tz)
        end_local = start_local + timedelta(days=1)
    label = f"{start_local.strftime('%d.%m %H:%M')} - {end_local.strftime('%d.%m %H:%M')}"
    return start_local, end_local, label


def _build_available_intervals(
    min_ts: datetime | None,
    max_ts: datetime | None,
    win_start: str,
    win_end: str,
    active_tz: ZoneInfo,
    max_items: int = 7,
) -> list[dict[str, Any]]:
    if min_ts is not None and max_ts is not None:
        min_d = _telemetry_dt_to_interval_date(min_ts.astimezone(active_tz), win_start, win_end)
        max_d = _telemetry_dt_to_interval_date(max_ts.astimezone(active_tz), win_start, win_end)
        if max_d < min_d:
            max_d = min_d
    else:
        max_d = datetime.now(active_tz).date()
        min_d = max_d

    now_local = datetime.now(active_tz)
    items: list[dict[str, Any]] = [
        {
            "key": "last24h",
            "label": "Последние 24 часа",
            "win_start": now_local - timedelta(hours=24),
            "win_end": now_local,
            "plot_start": now_local - timedelta(hours=24),
            "plot_end": now_local,
            "is_rolling": True,
        }
    ]
    cur_d = max_d
    win_items = 0
    while cur_d >= min_d and win_items < max(1, int(max_items)):
        win_s, win_e, label = _interval_bounds_for_date(cur_d, win_start, win_end, active_tz)
        items.append({
            "key": cur_d.isoformat(),
            "label": label,
            "win_start": win_s,
            "win_end": win_e,
            "plot_start": win_s - timedelta(hours=1),
            "plot_end": win_e + timedelta(hours=1),
            "is_rolling": False,
        })
        cur_d -= timedelta(days=1)
        win_items += 1
    return items


def _svg_speed_style(spd: str) -> tuple[str, str, str]:
    if spd == "turbo":
        return "#fecaca", "#7f1d1d", "T"
    if spd == "high":
        return "#fee2e2", "#ef4444", "H"
    if spd == "medium":
        return "#fef3c7", "#f59e0b", "M"
    if spd == "quiet":
        return "#e0f2fe", "#0ea5e9", "Q"
    return "#dbeafe", "#38bdf8", "L"


def _prepare_co2_svg_points(
    points: list[dict[str, Any]],
    active_tz: ZoneInfo,
    red_ppm: float,
    black_ppm: float = 1350.0,
) -> tuple[list[tuple[datetime, float, bool, str]], float, float]:
    co2_vals: list[float] = []
    local_pts: list[tuple[datetime, float, bool, str]] = []
    for pt in points:
        raw_c = pt.get("co2_ppm")
        if raw_c is None or isinstance(raw_c, bool) or not math.isfinite(float(raw_c)) or float(raw_c) <= 0:
            continue
        c_val = float(raw_c)
        raw_ts = pt.get("ts")
        dt_utc = raw_ts if isinstance(raw_ts, datetime) else parse_utc_dt(raw_ts)
        if dt_utc is None:
            continue
        if dt_utc.tzinfo is None:
            dt_utc = dt_utc.replace(tzinfo=timezone.utc)
        dt_loc = dt_utc.astimezone(active_tz)
        is_on = bool(pt.get("is_on", False))
        spd_raw = str(pt.get("applied_speed") or pt.get("target_speed") or "").strip().lower()
        co2_vals.append(c_val)
        local_pts.append((dt_loc, c_val, is_on, spd_raw))

    y_min = max(300.0, math.floor((min(co2_vals + [400.0]) - 50.0) / 100.0) * 100.0)
    y_max = math.ceil((max(co2_vals + [max(red_ppm, black_ppm) + 100.0]) + 50.0) / 100.0) * 100.0
    if y_max <= y_min:
        y_max = y_min + 400.0
    return local_pts, y_min, y_max


def _compute_co2_history_stats(
    local_pts: list[tuple[datetime, float, bool, str]],
    yellow_ppm: float,
    win_start_local: datetime | None,
    win_end_local: datetime | None,
) -> dict[str, str]:
    if win_start_local is not None and win_end_local is not None:
        stat_pts = [p for p in local_pts if win_start_local <= p[0] <= win_end_local]
        if not stat_pts:
            stat_pts = local_pts
    else:
        stat_pts = local_pts

    n_pts = len(stat_pts)
    if n_pts == 0:
        return {"minmax": "—", "green_pct": "—", "on_pct": "—", "count": "0"}
    stat_c = [c for _, c, _, _ in stat_pts]
    in_green = sum(1 for _, c_val, _, _ in stat_pts if c_val < yellow_ppm)
    on_cnt = sum(1 for _, _, is_on, _ in stat_pts if is_on)
    return {
        "minmax": f"{int(round(min(stat_c)))} / {int(round(max(stat_c)))} ppm",
        "green_pct": f"{round(100.0 * in_green / n_pts)}%",
        "on_pct": f"{round(100.0 * on_cnt / n_pts)}%",
        "count": str(n_pts),
    }


def _render_co2_history_svg(
    points: list[dict[str, Any]],
    start_local: datetime,
    end_local: datetime,
    active_tz: ZoneInfo,
    yellow_ppm: float,
    red_ppm: float,
    win_start_local: datetime | None = None,
    win_end_local: datetime | None = None,
    black_ppm: float = 1350.0,
) -> tuple[str, dict[str, str]]:
    w, h = 560.0, 215.0
    ml, mr, mt, mb = 40.0, 12.0, 14.0, 26.0
    pw, ph = w - ml - mr, h - mt - mb
    local_pts, y_min, y_max = _prepare_co2_svg_points(points, active_tz, red_ppm, black_ppm=black_ppm)
    total_sec = max(60.0, (end_local - start_local).total_seconds())

    def sx(dt_val: datetime) -> float:
        ratio = max(0.0, min(1.0, (dt_val - start_local).total_seconds() / total_sec))
        return ml + ratio * pw

    def sy(val: float) -> float:
        return mt + (1.0 - (val - y_min) / (y_max - y_min)) * ph

    svg_parts: list[str] = [
        f'<svg viewBox="0 0 {int(w)} {int(h)}" width="100%" style="display:block;height:auto" role="img" aria-label="График CO2">',
        f'<rect x="{ml}" y="{mt}" width="{pw}" height="{ph}" fill="#fafbfc" stroke="#e1e4e8" stroke-width="1"/>',
    ]

    band_h = 6.0
    for idx, (dt_loc, _, is_on, spd) in enumerate(local_pts):
        if not is_on:
            continue
        dt_next = min(end_local, local_pts[idx + 1][0]) if idx + 1 < len(local_pts) else min(end_local, dt_loc + timedelta(minutes=10))
        x1, x2 = sx(dt_loc), sx(dt_next)
        if x2 > x1:
            bg_fill, bar_fill, _ = _svg_speed_style(spd)
            svg_parts.append(f'<rect x="{x1:.1f}" y="{mt:.1f}" width="{x2 - x1:.1f}" height="{ph:.1f}" fill="{bg_fill}" opacity="0.65"/>')
            svg_parts.append(f'<rect x="{x1:.1f}" y="{mt:.1f}" width="{x2 - x1:.1f}" height="{band_h:.1f}" fill="{bar_fill}" opacity="0.9"/>')

    y_yel, y_bot = sy(yellow_ppm), sy(y_min)
    svg_parts.append(f'<rect x="{ml:.1f}" y="{y_yel:.1f}" width="{pw:.1f}" height="{max(1.0, y_bot - y_yel):.1f}" fill="#dcfce7" opacity="0.55"/>')

    step_y = 200.0 if (y_max - y_min) <= 1200.0 else 400.0
    y_tick = y_min
    while y_tick <= y_max + 1e-6:
        yy = sy(y_tick)
        svg_parts.append(f'<line x1="{ml:.1f}" y1="{yy:.1f}" x2="{ml + pw:.1f}" y2="{yy:.1f}" stroke="#e5e8ec" stroke-width="0.8"/>')
        svg_parts.append(f'<text x="{ml - 4:.1f}" y="{yy + 3:.1f}" text-anchor="end" font-size="9.5" fill="#57606a">{int(round(y_tick))}</text>')
        y_tick += step_y

    for step_i in range(5):
        frac = step_i / 4.0
        dt_tick = start_local + timedelta(seconds=total_sec * frac)
        xx = ml + pw * frac
        svg_parts.append(f'<line x1="{xx:.1f}" y1="{mt:.1f}" x2="{xx:.1f}" y2="{mt + ph:.1f}" stroke="#eef1f4" stroke-width="0.8"/>')
        anchor = "start" if step_i == 0 else ("end" if step_i == 4 else "middle")
        svg_parts.append(f'<text x="{xx:.1f}" y="{mt + ph + 15:.1f}" text-anchor="{anchor}" font-size="9.5" fill="#57606a">{dt_tick.strftime("%H:%M")}</text>')

    for bnd_dt in (win_start_local, win_end_local):
        if bnd_dt is not None and start_local < bnd_dt < end_local:
            bx = sx(bnd_dt)
            svg_parts.append(f'<line x1="{bx:.1f}" y1="{mt:.1f}" x2="{bx:.1f}" y2="{mt + ph:.1f}" stroke="#94a3b8" stroke-width="1" stroke-dasharray="3,3"/>')

    y_red = sy(red_ppm)
    y_blk = sy(black_ppm)
    svg_parts.append(f'<line x1="{ml:.1f}" y1="{y_yel:.1f}" x2="{ml + pw:.1f}" y2="{y_yel:.1f}" stroke="#ca8a04" stroke-width="1.2" stroke-dasharray="4,3"/>')
    svg_parts.append(f'<line x1="{ml:.1f}" y1="{y_red:.1f}" x2="{ml + pw:.1f}" y2="{y_red:.1f}" stroke="#dc2626" stroke-width="1.2" stroke-dasharray="4,3"/>')
    svg_parts.append(f'<line x1="{ml:.1f}" y1="{y_blk:.1f}" x2="{ml + pw:.1f}" y2="{y_blk:.1f}" stroke="#1f2328" stroke-width="1.2" stroke-dasharray="4,3"/>')

    if local_pts:
        last_marker_x = -999.0
        prev_mode_key: tuple[bool, str] | None = None
        for dt_loc, _, is_on, spd in local_pts:
            cur_mode_key = (is_on, spd if is_on else "off")
            if prev_mode_key is not None and cur_mode_key != prev_mode_key:
                mx = sx(dt_loc)
                _, bar_fill, lbl = _svg_speed_style(spd)
                m_color = bar_fill if is_on else "#64748b"
                m_lbl = lbl if is_on else "OFF"
                svg_parts.append(f'<line x1="{mx:.1f}" y1="{mt + band_h:.1f}" x2="{mx:.1f}" y2="{mt + ph:.1f}" stroke="{m_color}" stroke-width="0.9" stroke-dasharray="2,2" opacity="0.75"/>')
                if mx - last_marker_x >= 16.0 and mx <= (ml + pw - 10.0):
                    svg_parts.append(f'<text x="{mx + 2:.1f}" y="{mt + band_h + 9:.1f}" font-size="8.5" font-weight="600" fill="{m_color}">{m_lbl}</text>')
                    last_marker_x = mx
            prev_mode_key = cur_mode_key

        poly_coords = " ".join(f"{sx(dt_loc):.1f},{sy(c_val):.1f}" for dt_loc, c_val, _, _ in local_pts)
        svg_parts.append(f'<polyline fill="none" stroke="#1d4ed8" stroke-width="2" stroke-linejoin="round" stroke-linecap="round" points="{poly_coords}"/>')
        pt_r = "3.5" if len(local_pts) <= 5 else "2.2"
        for dt_loc, c_val, _, _ in local_pts:
            svg_parts.append(f'<circle cx="{sx(dt_loc):.1f}" cy="{sy(c_val):.1f}" r="{pt_r}" fill="#1d4ed8"/>')

    svg_parts.append("</svg>")
    stats = _compute_co2_history_stats(local_pts, yellow_ppm, win_start_local, win_end_local)
    return "".join(svg_parts), stats


def _render_history_tab(
    user_id: str,
    devices: list[dict[str, Any]],
    rules_by_id: dict[str, dict[str, Any]],
    q_params: dict[str, str],
    active_tz: ZoneInfo,
    load_bounds_fn: Any = None,
    load_range_fn: Any = None,
    preloaded_bounds: tuple[Any, Any] | None = None,
) -> str:
    ordered, selected_dev, dev_id = _select_active_device(devices, str(q_params.get("device_id") or ""))
    if not selected_dev:
        return _render_no_devices_notice()

    rule = rules_by_id.get(dev_id) or {}
    win_start = normalize_hhmm(rule.get("window_start"))
    win_end = normalize_hhmm(rule.get("window_end"))

    bounds_loader = load_bounds_fn or load_co2_telemetry_bounds
    range_loader = load_range_fn or load_co2_telemetry_range
    min_ts, max_ts = preloaded_bounds if preloaded_bounds is not None else bounds_loader(user_id, dev_id, wait_timeout=1.5)
    def _has_valid_co2(pts: list[dict[str, Any]]) -> bool:
        for p in pts:
            v = p.get("co2_ppm")
            if v is None or isinstance(v, bool):
                continue
            try:
                if math.isfinite(float(v)) and float(v) > 0:
                    return True
            except (TypeError, ValueError):
                continue
        return False

    intervals = _build_available_intervals(min_ts, max_ts, win_start, win_end, active_tz, max_items=7)
    req_int = str(q_params.get("interval") or q_params.get("date") or "").strip()
    rolling_int = next((it for it in intervals if it.get("is_rolling")), intervals[0])
    default_win_int = next((it for it in intervals if not it.get("is_rolling")), rolling_int)

    if req_int:
        selected_int = next((it for it in intervals if it["key"] == req_int), default_win_int)
        points = range_loader(
            user_id,
            dev_id,
            selected_int["plot_start"].astimezone(timezone.utc),
            selected_int["plot_end"].astimezone(timezone.utc),
            wait_timeout=2.0,
        )
    else:
        selected_int = default_win_int
        points = range_loader(
            user_id,
            dev_id,
            selected_int["plot_start"].astimezone(timezone.utc),
            selected_int["plot_end"].astimezone(timezone.utc),
            wait_timeout=2.0,
        )
        if not _has_valid_co2(points) and selected_int["key"] != rolling_int["key"]:
            r_points = range_loader(
                user_id,
                dev_id,
                rolling_int["plot_start"].astimezone(timezone.utc),
                rolling_int["plot_end"].astimezone(timezone.utc),
                wait_timeout=2.0,
            )
            if _has_valid_co2(r_points):
                selected_int = rolling_int
                points = r_points

    win_s = selected_int["win_start"]
    win_e = selected_int["win_end"]
    plot_s = selected_int["plot_start"]
    plot_e = selected_int["plot_end"]

    try:
        yellow_ppm = float(rule.get("yellow_ppm") if rule.get("yellow_ppm") is not None else 700.0)
    except (ValueError, TypeError):
        yellow_ppm = 700.0
    try:
        red_ppm = float(rule.get("red_ppm") if rule.get("red_ppm") is not None else 1100.0)
    except (ValueError, TypeError):
        red_ppm = 1100.0
    if not math.isfinite(yellow_ppm) or yellow_ppm <= 0:
        yellow_ppm = 700.0
    if not math.isfinite(red_ppm) or red_ppm <= yellow_ppm:
        red_ppm = max(1100.0, yellow_ppm + 200.0)
    try:
        black_ppm = float(rule.get("black_ppm") if rule.get("black_ppm") is not None else CO2_BLACK_PPM)
    except (ValueError, TypeError):
        black_ppm = float(CO2_BLACK_PPM)
    if not math.isfinite(black_ppm) or black_ppm <= red_ppm:
        black_ppm = max(float(CO2_BLACK_PPM), red_ppm + 50.0)

    dev_options = []
    for d in ordered:
        did = str(d.get("id") or "").strip()
        dname = str(d.get("name") or did or "Prana").strip()
        sel = "selected" if did == dev_id else ""
        dev_options.append(f'<option value="{html.escape(did)}" {sel}>{html.escape(dname)}</option>')

    int_options = []
    for it in intervals:
        sel = "selected" if it["key"] == selected_int["key"] else ""
        int_options.append(f'<option value="{html.escape(it["key"])}" {sel}>{html.escape(it["label"])}</option>')

    dl_icon = '<svg width="16" height="16" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true"><path d="M2.75 14A1.75 1.75 0 0 1 1 12.25v-2.5a.75.75 0 0 1 1.5 0v2.5c0 .138.112.25.25.25h10.5a.25.25 0 0 0 .25-.25v-2.5a.75.75 0 0 1 1.5 0v2.5A1.75 1.75 0 0 1 13.25 14Z"/><path d="M7.25 7.689V2a.75.75 0 0 1 1.5 0v5.689l1.97-1.969a.749.749 0 1 1 1.06 1.06l-3.25 3.25a.749.749 0 0 1-1.06 0L4.22 6.78a.749.749 0 1 1 1.06-1.06l1.97 1.969Z"/></svg>'
    filter_html = f"""<form method="get" action="/settings" class="hist-box">
<input type="hidden" name="tab" value="history">
<div style="display:flex;gap:8px;align-items:flex-end;flex-wrap:wrap">
  <div style="flex:1;min-width:150px">
    <label for="hist_dev" style="margin-top:0">Рекуператор</label>
    <select id="hist_dev" name="device_id" onchange="this.form.submit()">{"".join(dev_options)}</select>
  </div>
  <div style="flex:1;min-width:170px">
    <label for="hist_interval" style="margin-top:0">Интервал телеметрии</label>
    <select id="hist_interval" name="interval" onchange="this.form.submit()">{"".join(int_options)}</select>
  </div>
  <div>
    <a class="btn-link" href="/api/v1/report?download=1" title="Скачать отчёт телеметрии (.md)" aria-label="Скачать отчёт (.md)" style="display:inline-flex;align-items:center;justify-content:center;width:38px;height:38px;padding:0;box-sizing:border-box">{dl_icon}</a>
  </div>
</div>
<noscript><button type="submit" style="margin-top:8px">Показать</button></noscript>
</form>"""

    win_desc = f"{win_start}–{win_end}" if (win_start and win_end) else "24/7"
    if selected_int.get("is_rolling"):
        sub_html = (
            f'<div class="hist-sub">Интервал: <code>{html.escape(selected_int["label"])}</code> '
            f'(скользящее окно 24 ч, пороги {int(round(yellow_ppm))} / {int(round(red_ppm))} / {int(round(black_ppm))} ppm)</div>'
        )
    else:
        sub_html = (
            f'<div class="hist-sub">Интервал: <code>{html.escape(selected_int["label"])}</code> '
            f'(масштаб ±1 ч, окно {html.escape(win_desc)}, пороги {int(round(yellow_ppm))} / {int(round(red_ppm))} / {int(round(black_ppm))} ppm)</div>'
        )

    if not _has_valid_co2(points):
        chart_html = '<div class="hist-chart-wrap"><p class="meta" style="margin:12px 4px">Нет данных телеметрии за выбранный интервал.</p></div>'
        stats = {"minmax": "—", "green_pct": "—", "on_pct": "—", "count": "0"}
    else:
        svg_html, stats = _render_co2_history_svg(
            points,
            plot_s,
            plot_e,
            active_tz,
            yellow_ppm,
            red_ppm,
            win_start_local=win_s,
            win_end_local=win_e,
            black_ppm=black_ppm,
        )
        chart_html = (
            '<div class="hist-chart-wrap">'
            f'{svg_html}'
            '<div class="hist-legend">'
            '<span><i class="leg-sw" style="background:#1d4ed8"></i>CO₂ (ppm)</span>'
            '<span><i class="leg-sw" style="background:#ca8a04"></i>Жёлтый</span>'
            '<span><i class="leg-sw" style="background:#dc2626"></i>Красный</span>'
            '<span><i class="leg-sw" style="background:#1f2328"></i>Чёрный</span>'
            '<span><i class="leg-sw" style="background:#38bdf8"></i>low</span>'
            '<span><i class="leg-sw" style="background:#f59e0b"></i>medium</span>'
            '<span><i class="leg-sw" style="background:#ef4444"></i>high</span>'
            '<span><i class="leg-sw" style="background:#7f1d1d"></i>turbo</span>'
            '</div></div>'
        )

    stats_html = (
        '<div class="hist-stats">'
        f'<div class="stat-card"><div class="stat-lbl">CO₂ мин / макс</div><div class="stat-val">{html.escape(stats["minmax"])}</div></div>'
        f'<div class="stat-card"><div class="stat-lbl">В зелёной зоне</div><div class="stat-val">{html.escape(stats["green_pct"])}</div></div>'
        f'<div class="stat-card"><div class="stat-lbl">Работа ON</div><div class="stat-val">{html.escape(stats["on_pct"])}</div></div>'
        f'<div class="stat-card"><div class="stat-lbl">Точек</div><div class="stat-val">{html.escape(stats["count"])}</div></div>'
        '</div>'
    )
    return filter_html + sub_html + chart_html + stats_html


def _toast_html(kind: str, msg: str) -> str:
    k = "err" if kind == "err" else "ok"
    return (
        '<div class="toast-wrap" role="status" aria-live="polite">'
        f'<div class="toast {k}" data-toast-kind="{k}">'
        f'<span>{html.escape(msg)}</span>'
        '<button type="button" class="toast-close" aria-label="Закрыть">&times;</button>'
        '</div></div>'
    )
# BUILD_END: bld-20261219T0310Z-f7a8b9c0 | src/settings_ui.py | limit history intervals to 7 windows plus last24h

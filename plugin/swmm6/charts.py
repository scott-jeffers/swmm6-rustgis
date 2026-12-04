"""Pages for results: time series charts (with observed data and goodness of fit), the
status report, and the run summary. Each is one self-contained HTML file (inline SVG and a
few lines of script, light and dark), opened in the browser, as profile.py's.
"""

from __future__ import annotations

import csv
import html as _html
import json
import math
import re
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np

# ---------------------------------------------------------------------------------------
# Observed data
# ---------------------------------------------------------------------------------------


def read_observed(path: Path) -> dict[str, list[tuple[datetime, float]]]:
    """Observed series from a CSV/TSV/DAT: a date-time column (or date and time columns),
    then one column per series, named in the header (an element's name, say). SWMM's own
    calibration file format (an element name line, then date time value lines) works too."""
    text = path.read_text(encoding="utf-8", errors="replace")
    lines = [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith(";")]
    if not lines:
        return {}
    # SWMM calibration format: a line with just a name, then "date time value" lines.
    if len(lines[0].split()) == 1 and not re.search(r"[,\t]", lines[0]):
        out: dict[str, list[tuple[datetime, float]]] = {}
        name = None
        for ln in lines:
            p = ln.split()
            if len(p) == 1:
                name = p[0]
                out[name] = []
            elif name and len(p) >= 3:
                t = _parse_dt(f"{p[0]} {p[1]}")
                if t:
                    out[name].append((t, float(p[2])))
        return out
    dialect = csv.Sniffer().sniff(lines[0], delimiters=",;\t ") if len(lines) > 1 else csv.excel
    rows = list(csv.reader(lines, dialect))
    head = [h.strip() for h in rows[0]]
    two = len(head) > 2 and head[0].lower() in ("date",) and head[1].lower() in ("time",)
    start = 2 if two else 1
    out = {h: [] for h in head[start:] if h}
    for r in rows[1:]:
        if len(r) <= start:
            continue
        t = _parse_dt(f"{r[0]} {r[1]}" if two else r[0])
        if t is None:
            continue
        for k, h in enumerate(head[start:]):
            if h and start + k < len(r):
                try:
                    out[h].append((t, float(r[start + k])))
                except ValueError:
                    pass
    return out


def _parse_dt(s: str) -> datetime | None:
    s = s.strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%m/%d/%Y %H:%M:%S", "%m/%d/%Y %H:%M", "%d.%m.%Y %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(s)
    except ValueError:
        return None


def fit(sim_t: list[datetime], sim: np.ndarray, obs: list[tuple[datetime, float]]) -> dict[str, float] | None:
    """Goodness of fit of a simulated series to observations, at the observations' times
    (the simulation interpolated linearly): NSE, KGE, R², RMSE, PBIAS and the peak error."""
    if len(obs) < 3 or len(sim_t) < 2:
        return None
    ts = np.array([t.timestamp() for t in sim_t])
    ot = np.array([t.timestamp() for t, _ in obs])
    ov = np.array([v for _, v in obs], dtype=float)
    keep = (ot >= ts[0]) & (ot <= ts[-1]) & np.isfinite(ov)
    if keep.sum() < 3:
        return None
    o = ov[keep]
    s = np.interp(ot[keep], ts, sim)
    om, sm = o.mean(), s.mean()
    ss = ((o - om) ** 2).sum()
    nse = 1 - ((s - o) ** 2).sum() / ss if ss > 0 else math.nan
    r = np.corrcoef(o, s)[0, 1] if o.std() > 0 and s.std() > 0 else math.nan
    alpha = s.std() / o.std() if o.std() > 0 else math.nan
    beta = sm / om if om != 0 else math.nan
    kge = 1 - math.sqrt((r - 1) ** 2 + (alpha - 1) ** 2 + (beta - 1) ** 2) if all(map(math.isfinite, (r, alpha, beta))) else math.nan
    return {
        "n": int(keep.sum()),
        "NSE": float(nse),
        "KGE": float(kge),
        "R2": float(r * r) if math.isfinite(r) else math.nan,
        "RMSE": float(math.sqrt(((s - o) ** 2).mean())),
        "PBIAS": float(100 * (s - o).sum() / o.sum()) if o.sum() != 0 else math.nan,
        "peak_error_pct": float(100 * (s.max() - o.max()) / o.max()) if o.max() != 0 else math.nan,
    }


# ---------------------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------------------


def series_page(title: str, panels: list[dict[str, Any]], note: str = "") -> str:
    """A page of charts, one per panel: {"title", "unit", "series": [{"name", "t": [iso],
    "v": [numbers], "observed": bool}], "fits": [{"name", ...fit}]}."""
    data = json.dumps({"title": title, "panels": panels, "note": note}, separators=(",", ":"), default=_num).replace("</", "<\\/")
    return SERIES_PAGE.replace("{{TITLE}}", _html.escape(title)).replace("{{DATA}}", data)


def _num(v: Any) -> Any:
    if isinstance(v, float) and not math.isfinite(v):
        return None
    if isinstance(v, (np.floating, np.integer)):
        return v.item()
    return str(v)


def report_page(title: str, rpt_text: str) -> str:
    """A status report (.rpt), with a contents list of its sections, warnings and errors
    marked."""
    sections = []
    body = []
    for line in rpt_text.splitlines():
        esc = _html.escape(line)
        if re.match(r"^\s*\*{5,}\s*$", line):
            continue
        m = re.match(r"^\s{2}([A-Z][A-Za-z0-9 /()-]{3,60})\s*$", line)
        if m and not line.strip().startswith(("--", "WARNING", "ERROR")) and len(line.strip().split()) <= 6:
            sid = f"s{len(sections)}"
            sections.append((sid, m.group(1).strip()))
            body.append(f'<h2 id="{sid}">{esc.strip()}</h2>')
            continue
        cls = "err" if re.search(r"\bERROR\b", line) else "warn" if re.search(r"\bWARNING\b", line) else ""
        body.append(f'<span class="{cls}">{esc}</span>' if cls else esc)
    nav = "".join(f'<a href="#{sid}">{_html.escape(name)}</a>' for sid, name in sections)
    warn = sum(1 for ln in rpt_text.splitlines() if "WARNING" in ln)
    err = sum(1 for ln in rpt_text.splitlines() if re.search(r"\bERROR\b", ln))
    return (
        REPORT_PAGE.replace("{{TITLE}}", _html.escape(title))
        .replace("{{NAV}}", nav)
        .replace("{{BODY}}", "\n".join(body))
        .replace("{{COUNTS}}", f"{err} errors, {warn} warnings")
    )


def summary_page(title: str, rows: list[dict[str, Any]], tables: dict[str, list[dict[str, Any]]]) -> str:
    """The run summary (groups of items and values) and the engine's summary tables."""
    out = ["<h2>Summary</h2><table><tr><th>Group</th><th>Item</th><th>Value</th></tr>"]
    for r in rows:
        out.append(
            f"<tr><td>{_html.escape(str(r.get('group', '')))}</td><td>{_html.escape(str(r.get('item', '')))}</td><td>{_html.escape(_fmt(r.get('value')))} {_html.escape(str(r.get('units') or ''))}</td></tr>"
        )
    out.append("</table>")
    for name, table in tables.items():
        if not table:
            continue
        cols = list(table[0].keys())
        out.append(f"<h2>{_html.escape(name)}</h2><div class='tw'><table><tr>" + "".join(f"<th>{_html.escape(c)}</th>" for c in cols) + "</tr>")
        for r in table[:2000]:
            out.append("<tr>" + "".join(f"<td>{_html.escape(_fmt(r.get(c)))}</td>" for c in cols) + "</tr>")
        out.append("</table></div>")
    return SUMMARY_PAGE.replace("{{TITLE}}", _html.escape(title)).replace("{{BODY}}", "\n".join(out))


def _fmt(v: Any) -> str:
    if isinstance(v, float):
        return f"{v:,.4g}" if abs(v) < 1e5 else f"{v:,.0f}"
    return "" if v is None else str(v)


_STYLE = """
:root{--bg:#fbfaf7;--fg:#1d2430;--muted:#5d6675;--grid:#e3e1db;--card:#fff;--accent:#1565c0;--bad:#c62828;--warn:#b26a00}
@media (prefers-color-scheme:dark){:root{--bg:#12161c;--fg:#e8eaed;--muted:#9aa3b0;--grid:#2a313b;--card:#1a2029;--accent:#64b5f6;--bad:#ef5350;--warn:#ffb74d}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.45 system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
header{padding:18px 20px 6px}h1{font-size:18px;margin:0 0 2px;font-weight:650}h2{font-size:15px;margin:18px 0 6px}.sub{color:var(--muted);font-size:13px}
.card{background:var(--card);margin:10px 16px;border-radius:12px;padding:10px 14px;box-shadow:0 1px 2px rgba(0,0,0,.06)}
table{border-collapse:collapse;font-size:12.5px}th,td{text-align:left;padding:3px 10px 3px 0;border-bottom:1px solid var(--grid);white-space:nowrap}.tw{overflow-x:auto}
"""

SERIES_PAGE = (
    """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{TITLE}}</title><style>"""
    + _STYLE
    + r"""
svg{width:100%;height:auto;display:block}.legend{display:flex;gap:14px;flex-wrap:wrap;font-size:12px;color:var(--muted)}.sw{display:inline-block;width:16px;height:3px;margin-right:5px;vertical-align:middle;border-radius:2px}
.fits td,.fits th{font-variant-numeric:tabular-nums}.tip{position:fixed;pointer-events:none;background:var(--card);border:1px solid var(--grid);border-radius:8px;padding:6px 8px;font-size:12px;display:none;box-shadow:0 2px 8px rgba(0,0,0,.15)}
</style></head><body><header><h1>{{TITLE}}</h1><div class="sub" id="note"></div></header><div id="panels"></div><div class="tip" id="tip"></div>
<script>
const D={{DATA}};document.getElementById('note').textContent=D.note||'';
const PAL=['#1565c0','#e65100','#2e7d32','#6a1b9a','#00838f','#ad1457','#5d4037','#455a64','#9e9d24','#283593'];
const ns='http://www.w3.org/2000/svg';function el(t,a,p){const e=document.createElementNS(ns,t);for(const k in a)e.setAttribute(k,a[k]);p.appendChild(e);return e}
function css(v){return getComputedStyle(document.documentElement).getPropertyValue(v).trim()}
function nice(a,b,n){if(!(b>a)){b=a+1}const s=(b-a)/n,p=Math.pow(10,Math.floor(Math.log10(s))),f=s/p,st=(f<1.5?1:f<3?2:f<7?5:10)*p;const o=[];for(let v=Math.ceil(a/st)*st;v<=b+1e-12;v+=st)o.push(v);return o}
function fmt(v){return Math.abs(v)>=1000?v.toFixed(0):Math.abs(v)>=10?v.toFixed(1):Math.abs(v)>=1?v.toFixed(2):v.toPrecision(3)}
const tip=document.getElementById('tip');
function draw(){const root=document.getElementById('panels');root.innerHTML='';
D.panels.forEach(P=>{const card=document.createElement('div');card.className='card';root.appendChild(card);
const h=document.createElement('h2');h.textContent=P.title+(P.unit?' ('+P.unit+')':'');card.appendChild(h);
const W=1100,H=330,m={l:62,r:16,t:10,b:36};const svg=el('svg',{viewBox:'0 0 '+W+' '+H},card);
let t0=Infinity,t1=-Infinity,y0=Infinity,y1=-Infinity;const S=P.series.map(s=>({...s,tt:s.t.map(x=>Date.parse(/[zZ]|[+-]\d\d:\d\d$/.test(x)?x:x+'Z'))}));
S.forEach(s=>{s.tt.forEach((t,i)=>{const v=s.v[i];if(v==null)return;t0=Math.min(t0,t);t1=Math.max(t1,t);y0=Math.min(y0,v);y1=Math.max(y1,v)})});
if(!isFinite(t0))return;if(y0>0&&y0<(y1-y0)*0.5)y0=0;const pad=(y1-y0)*0.06||1;y1+=pad;if(y0<0)y0-=pad;
const X=t=>m.l+(t-t0)/(t1-t0||1)*(W-m.l-m.r),Y=v=>H-m.b-(v-y0)/(y1-y0)*(H-m.t-m.b);
nice(y0,y1,5).forEach(v=>{el('line',{x1:m.l,x2:W-m.r,y1:Y(v),y2:Y(v),stroke:css('--grid')},svg);const t=el('text',{x:m.l-6,y:Y(v)+4,'text-anchor':'end','font-size':11,fill:css('--muted')},svg);t.textContent=fmt(v)});
const span=t1-t0;for(let k=0;k<=6;k++){const t=t0+span*k/6;const d=new Date(t);const lab=span>3*864e5?d.toISOString().slice(5,10)+' '+d.toISOString().slice(11,16):d.toISOString().slice(11,16);const e=el('text',{x:X(t),y:H-m.b+16,'text-anchor':'middle','font-size':11,fill:css('--muted')},svg);e.textContent=lab}
S.forEach((s,k)=>{const c=PAL[k%PAL.length];s.color=c;if(s.observed){s.tt.forEach((t,i)=>{if(s.v[i]!=null)el('circle',{cx:X(t),cy:Y(s.v[i]),r:2.6,fill:'none',stroke:c,'stroke-width':1.3},svg)})}
else{let d='';s.tt.forEach((t,i)=>{if(s.v[i]==null)return;d+=(d?'L':'M')+X(t).toFixed(1)+','+Y(s.v[i]).toFixed(1)});el('path',{d:d,fill:'none',stroke:c,'stroke-width':1.8},svg)}});
const cur=el('line',{x1:0,x2:0,y1:m.t,y2:H-m.b,stroke:css('--muted'),'stroke-dasharray':'3 3',visibility:'hidden'},svg);
svg.addEventListener('mousemove',ev=>{const r=svg.getBoundingClientRect();const x=(ev.clientX-r.left)*W/r.width;if(x<m.l||x>W-m.r){tip.style.display='none';cur.setAttribute('visibility','hidden');return}
const t=t0+(x-m.l)/(W-m.l-m.r)*span;cur.setAttribute('x1',x);cur.setAttribute('x2',x);cur.setAttribute('visibility','visible');
let s='<b>'+new Date(t).toISOString().slice(0,16).replace('T',' ')+'</b>';S.forEach(q=>{let bi=0,bd=Infinity;q.tt.forEach((tt,i)=>{const d=Math.abs(tt-t);if(d<bd){bd=d;bi=i}});if(q.v[bi]!=null)s+='<br><span style="color:'+q.color+'">●</span> '+q.name+': '+fmt(q.v[bi])});
tip.innerHTML=s;tip.style.display='block';tip.style.left=(ev.clientX+14)+'px';tip.style.top=(ev.clientY+10)+'px'});
svg.addEventListener('mouseleave',()=>{tip.style.display='none';cur.setAttribute('visibility','hidden')});
const lg=document.createElement('div');lg.className='legend';S.forEach(s=>{const i=document.createElement('span');i.innerHTML='<i class="sw" style="background:'+s.color+'"></i>'+s.name+(s.observed?' (observed)':'');lg.appendChild(i)});card.appendChild(lg);
if(P.fits&&P.fits.length){const t=document.createElement('table');t.className='fits';t.innerHTML='<tr><th>Series</th><th>n</th><th>NSE</th><th>KGE</th><th>R²</th><th>RMSE</th><th>PBIAS %</th><th>Peak error %</th></tr>'+P.fits.map(f=>'<tr><td>'+f.name+'</td><td>'+f.n+'</td><td>'+[f.NSE,f.KGE,f.R2,f.RMSE,f.PBIAS,f.peak_error_pct].map(v=>v==null?'':(+v).toFixed(3)).join('</td><td>')+'</td></tr>').join('');card.appendChild(t)}
})}
matchMedia('(prefers-color-scheme: dark)').addEventListener('change',draw);draw();
</script></body></html>"""
)

REPORT_PAGE = (
    """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{TITLE}}</title><style>"""
    + _STYLE
    + """
nav{display:flex;flex-wrap:wrap;gap:6px 14px;font-size:13px}nav a{color:var(--accent);text-decoration:none}
pre{font:12px/1.4 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;white-space:pre;overflow-x:auto;margin:0}pre h2{font:600 14px system-ui;margin:16px 0 4px;color:var(--accent)}
.err{color:var(--bad);font-weight:600}.warn{color:var(--warn)}
</style></head><body><header><h1>{{TITLE}}</h1><div class="sub">{{COUNTS}}</div></header>
<div class="card"><nav>{{NAV}}</nav></div><div class="card"><pre>{{BODY}}</pre></div></body></html>"""
)

SUMMARY_PAGE = (
    """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{TITLE}}</title><style>"""
    + _STYLE
    + """</style></head><body><header><h1>{{TITLE}}</h1></header><div class="card">{{BODY}}</div></body></html>"""
)

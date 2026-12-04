"""Hydraulic grade line profiles: a long-section along a path of links, over time.

``build`` gathers the path's ground, pipe inverts and crowns from the model's GeoPackage
and the head at each node at every reporting time from the .out; ``html`` draws it as a
page of its own (inline SVG and a few lines of script, no downloads) with a time slider,
Play, the peak HGL and the ground, as InfoSWMM's and PCSWMM's profile plots do.
"""

from __future__ import annotations

import html as _html
import json
import math
from pathlib import Path
from typing import Any

import numpy as np

from . import engine
from .network import Network, _num


def build(net: Network, start: str, route: list[str], out_path: Path | None, unit_system: str, title: str) -> dict[str, Any]:
    """The profile's data: stations (nodes, with chainage, ground and invert), segments
    (links, with their inverts and crowns at each end) and the head at each station over
    time."""
    if not route:
        raise ValueError("There's no path of links between those nodes")
    stations: list[dict[str, Any]] = []
    segments: list[dict[str, Any]] = []
    x = 0.0
    order = [start]
    flips: list[bool] = []
    for lk in route:
        p = net.links[lk]
        a, b = str(p["from_node"]), str(p["to_node"])
        flip = order[-1] != a
        order.append(a if flip else b)
        flips.append(flip)
    for i, n in enumerate(order):
        p = net.nodes.get(n, {})
        inv = _num(p.get("invert_elev")) or 0.0
        depth = _num(p.get("max_depth")) or 0.0
        stations.append(
            {
                "name": n,
                "x": round(x, 3),
                "invert": inv,
                "ground": inv + depth if depth > 0 else None,
                "type": p.get("type"),
                "peak_hgl": _num(p.get("depth_maximum_hgl")) or _num(p.get("peak_head")),
                "status": p.get("status"),
            }
        )
        if i < len(route):
            lk = route[i]
            lp = net.links[lk]
            length = _num(lp.get("length")) or net.geometry_length(lk, unit_system) or 0.0
            d = _num(lp.get("xsect_geom1")) or 0.0
            up_node, dn_node = order[i], order[i + 1]
            off_up, off_dn = (_num(lp.get("offset_up")) or 0.0), (_num(lp.get("offset_dn")) or 0.0)
            if flips[i]:
                off_up, off_dn = off_dn, off_up
            inv_up = (_num(net.nodes.get(up_node, {}).get("invert_elev")) or 0.0) + off_up
            inv_dn = (_num(net.nodes.get(dn_node, {}).get("invert_elev")) or 0.0) + off_dn
            segments.append(
                {
                    "name": lk,
                    "x0": round(x, 3),
                    "x1": round(x + length, 3),
                    "inv0": inv_up,
                    "inv1": inv_dn,
                    "crown0": inv_up + d,
                    "crown1": inv_dn + d,
                    "diameter": d,
                    "shape": lp.get("xsect_shape"),
                    "status": lp.get("status"),
                    "against_flow": flips[i],
                }
            )
            x += length
    times: list[str] = []
    heads: list[list[float | None]] = []
    if out_path and out_path.is_file():
        with engine.results(out_path) as r:
            times_dt = engine.result_times(r)
            names, arr = engine.all_series(r, "node", "head")
            col = {n: j for j, n in enumerate(names)}
            stride = max(1, math.ceil(len(times_dt) / 600))
            for i in range(0, len(times_dt), stride):
                times.append(times_dt[i].strftime("%Y-%m-%d %H:%M"))
                heads.append([_round(arr[i, col[s["name"]]]) if s["name"] in col else None for s in stations])
            for s in stations:
                if s["name"] in col:
                    s["peak_hgl"] = _round(float(np.nanmax(arr[:, col[s["name"]]])))
    return {
        "title": title,
        "units": "ft" if unit_system == "US" else "m",
        "stations": stations,
        "segments": segments,
        "times": times,
        "heads": heads,
    }


def add_surface(data: dict[str, Any], model: Any, net: Network) -> None:
    """For a model with a 2D surface: the water on the surface above each node of the path
    (the level in the mesh cell under it), at the profile's times, as ``surface``."""
    from datetime import datetime

    from . import layers, twod

    f = twod.files(model.inp)
    if f is None or f.results is None or not f.results.is_file() or f.mesh is None:
        return
    with engine.Model.open(model.inp) as m:
        place = layers.placement(m, model.crs, model.anchor, model.inp)
    mesh = twod.read_mesh(f.mesh)
    res = twod.read_results(f.results, mesh)
    cells = []
    for s in data["stations"]:
        g = net.node_geom.get(s["name"])
        if not g:
            cells.append(None)
            continue
        x, y = place._inv.transform(g["coordinates"][0], g["coordinates"][1])
        cells.append(cell_at(mesh, x, y))
    wse = res.wse()
    t2d = np.array([t.timestamp() for t in res.times])
    rows = []
    for ts in data["times"] or [t.strftime("%Y-%m-%d %H:%M") for t in res.times]:
        k = int(np.argmin(np.abs(t2d - datetime.strptime(ts, "%Y-%m-%d %H:%M").timestamp())))
        rows.append([round(float(wse[k, c]), 4) if c is not None and res.depth[k, c] >= twod.WET else None for c in cells])
    data["surface"] = rows


def cell_at(mesh: Any, x: float, y: float) -> int | None:
    """The mesh triangle a point lies in."""
    p = mesh.xyz[:, :2]
    t = mesh.tris
    a, b, c = p[t[:, 0]], p[t[:, 1]], p[t[:, 2]]
    lo_x = np.minimum(np.minimum(a[:, 0], b[:, 0]), c[:, 0])
    hi_x = np.maximum(np.maximum(a[:, 0], b[:, 0]), c[:, 0])
    lo_y = np.minimum(np.minimum(a[:, 1], b[:, 1]), c[:, 1])
    hi_y = np.maximum(np.maximum(a[:, 1], b[:, 1]), c[:, 1])
    for k in np.nonzero((lo_x <= x) & (hi_x >= x) & (lo_y <= y) & (hi_y >= y))[0]:
        (x0, y0), (x1, y1), (x2, y2) = a[k], b[k], c[k]
        det = (y1 - y2) * (x0 - x2) + (x2 - x1) * (y0 - y2)
        if det == 0:
            continue
        l0 = ((y1 - y2) * (x - x2) + (x2 - x1) * (y - y2)) / det
        l1 = ((y2 - y0) * (x - x2) + (x0 - x2) * (y - y2)) / det
        if l0 >= -1e-9 and l1 >= -1e-9 and 1 - l0 - l1 >= -1e-9:
            return int(k)
    return None


def _round(v: float) -> float | None:
    return round(float(v), 4) if math.isfinite(float(v)) else None


def html(data: dict[str, Any]) -> str:
    """The profile as a self-contained page."""
    title = _html.escape(data["title"])
    payload = json.dumps(data, separators=(",", ":")).replace("</", "<\\/")
    return PAGE.replace("{{TITLE}}", title).replace("{{DATA}}", payload)


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{TITLE}}</title>
<style>
:root{--bg:#fbfaf7;--fg:#1d2430;--muted:#5d6675;--grid:#e3e1db;--ground:#8a6d3b;--groundfill:#efe4cf;--pipe:#3f4a5a;--pipefill:#d9dde3;
--hgl:#1565c0;--peak:#c62828;--water:rgba(21,101,192,.22);--card:#ffffff;--accent:#1565c0}
@media (prefers-color-scheme:dark){:root{--bg:#12161c;--fg:#e8eaed;--muted:#9aa3b0;--grid:#2a313b;--ground:#c9a76b;--groundfill:#2d2619;
--pipe:#aab4c3;--pipefill:#263040;--hgl:#64b5f6;--peak:#ef5350;--water:rgba(100,181,246,.25);--card:#1a2029;--accent:#64b5f6}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.45 system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
header{padding:18px 20px 6px}h1{font-size:18px;margin:0 0 2px;font-weight:650}.sub{color:var(--muted);font-size:13px}
.card{background:var(--card);margin:10px 16px;border-radius:12px;padding:10px 12px;box-shadow:0 1px 2px rgba(0,0,0,.06)}
.controls{display:flex;gap:12px;align-items:center;flex-wrap:wrap}button{background:var(--accent);color:#fff;border:0;border-radius:8px;padding:7px 14px;font-weight:600;cursor:pointer}
input[type=range]{flex:1;min-width:180px;accent-color:var(--accent)}.time{font-variant-numeric:tabular-nums;min-width:132px;font-weight:600}
svg{width:100%;height:auto;display:block}.legend{display:flex;gap:16px;flex-wrap:wrap;color:var(--muted);font-size:12px}
.sw{display:inline-block;width:18px;height:3px;vertical-align:middle;margin-right:6px;border-radius:2px}
table{border-collapse:collapse;width:100%;font-size:12.5px}th,td{text-align:right;padding:4px 8px;border-bottom:1px solid var(--grid)}th:first-child,td:first-child{text-align:left}
.flag{color:var(--peak);font-weight:600}.tw{overflow-x:auto}
</style></head><body>
<header><h1>{{TITLE}}</h1><div class="sub" id="sub"></div></header>
<div class="card"><div class="controls"><button id="play">Play</button><input id="t" type="range" min="0" value="0"><span class="time" id="when"></span>
<label class="sub"><input type="checkbox" id="peakbox" checked> Peak HGL</label></div></div>
<div class="card"><svg id="plot" viewBox="0 0 1100 470" role="img" aria-label="Hydraulic grade line profile"></svg>
<div class="legend"><span><i class="sw" style="background:var(--ground)"></i>Ground (rim)</span><span><i class="sw" style="background:var(--pipe)"></i>Pipe invert and crown</span>
<span><i class="sw" style="background:var(--hgl)"></i>HGL at the time shown</span><span><i class="sw" style="background:var(--peak)"></i>Peak HGL</span><span id="surfkey" hidden><i class="sw" style="background:#00897b"></i>Water on the 2D surface</span></div></div>
<div class="card tw"><table id="tbl"></table></div>
<script>
const D={{DATA}};if(D.surface)document.getElementById('surfkey').hidden=false;const U=D.units;const S=D.stations,G=D.segments,T=D.times,H=D.heads;
const svg=document.getElementById('plot'),W=1100,Ht=470,m={l:64,r:24,t:30,b:46};
const xs=S.map(s=>s.x),xmax=Math.max(...xs,1);
let ys=[];S.forEach(s=>{ys.push(s.invert);if(s.ground!=null)ys.push(s.ground);if(s.peak_hgl!=null)ys.push(s.peak_hgl)});G.forEach(g=>ys.push(g.crown0,g.crown1,g.inv0,g.inv1));
H.forEach(r=>r.forEach(v=>{if(v!=null)ys.push(v)}));(D.surface||[]).forEach(r=>r.forEach(v=>{if(v!=null)ys.push(v)}));
let ymin=Math.min(...ys),ymax=Math.max(...ys);const pad=(ymax-ymin)*0.08||1;ymin-=pad;ymax+=pad;
const X=v=>m.l+(v/xmax)*(W-m.l-m.r),Y=v=>Ht-m.b-((v-ymin)/(ymax-ymin))*(Ht-m.t-m.b);
const ns='http://www.w3.org/2000/svg';function el(t,a,p){const e=document.createElementNS(ns,t);for(const k in a)e.setAttribute(k,a[k]);(p||svg).appendChild(e);return e}
function css(v){return getComputedStyle(document.documentElement).getPropertyValue(v).trim()}
function nice(a,b,n){const s=(b-a)/n,p=Math.pow(10,Math.floor(Math.log10(s))),f=s/p,st=(f<1.5?1:f<3?2:f<7?5:10)*p;const out=[];for(let v=Math.ceil(a/st)*st;v<=b;v+=st)out.push(v);return out}
function draw(){svg.innerHTML='';
nice(ymin,ymax,6).forEach(v=>{el('line',{x1:m.l,x2:W-m.r,y1:Y(v),y2:Y(v),stroke:css('--grid')});const t=el('text',{x:m.l-8,y:Y(v)+4,'text-anchor':'end','font-size':11,fill:css('--muted')});t.textContent=v.toFixed(Math.abs(ymax-ymin)<10?1:0)});
nice(0,xmax,8).forEach(v=>{const t=el('text',{x:X(v),y:Ht-m.b+16,'text-anchor':'middle','font-size':11,fill:css('--muted')});t.textContent=v.toFixed(0)});
let t=el('text',{x:(W+m.l)/2,y:Ht-6,'text-anchor':'middle','font-size':12,fill:css('--muted')});t.textContent='Distance along the path ('+U+')';
t=el('text',{x:14,y:(Ht-m.b+m.t)/2,'text-anchor':'middle','font-size':12,fill:css('--muted'),transform:'rotate(-90 14 '+(Ht-m.b+m.t)/2+')'});t.textContent='Elevation ('+U+')';
const gpts=S.filter(s=>s.ground!=null).map(s=>X(s.x)+','+Y(s.ground));
if(gpts.length>1){el('polygon',{points:gpts.join(' ')+' '+X(S[S.length-1].x)+','+(Ht-m.b)+' '+X(S[0].x)+','+(Ht-m.b),fill:css('--groundfill'),opacity:.55});el('polyline',{points:gpts.join(' '),fill:'none',stroke:css('--ground'),'stroke-width':2})}
G.forEach(g=>{el('polygon',{points:[X(g.x0)+','+Y(g.inv0),X(g.x1)+','+Y(g.inv1),X(g.x1)+','+Y(g.crown1),X(g.x0)+','+Y(g.crown0)].join(' '),fill:css('--pipefill'),stroke:css('--pipe'),'stroke-width':1.2});});
let lastX=[-1e9,-1e9];S.forEach(s=>{if(s.ground!=null)el('line',{x1:X(s.x),x2:X(s.x),y1:Y(s.invert),y2:Y(s.ground),stroke:css('--pipe'),'stroke-width':3,opacity:.55});
const px=X(s.x),row=px-lastX[0]>=46?0:(px-lastX[1]>=46?1:-1);if(row<0)return;lastX[row]=px;
const l=el('text',{x:px,y:m.t+6+row*12,'text-anchor':'middle','font-size':10.5,fill:s.status==='Flooding'?css('--peak'):css('--muted')});l.textContent=s.name});
if(document.getElementById('peakbox').checked){const pp=S.filter(s=>s.peak_hgl!=null).map(s=>X(s.x)+','+Y(s.peak_hgl));if(pp.length>1)el('polyline',{points:pp.join(' '),fill:'none',stroke:css('--peak'),'stroke-width':1.6,'stroke-dasharray':'6 4'})}
const i=+document.getElementById('t').value;if(H.length){const row=H[i];const pts=[];S.forEach((s,k)=>{if(row[k]!=null)pts.push([X(s.x),Y(row[k])])});
if(pts.length>1){const inv=S.slice().reverse().map(s=>X(s.x)+','+Y(s.invert));el('polygon',{points:pts.map(p=>p.join(',')).join(' ')+' '+inv.join(' '),fill:css('--water')});
el('polyline',{points:pts.map(p=>p.join(',')).join(' '),fill:'none',stroke:css('--hgl'),'stroke-width':2.6})}
S.forEach((s,k)=>{if(row[k]!=null&&s.ground!=null&&row[k]>=s.ground-1e-6)el('circle',{cx:X(s.x),cy:Y(s.ground),r:5,fill:css('--peak')})});
if(D.surface){const sr=D.surface[i]||[];let seg=[];const flush=()=>{if(seg.length>1)el('polyline',{points:seg.join(' '),fill:'none',stroke:'#00897b','stroke-width':3,'stroke-linecap':'round'});seg=[]};
S.forEach((s,k)=>{const v=sr[k];if(v==null){flush();return}seg.push(X(s.x)+','+Y(v));el('circle',{cx:X(s.x),cy:Y(v),r:3.5,fill:'#00897b'})});flush()}
document.getElementById('when').textContent=T[i]}}
function table(){const h=H.length?H[+document.getElementById('t').value]:null;let r='<tr><th>Node</th><th>Distance ('+U+')</th><th>Invert</th><th>Ground</th><th>HGL now</th><th>Peak HGL</th><th>Status</th></tr>';
S.forEach((s,k)=>{const f=v=>v==null?'':(+v).toFixed(2);r+='<tr><td>'+s.name+'</td><td>'+f(s.x)+'</td><td>'+f(s.invert)+'</td><td>'+f(s.ground)+'</td><td>'+(h?f(h[k]):'')+'</td><td>'+f(s.peak_hgl)+'</td><td class="'+(s.status==='Flooding'?'flag':'')+'">'+(s.status||'')+'</td></tr>'});
document.getElementById('tbl').innerHTML=r}
const slider=document.getElementById('t');slider.max=Math.max(H.length-1,0);
let peakI=0,best=-Infinity;H.forEach((row,i)=>{const s=row.reduce((a,v)=>a+(v||0),0);if(s>best){best=s;peakI=i}});slider.value=peakI;
document.getElementById('sub').textContent=S[0].name+' to '+S[S.length-1].name+' · '+G.length+' links · '+xmax.toFixed(0)+' '+U+(T.length?' · '+T.length+' times, opened at the peak':' · no results yet: run the model');
let timer=null;document.getElementById('play').onclick=e=>{if(timer){clearInterval(timer);timer=null;e.target.textContent='Play';return}e.target.textContent='Pause';
timer=setInterval(()=>{slider.value=(+slider.value+1)%(H.length||1);draw();table()},120)};
slider.oninput=()=>{draw();table()};document.getElementById('peakbox').onchange=draw;
matchMedia('(prefers-color-scheme: dark)').addEventListener('change',draw);draw();table();
</script></body></html>
"""


def write(data: dict[str, Any], path: Path) -> Path:
    path.write_text(html(data), encoding="utf-8")
    return path

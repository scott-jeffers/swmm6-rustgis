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


def route_through(net: Network, nodes: list[str]) -> tuple[str, list[str]]:
    """The path through the nodes given, in their order (fewest links between each pair),
    or from one node on down to its outfall; the first node and the links."""
    if not nodes:
        raise ValueError("Give a node to start from")
    for n in nodes:
        if n not in net.nodes:
            raise ValueError(f"No node called {n}")
    if len(nodes) == 1:
        route = net.path(nodes[0], None)
        if not route:
            raise ValueError(f"No links lead down from {nodes[0]}")
        return nodes[0], route
    route: list[str] = []
    start = nodes[0]
    for a, b in zip(nodes, nodes[1:], strict=False):
        leg = net.path(a, b)
        if not leg:
            if len(nodes) == 2 and net.path(b, a):
                return b, net.path(b, a)
            raise ValueError(f"No links join {a} and {b}")
        route += leg
    return start, route


def build(
    net: Network,
    start: str,
    route: list[str],
    out_path: Path | None,
    unit_system: str,
    title: str,
    compare: tuple[str, Path] | None = None,
    at_time: int | None = None,
) -> dict[str, Any]:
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
        others = [lk for lk in net.in_links.get(n, []) + net.out_links.get(n, []) if lk not in route]
        branches = []
        for lk in others[:8]:
            lp = net.links[lk]
            incoming = str(lp["to_node"]) == n
            off = _num(lp.get("offset_dn" if incoming else "offset_up")) or 0.0
            branches.append({"name": lk, "invert": inv + off, "crown": inv + off + (_num(lp.get("xsect_geom1")) or 0.0), "incoming": incoming})
        stations.append(
            {
                "branches": branches,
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
    times, heads, flows, stride, peaks = _series(out_path, stations, segments)
    data: dict[str, Any] = {
        "title": title,
        "units": "ft" if unit_system == "US" else "m",
        "stations": stations,
        "segments": segments,
        "times": times,
        "heads": heads,
        "flows": flows,
        "start_index": None if at_time is None or not times else min(max(at_time // stride, 0), len(times) - 1),
    }
    for s, pk in zip(stations, peaks, strict=False):
        if pk is not None:
            s["peak_hgl"] = pk
    if compare is not None:
        name, other = compare
        t2, h2, _, _, p2 = _series(other, stations, segments)
        if h2:
            data["compare"] = {"name": name, "times": t2, "heads": h2, "peak": p2}
    return data


def _series(out_path: Path | None, stations: list[dict], segments: list[dict]) -> tuple[list[str], list, list, int, list]:
    """The reporting times, the head at each station and the flow in each segment, at most
    600 times (every n-th), from an .out."""
    if not out_path or not Path(out_path).is_file():
        return [], [], [], 1, []
    times: list[str] = []
    heads: list[list[float | None]] = []
    flows: list[list[float | None]] = []
    with engine.results(out_path) as r:
        times_dt = engine.result_times(r)
        names, arr = engine.all_series(r, "node", "head")
        col = {n: j for j, n in enumerate(names)}
        try:
            lnames, larr = engine.all_series(r, "link", "flow")
            lcol = {n: j for j, n in enumerate(lnames)}
        except Exception:  # noqa: BLE001 - no link results
            larr, lcol = None, {}
        stride = max(1, math.ceil(len(times_dt) / 600))
        for i in range(0, len(times_dt), stride):
            times.append(times_dt[i].strftime("%Y-%m-%d %H:%M"))
            heads.append([_round(arr[i, col[s["name"]]]) if s["name"] in col else None for s in stations])
            if larr is not None:
                flows.append([_round(larr[i, lcol[g["name"]]]) if g["name"] in lcol else None for g in segments])
        peaks = [_round(float(np.nanmax(arr[:, col[s["name"]]]))) if s["name"] in col else None for s in stations]
    return times, heads, flows, stride, peaks


def summary(data: dict[str, Any]) -> list[str]:
    """What the profile shows, in a few lines: where the HGL reached the ground, the least
    freeboard, adverse slopes, and the change against the scenario compared."""
    u = data["units"]
    out = []
    flooded = [s["name"] for s in data["stations"] if s.get("ground") is not None and s.get("peak_hgl") is not None and s["peak_hgl"] >= s["ground"] - 1e-6]
    if flooded:
        out.append(f"Peak HGL reaches the ground at {len(flooded)} nodes: {', '.join(flooded[:8])}.")
    fb = [(s["ground"] - s["peak_hgl"], s["name"]) for s in data["stations"] if s.get("ground") is not None and s.get("peak_hgl") is not None]
    if fb and not flooded:
        least = min(fb)
        out.append(f"Least freeboard at the peak: {least[0]:.2f} {u} at {least[1]}.")
    adverse = [g["name"] for g in data["segments"] if g["inv1"] > g["inv0"] + 1e-9]
    if adverse:
        out.append(f"Adverse slope along the path: {', '.join(adverse[:8])}.")
    c = data.get("compare")
    if c:
        diffs = [(s["peak_hgl"] - p, s["name"]) for s, p in zip(data["stations"], c["peak"], strict=False) if s.get("peak_hgl") is not None and p is not None]
        if diffs:
            hi, lo = max(diffs), min(diffs)
            out.append(f"Peak HGL against {c['name']}: from {lo[0]:+.2f} {u} ({lo[1]}) to {hi[0]:+.2f} {u} ({hi[1]}).")
    if not data["times"]:
        out.append("No results yet: run the model to see the HGL.")
    return out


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
.flag{color:var(--peak);font-weight:600}.tw{overflow-x:auto}h2{font-size:14px;margin:4px 0 8px}
button.ghost{background:transparent;color:var(--accent);border:1px solid var(--accent)}
@media print{.controls,.noprint{display:none!important}body{background:#fff;color:#000}.card{box-shadow:none;margin:6px 0}@page{size:landscape;margin:12mm}}
</style></head><body>
<header><h1>{{TITLE}}</h1><div class="sub" id="sub"></div></header>
<div class="card"><div class="controls"><button id="play">Play</button><input id="t" type="range" min="0" value="0"><span class="time" id="when"></span>
<label class="sub"><input type="checkbox" id="peakbox" checked> Peak HGL</label>
<label class="sub" id="cmpwrap" hidden><input type="checkbox" id="cmpbox" checked> <span id="cmpname"></span></label>
<button class="ghost" id="svgbtn">Save SVG</button><button class="ghost" id="printbtn">Print</button></div></div>
<div class="card"><svg id="plot" viewBox="0 0 1100 470" role="img" aria-label="Hydraulic grade line profile"></svg>
<div class="legend"><span><i class="sw" style="background:var(--ground)"></i>Ground (rim)</span><span><i class="sw" style="background:var(--pipe)"></i>Pipe invert and crown</span>
<span><i class="sw" style="background:var(--hgl)"></i>HGL at the time shown</span><span><i class="sw" style="background:var(--peak)"></i>Peak HGL</span><span id="cmpkey" hidden><i class="sw" style="background:#8e24aa"></i><b id="cmpkeyname"></b> HGL and peak</span><span><i class="sw" style="background:var(--muted)"></i>Branch pipes</span><span id="surfkey" hidden><i class="sw" style="background:#00897b"></i>Water on the 2D surface</span></div></div>
<div class="card tw"><h2>Nodes</h2><table id="tbl"></table></div>
<div class="card tw"><h2>Links</h2><table id="ltbl"></table></div>
<script>
const D={{DATA}};if(D.surface)document.getElementById('surfkey').hidden=false;const U=D.units;const S=D.stations,G=D.segments,T=D.times,H=D.heads;
const svg=document.getElementById('plot'),W=1100,Ht=470,m={l:64,r:24,t:30,b:46};
const xs=S.map(s=>s.x),xmax=Math.max(...xs,1);
let ys=[];S.forEach(s=>{ys.push(s.invert);if(s.ground!=null)ys.push(s.ground);if(s.peak_hgl!=null)ys.push(s.peak_hgl)});G.forEach(g=>ys.push(g.crown0,g.crown1,g.inv0,g.inv1));
H.forEach(r=>r.forEach(v=>{if(v!=null)ys.push(v)}));const C=D.compare||null;if(C){C.heads.forEach(r=>r.forEach(v=>{if(v!=null)ys.push(v)}));C.peak.forEach(v=>{if(v!=null)ys.push(v)})}
S.forEach(s=>(s.branches||[]).forEach(b=>ys.push(b.invert,b.crown)));(D.surface||[]).forEach(r=>r.forEach(v=>{if(v!=null)ys.push(v)}));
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
S.forEach(s=>(s.branches||[]).forEach((b,j)=>{const dx=(b.incoming?-1:1)*(10+4*j);el('rect',{x:Math.min(X(s.x),X(s.x)+dx),y:Y(b.crown),width:Math.abs(dx),height:Math.max(Y(b.invert)-Y(b.crown),1.5),fill:'none',stroke:css('--muted'),'stroke-width':1,'stroke-dasharray':'2 2'}).appendChild(document.createElementNS(ns,'title')).textContent=b.name+(b.incoming?' (joins here)':' (leaves here)')}));
let lastX=[-1e9,-1e9];S.forEach(s=>{if(s.ground!=null)el('line',{x1:X(s.x),x2:X(s.x),y1:Y(s.invert),y2:Y(s.ground),stroke:css('--pipe'),'stroke-width':3,opacity:.55});
const px=X(s.x),row=px-lastX[0]>=46?0:(px-lastX[1]>=46?1:-1);if(row<0)return;lastX[row]=px;
const l=el('text',{x:px,y:m.t+6+row*12,'text-anchor':'middle','font-size':10.5,fill:s.status==='Flooding'?css('--peak'):css('--muted')});l.textContent=s.name});
if(document.getElementById('peakbox').checked){const pp=S.filter(s=>s.peak_hgl!=null).map(s=>X(s.x)+','+Y(s.peak_hgl));if(pp.length>1)el('polyline',{points:pp.join(' '),fill:'none',stroke:css('--peak'),'stroke-width':1.6,'stroke-dasharray':'6 4'})}
const i=+document.getElementById('t').value;
if(C&&document.getElementById('cmpbox').checked){const cp=S.map((s,k)=>C.peak[k]==null?null:X(s.x)+','+Y(C.peak[k])).filter(Boolean);if(cp.length>1)el('polyline',{points:cp.join(' '),fill:'none',stroke:'#8e24aa','stroke-width':1.4,'stroke-dasharray':'2 3'});
const ci=Math.min(C.heads.length-1,(T[i]&&C.times.indexOf(T[i])>=0)?C.times.indexOf(T[i]):Math.round(i*(C.heads.length-1)/Math.max(H.length-1,1)));const cr=C.heads[ci]||[];const cpts=S.map((s,k)=>cr[k]==null?null:X(s.x)+','+Y(cr[k])).filter(Boolean);if(cpts.length>1)el('polyline',{points:cpts.join(' '),fill:'none',stroke:'#8e24aa','stroke-width':2})}
if(H.length){const row=H[i];const pts=[];S.forEach((s,k)=>{if(row[k]!=null)pts.push([X(s.x),Y(row[k])])});
if(pts.length>1){const inv=S.slice().reverse().map(s=>X(s.x)+','+Y(s.invert));el('polygon',{points:pts.map(p=>p.join(',')).join(' ')+' '+inv.join(' '),fill:css('--water')});
el('polyline',{points:pts.map(p=>p.join(',')).join(' '),fill:'none',stroke:css('--hgl'),'stroke-width':2.6})}
S.forEach((s,k)=>{if(row[k]!=null&&s.ground!=null&&row[k]>=s.ground-1e-6)el('circle',{cx:X(s.x),cy:Y(s.ground),r:5,fill:css('--peak')})});
if(D.surface){const sr=D.surface[i]||[];let seg=[];const flush=()=>{if(seg.length>1)el('polyline',{points:seg.join(' '),fill:'none',stroke:'#00897b','stroke-width':3,'stroke-linecap':'round'});seg=[]};
S.forEach((s,k)=>{const v=sr[k];if(v==null){flush();return}seg.push(X(s.x)+','+Y(v));el('circle',{cx:X(s.x),cy:Y(v),r:3.5,fill:'#00897b'})});flush()}
document.getElementById('when').textContent=T[i]}}
function esc(t){return String(t==null?'':t).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]))}
function table(){const i=+document.getElementById('t').value,h=H.length?H[i]:null,f=v=>v==null?'':(+v).toFixed(2);
let r='<tr><th>Node</th><th>Distance ('+U+')</th><th>Invert</th><th>Ground</th><th>HGL now</th><th>Freeboard now</th><th>Peak HGL</th><th>Peak freeboard</th>'+(C?'<th>'+esc(C.name)+' peak</th><th>Change</th>':'')+'<th>Status</th></tr>';
S.forEach((s,k)=>{const fb=(a,b)=>a==null||b==null?'':(a-b).toFixed(2);const pk=s.peak_hgl,cpk=C?C.peak[k]:null;
r+='<tr><td>'+esc(s.name)+'</td><td>'+f(s.x)+'</td><td>'+f(s.invert)+'</td><td>'+f(s.ground)+'</td><td>'+(h?f(h[k]):'')+'</td><td>'+(h?fb(s.ground,h[k]):'')+'</td><td>'+f(pk)+'</td><td class="'+(s.ground!=null&&pk!=null&&pk>=s.ground-1e-6?'flag':'')+'">'+fb(s.ground,pk)+'</td>'+(C?'<td>'+f(cpk)+'</td><td>'+(pk!=null&&cpk!=null?(pk-cpk>=0?'+':'')+(pk-cpk).toFixed(2):'')+'</td>':'')+'<td class="'+(s.status==='Flooding'?'flag':'')+'">'+esc(s.status)+'</td></tr>'});
document.getElementById('tbl').innerHTML=r;const q=D.flows&&D.flows.length?D.flows[i]:null;
let l='<tr><th>Link</th><th>Length ('+U+')</th><th>Size ('+U+')</th><th>Slope (%)</th><th>Flow now</th><th>Status</th></tr>';
G.forEach((g,k)=>{const len=g.x1-g.x0,sl=len>0?(g.inv0-g.inv1)/len*100:null;l+='<tr><td>'+esc(g.name)+(g.against_flow?' ↺':'')+'</td><td>'+f(len)+'</td><td>'+f(g.diameter)+'</td><td class="'+(sl!=null&&sl<0?'flag':'')+'">'+(sl==null?'':sl.toFixed(3))+'</td><td>'+(q&&q[k]!=null?(+q[k]).toFixed(3):'')+'</td><td>'+esc(g.status)+'</td></tr>'});
document.getElementById('ltbl').innerHTML=l}
const slider=document.getElementById('t');slider.max=Math.max(H.length-1,0);
let peakI=0,best=-Infinity;H.forEach((row,i)=>{const s=row.reduce((a,v)=>a+(v||0),0);if(s>best){best=s;peakI=i}});slider.value=D.start_index!=null?D.start_index:peakI;
if(C){document.getElementById('cmpwrap').hidden=false;document.getElementById('cmpkey').hidden=false;document.getElementById('cmpname').textContent=C.name;document.getElementById('cmpkeyname').textContent=C.name}
document.getElementById('cmpbox').onchange=draw;document.getElementById('printbtn').onclick=()=>window.print();
document.getElementById('svgbtn').onclick=()=>{const c=svg.cloneNode(true);c.setAttribute('xmlns',ns);const b=new Blob(['<?xml version="1.0"?>'+c.outerHTML],{type:'image/svg+xml'});const a=document.createElement('a');a.href=URL.createObjectURL(b);a.download=(D.title||'profile').replace(/[^A-Za-z0-9 _.-]/g,'_')+'.svg';a.click()};
document.getElementById('sub').textContent=S[0].name+' to '+S[S.length-1].name+' · '+G.length+' links · '+xmax.toFixed(0)+' '+U+(T.length?' · '+T.length+' times'+(D.start_index!=null?'':', opened at the peak'):' · no results yet: run the model')+(C?' · compared with '+C.name:'');
let timer=null;document.getElementById('play').onclick=e=>{if(timer){clearInterval(timer);timer=null;e.target.textContent='Play';return}e.target.textContent='Pause';
timer=setInterval(()=>{slider.value=(+slider.value+1)%(H.length||1);draw();table()},120)};
slider.oninput=()=>{draw();table()};document.getElementById('peakbox').onchange=draw;
matchMedia('(prefers-color-scheme: dark)').addEventListener('change',draw);draw();table();
</script></body></html>
"""


def write(data: dict[str, Any], path: Path) -> Path:
    path.write_text(html(data), encoding="utf-8")
    return path

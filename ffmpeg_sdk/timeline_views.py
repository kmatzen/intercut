"""Dependency-free terminal and standalone browser views."""

import base64
from fractions import Fraction as F
from html import escape
from pathlib import Path

from ffmpeg_sdk.timeline import _seconds

_GROUPS = {"overlay", "xfade", "acrossfade", "amix", "concat", "xstack", "hstack", "vstack"}


def bounds(tracks):
    lo = min([F(0)] + [t.start for t in tracks if t.start is not None])
    hi = max(
        [F(0)]
        + [
            v
            for track in tracks
            for obj in (track, *track.clips, *track.effects)
            for v in (obj.start, obj.end)
            if v is not None
        ]
    )
    return lo, hi if hi > lo else lo + 1


def _safe(label, ascii):
    value = "".join(c if c.isprintable() else "?" for c in str(label))
    return value.encode("ascii", "replace").decode() if ascii else value


def _playhead(value):
    """Keep the selected instant exact even when the ruler uses rounded ticks."""
    if value.denominator == 1:
        return str(value)
    decimal = str(float(value))
    return decimal if F(decimal) == value else str(value)


def terminal(timeline, width, expanded, ascii, at):
    if not 40 <= width <= 500:
        raise ValueError("Timeline width must be between 40 and 500")
    lo, hi = bounds(timeline.tracks)
    size = min(36, width // 3)
    n = width - size - 1
    lines = []
    block, thin, mark, cursor, branch = (
        ("#", "-", "*", "|", "+") if ascii else ("━", "─", "◆", "│", "├")
    )
    ramp = "._-~^+#@" if ascii else "▁▂▃▄▅▆▇█"

    def edge(t):
        # Map both sides of a cut to the same column.
        return round((t - lo) * n / (hi - lo))

    def pos(t):
        return max(0, min(n - 1, edge(t)))

    column = pos(at) if at is not None and lo <= at < hi else None

    def row(name, cells):
        label = _safe(name, ascii)
        if len(label) > size:
            label = label[: size - 1] + ("~" if ascii else "…")
        if lines and column is not None and cells[column] != "?":
            cells[column] = cursor
        lines.append(f"{label:<{size}} {''.join(cells)}".rstrip())

    def bar(a, b, char):
        cells = [" "] * n
        if b is None:
            cells[pos(a)] = "?"
        elif b > a:
            start = pos(a)
            for i in range(start, min(n, max(start + 1, edge(b)))):
                cells[i] = char
        return cells

    ticks = [" "] * n
    divisions = 4 if n >= 45 else 2
    # Reserve both endpoint labels before fitting intermediate ticks.
    for i in (0, divisions, *range(1, divisions)):
        time = lo + (hi - lo) * i / divisions
        text = _seconds(time) + "s"
        start = min(n - len(text), pos(time))
        if any(c != " " for c in ticks[max(0, start - 1) : start + len(text) + 1]):
            continue
        ticks[start : start + len(text)] = text
    row("time" if at is None else "@ " + _playhead(at) + "s", ticks)
    for track in timeline.tracks:
        name = f"{track.media[0].upper()}{track.index} {Path(track.output).name}"
        row(name, bar(track.start or F(0), track.end, block))
        if track.warning:
            lines.append(_safe("  ? " + track.warning, ascii)[:width])
        paths = [
            tuple(layer for layer in reversed(c.layers) if layer.name in _GROUPS)
            if expanded
            else ()
            for c in track.clips
        ]
        previous = ()
        for i, (c, groups) in enumerate(zip(track.clips, paths)):
            for depth, group in enumerate(groups):
                prefix = groups[: depth + 1]
                if previous[: depth + 1] == prefix:
                    continue
                cells = [" "] * n
                for sibling, path in zip(track.clips[i:], paths[i:]):
                    if path[: depth + 1] != prefix:
                        break
                    for k, cell in enumerate(bar(sibling.start, sibling.end, thin)):
                        if cell != " ":
                            cells[k] = cell
                row(
                    "  " * depth + branch + " " + group.node + " " + group.name + f"[{group.port}]",
                    cells,
                )
            previous = groups
            indent = "  " * (len(groups) + 1)
            row(
                indent + f"{c.input_id}:{c.media[0]}:{c.index} " + Path(c.path).name,
                bar(c.start, c.end, block),
            )
            if at is not None and c.active(at):
                lines.append((indent + "  source " + str(c.source_time(at)) + "s")[:width])
            for layer in c.layers:
                if expanded and layer.name not in _GROUPS:
                    row(indent + "  " + layer.node + " " + layer.name, bar(c.start, c.end, thin))
                for prop, curve in layer.curves.items():
                    cells = [" "] * n
                    low = min(v for _, v in curve.points)
                    high = max(v for _, v in curve.points)
                    for i in range(n):
                        t = lo + (hi - lo) * i / n
                        if c.active(t):
                            ratio = (curve.at(layer.local(t)) - low) / (high - low or 1)
                            cells[i] = ramp[round(ratio * (len(ramp) - 1))]
                    for clock, _ in curve.points:
                        t = (clock - layer.offset) / layer.scale
                        if t >= c.start and (c.end is None or t <= c.end):
                            cells[pos(t)] = mark
                    value = (
                        f"={curve.at(layer.local(at)):.4g}"
                        if at is not None and c.active(at)
                        else ""
                    )
                    row(indent + f"  {layer.node}.{prop}{value}", cells)
        for effect in track.effects:
            row("  " + effect.name, bar(effect.start, effect.end, mark))
    return "\n".join(lines)


def html_view(timeline, svg, at, still):
    lo, hi = bounds(timeline.tracks)
    figure = ""
    if still:
        node, data = still
        payload = base64.b64encode(data).decode()
        figure = f'<figure><img alt="Selected intermediate" src="data:image/png;base64,{payload}"><figcaption>Fixed snapshot · {escape(node)} at {_playhead(at)} s</figcaption></figure>'
    # The JSON is inert even when paths contain HTML end tags.
    data = timeline.to_json().replace("<", "\\u003c")
    return (
        f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Intercut timeline</title>
<style>
body{{background:#101726;color:#ebf2ff;margin:2vw auto;max-width:1200px;font:16px system-ui}}
header{{display:flex;gap:1em;align-items:center;position:sticky;top:0;background:#101726;padding:1em;z-index:1}}
input{{flex:1;accent-color:#ffacc4}}output{{min-width:7em;font-variant-numeric:tabular-nums}}
figure{{float:right;width:42%;margin:1em;text-align:center}}img{{max-width:100%}}section{{overflow:auto}}svg{{display:block;width:100%;min-width:750px;height:auto;cursor:crosshair}}
details{{background:#202e46;border-radius:8px;margin:8px;padding:12px}}
summary{{cursor:pointer;color:#91c7ff}}pre{{white-space:pre-wrap;overflow-wrap:anywhere;color:#77dbcc}}
</style><body>
<header><label for="clock">Playhead</label><input type="range" id="clock" min="{float(lo)}"
max="{float(hi)}" step="any" value="{float(at)}"><output id="stamp" for="clock"></output></header>
<section>{svg}</section>{figure}<main></main>
<script type="application/json" id="plan">{data}</script>
<script>"""
        + _SCRIPT
        + "</script></body></html>"
    )


_SCRIPT = r"""
const svg=document.querySelector('svg'), slider=document.querySelector('#clock'),
      tracks=JSON.parse(document.querySelector('#plan').textContent).tracks;
const line=document.createElementNS(svg.namespaceURI,'path');
line.setAttribute('stroke','#ffacc4'); line.setAttribute('stroke-width','2'); svg.append(line);
function num(v){const [a,b]=String(v).split('/');return Number(a)/(b||1)}
function evaluate(curve,t){
  const p=curve.points, j=p.findIndex(([x])=>num(x)>t);
  if(j<0)return p[p.length-1][1];
  if(!j)return p[0][1];
  const [start,a]=p[j-1],[end,b]=p[j],u=(t-num(start))/(num(end)-num(start));
  const [c,d]=curve.controls;
  const f={hold:0,linear:u,ease_in:u*u,ease_out:2*u-u*u,ease_in_out:u*u*(3-2*u),
    cubic:3*(1-u)**2*u*c+3*(1-u)*u*u*d+u**3}[curve.easing];
  return a+(b-a)*f;
}
for(const track of tracks){
  const group=document.createElement('details'), title=document.createElement('summary');
  title.textContent=track.output+' / '+track.media+' '+track.index;
  group.open=true; group.append(title); document.querySelector('main').append(group);
  track.view=document.createElement('pre');group.append(track.view);
}
function update(){
  const t=Number(slider.value),x=270+820*(t-slider.min)/(slider.max-slider.min);
  document.querySelector('#stamp').textContent=t.toFixed(3)+' s';
  line.setAttribute('d','M'+x+' 46V'+svg.viewBox.baseVal.height);
  for(const track of tracks){
    const lines=[];
    for(const c of track.clips){
      if(t<num(c.start)||(c.end!==null&&t>=num(c.end)))continue;
      const src=num(c.source_start)+(t-num(c.start))*num(c.rate);
      lines.push(c.path+' ['+c.input_id+':'+c.media[0]+':'+c.index+']  source '+src.toFixed(4)+' s');
      for(const l of c.layers){
        const local=t*num(l.scale)+num(l.offset);
        const values=Object.entries(l.curves).map(([k,v])=>k+'='+evaluate(v,local).toFixed(3));
        lines.push('  '+l.node+' '+l.name+' ['+l.port+']  '+local.toFixed(4)+' s  '+values.join(' '));
      }
    }
    for(const e of track.effects)if(t>=num(e.start)&&t<num(e.end))lines.push(e.name);
    track.view.textContent=track.warning||lines.join('\n')||'No active sources';
  }
}
slider.oninput=update;
svg.onclick=e=>{
  const x=new DOMPoint(e.clientX,e.clientY).matrixTransform(svg.getScreenCTM().inverse()).x;
  slider.value=Number(slider.min)+(x-270)/820*(slider.max-slider.min); update();
};
update();
"""


def frame_png(pipeline, node, at):
    """Decode a single local intermediate, never executing production output arguments."""
    from ffmpeg_sdk.timeline import _time
    from ffmpeg_sdk.pipeline import Pipeline
    import subprocess

    doc = pipeline.to_ir()
    if len(doc.get("graphs", [])) != 1:
        raise ValueError("Frame preview requires one filter graph")
    for inp in doc["inputs"]:
        path = Path(inp["url"])
        if not path.is_file() or inp.get("raw"):
            raise ValueError("Frame preview requires local files without raw input arguments")
        inp["url"] = str(path.resolve())
    t = _time(at)
    query = Pipeline.from_ir(doc).to_timeline(probe_inputs=True).at(t)
    clocks = {
        layer["time"]
        for track in query["tracks"]
        if track["media"] == "video"
        for clip in track["clips"]
        for layer in clip["layers"]
        if layer["node"] == node
    }
    if len(clocks) != 1:
        raise ValueError("Choose a video node with one active local time at this playhead")
    g = doc["graphs"][0]
    keep = {node}
    # A shared split or A/V concat must still have a consumer on every pad.
    while True:
        old = len(keep)
        keep.update(link["from"]["node"] for link in g["links"] if link["to"]["node"] in keep)
        if len(keep) == old:
            break
    nodes = [n for n in g["nodes"] if n["id"] in keep]
    links = []
    found = False
    for link in g["links"]:
        src = link["from"]
        if src["node"] not in keep:
            continue
        if link["to"]["node"] not in keep:
            media = src["media"]
            key = f"inspect{len(nodes)}"
            if src["node"] == node and media == "video" and not found:
                nodes.append(dict(kind="label", id=key, media=media, **{"as": "still"}))
                found = True
            else:
                nodes.append(
                    dict(
                        kind="filter",
                        id=key,
                        filter="nullsink" if media == "video" else "anullsink",
                    )
                )
            link["to"] = dict(node=key, pad=0, media=media)
        links.append(link)
    if not found:
        raise ValueError("Node has no video output")
    # Replace all output specifications and discard global flags.
    preview = Pipeline.from_ir(
        {
            "ir_version": doc["ir_version"],
            "inputs": doc["inputs"],
            "graphs": [dict(id=g["id"], nodes=nodes, links=links)],
            "outputs": [
                {
                    "url": "pipe:1",
                    "streams": [{"media": "video", "source": {"graph": g["id"], "pad": "still"}}],
                }
            ],
        }
    )
    args = preview.to_argv()
    args[-1:] = [
        "-ss",
        str(float(F(clocks.pop()))),
        "-frames:v",
        "1",
        "-c:v",
        "png",
        "-f",
        "image2pipe",
        "pipe:1",
    ]
    result = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", *args], capture_output=True, timeout=60
    )
    if result.returncode or not result.stdout.startswith(b"\x89PNG"):
        raise ValueError(result.stderr.decode(errors="replace") or "No frame available")
    return result.stdout

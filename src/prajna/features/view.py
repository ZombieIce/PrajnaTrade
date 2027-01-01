"""Offline view of a checked comparison. No market, expression or account access."""
from collections import Counter
from html import escape
from statistics import fmean

from prajna.contracts.schema import canonical_json


def _e(value):
    return escape(str(value))


def _pct(values):
    return f"{fmean(values):.4%}" if values else "—"


def _chart(series, days):
    """Plot all definitions on a shared axis for this security. Missing cells break the line."""
    values = [v for _, rows in series for v in rows if v is not None]
    if not values:
        return "<p>没有可见因子值，未绘线。</p>"
    lo, hi = min(values), max(values)
    svg = ['<svg viewBox="0 0 620 159" role="img" aria-label="逐日因子值；各参数共用纵轴">',
           f'<text x="2" y="14">{hi:.4g}</text><text x="2" y="130">{lo:.4g}</text>']
    for i, (label, rows) in enumerate(series):
        color = f"hsl({(165+i*137)%360},65%,35%)"
        last = None
        for j, v in enumerate(rows):
            if v is None:
                last = None
                continue
            x = 54 + 556 * j/max(1, len(days)-1)
            y = 71 if hi == lo else 130 - 118*((v-lo)/(hi-lo))
            if last:
                svg.append(f'<line x1="{last[0]:.2f}" y1="{last[1]:.2f}" x2="{x:.2f}" y2="{y:.2f}" stroke="{color}"/>')
            svg.append(f'<circle cx="{x:.2f}" cy="{y:.2f}" r="2.8" fill="{color}"><title>{_e(label)} · '
                       f'{_e(days[j])} · {_e(v)}</title></circle>')
            last = x, y
    svg.append(f'<text x="54" y="151">{_e(days[0])}</text><text x="610" y="151" text-anchor="end">{_e(days[-1])}</text>')
    return "".join(svg) + "</svg>"


def render(result):
    reports, days = result["reports"], result["development"]
    labels = [f'{r["definition"]["name"]} {canonical_json(r["definition"]["parameters"])} [{r["id"][:8]}]' for r in reports]
    rows = [{(v["symbol"], v["session"]): j for j, v in enumerate(r["rows"])} for r in reports]
    cells = [(s, d) for s in result["symbols"] for d in days]
    page = ['<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
            '<title>因子比较</title><style>body{font:16px/1.6 system-ui;max-width:960px;margin:2em auto;padding:0 1em;'
            'color:#173332;overflow-wrap:anywhere}h2{margin-top:2em}svg{width:100%;max-width:720px}svg text{font:11px system-ui}'
            'td,th{text-align:left;border-bottom:1px solid #ccc;padding:.4em}table{border-collapse:collapse}code{color:#175a55}'
            '</style><h1>因子比较 · '+_e(result["name"])+'</h1>']
    for key in ("scope", "data_kind", "time_basis", "pricing", "version", "build"):
        page.append(f'<div>{key}: <code>{_e(result[key])}</code></div>')
    warmup = result["warmup"]
    page.append(f'<p>预热：{len(warmup)} 日（{_e(warmup[0])+" 至 "+_e(warmup[-1]) if warmup else "无"}）；'
                f'开发窗：{_e(days[0])} 至 {_e(days[-1])}；标的：{_e(", ".join(result["symbols"]))}。</p>')
    if note := result.get("favorite"):
        page.append(f'<p>收藏：{_e(note["name"])} · '+("已取消" if note.get("cleared") else
                    f'主观评价：{_e(note["rating"]) if note["rating"] is not None else "暂无"}/5')+"</p>")
    page.append("<h2>逐日信号</h2><p>同一标的共用纵轴；缺值留空，不跨缺口连线。</p>")
    for i, (r, label) in enumerate(zip(reports, labels, strict=True)):
        missing = Counter(v["reason"] for v in r["rows"] if v["reason"])
        page.append(f'<p><b style="color:hsl({(165+i*137)%360},65%,35%)">{_e(label)}</b> · '
                    f'<code>{_e(r["definition"]["formula"])}</code> · 缺值原因：'
                    + ("；".join(f"{_e(reason)} × {count}" for reason, count in missing.items()) or "无")+"</p>")
    for symbol in result["symbols"]:
        page.append(f'<h3>{_e(symbol)}</h3>')
        page.append(_chart([(label, [r["rows"][ix[symbol, day]]["value"] for day in days])
                            for label, r, ix in zip(labels, reports, rows, strict=True)], days))
    page.append('<h2>同样本纯价基准</h2><p>逐期限对齐所有显示定义的标的与信号日，仅保留信号有效且端点收盘可用的样本。'
                '基准是全部共同样本的等权平均后续涨跌幅；正信号列只取该定义大于零的子集。均非账户收益，不含费用或分红。'
                '未来标签仅供回顾，不传给 Discovery。</p>')
    if not reports[0].get("horizons"):
        page.append("<p>未请求后续期限。</p>")
    else:
        page.append('<table><tr><th>期限</th><th>定义</th><th>共同样本</th><th>基准</th><th>正信号数 / 均值</th>'
                    '<th>未成熟</th><th>其余不可用¹</th></tr>')
        for h, horizon in enumerate(reports[0]["horizons"]):
            n = str(horizon["sessions"])
            common = [k for k in cells if all(r["outcomes"][n][ix[k]] is not None for r, ix in zip(reports, rows, strict=True))]
            baseline = _pct([reports[0]["outcomes"][n][rows[0][k]] for k in common])
            for label, r, ix in zip(labels, reports, rows, strict=True):
                positive = [r["outcomes"][n][ix[k]] for k in common if r["rows"][ix[k]]["value"] > 0]
                stats = r["horizons"][h]
                page.append(f'<tr><td>{n} 日</td><td>{_e(label)}</td><td>{len(common)}</td><td>{baseline}</td>'
                            f'<td>{len(positive)} / {_pct(positive)}</td><td>{stats["immature"]}</td>'
                            f'<td>{stats["unavailable"]}</td></tr>')
        page.append("</table><small>¹ 分定义计数：信号缺失或对应起止收盘缺失、不可见或非正。未成熟指窗口末端无足够后续日。</small>")
    page.append("<details><summary>逐格数值和原因</summary><table><tr><th>标的 / 日期</th>"
                +"".join(f"<th>{_e(label)}</th>" for label in labels)+"</tr>")
    for k in cells:
        vals = [r["rows"][ix[k]] for r, ix in zip(reports, rows, strict=True)]
        page.append(f'<tr><th>{_e(k[0])} / {_e(k[1])}</th>'+"".join(
            f'<td>{_e(v["reason"] or v["value"])}</td>' for v in vals)+"</tr>")
    return "".join(page)+"</table></details></html>"

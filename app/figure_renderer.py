"""Trusted headless child. Reads bounded JSON; never executes Skill/model code."""
from __future__ import annotations

import base64
import io
import json
import math
import re
import sys
import textwrap
from datetime import date

import matplotlib
matplotlib.use('Agg')
from matplotlib import font_manager
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure

VERSION='matplotlib-declarative-v1'


def label(value,limit=180):
    return str(value or '').replace('\x00','')[:limit]


def render(payload):
    choices=payload['plan']['figures'];charts={item['chart_id']:item for item in payload['charts']}
    if not 1<=len(choices)<=12:raise ValueError('figure_count_limit')
    import os
    custom_font = os.environ.get('ADRS_CJK_FONT_PATH')
    if custom_font and os.path.isfile(custom_font):
        try:
            font_manager.fontManager.addfont(custom_font)
        except Exception:
            pass
    names={item.name for item in font_manager.fontManager.ttflist}
    candidates=[
        'Noto Sans CJK SC','Source Han Sans SC','Source Han Sans CN',
        'WenQuanYi Micro Hei','WenQuanYi Zen Hei','PingFang SC','Hiragino Sans GB',
        'Microsoft YaHei','SimHei','STHeiti','Noto Sans CJK JP','Noto Serif CJK SC',
        'Droid Sans Fallback','Arial Unicode MS',
    ]
    chosen=next((name for name in candidates if name in names),None)
    if re.search(r'[\u2e80-\u9fff]',json.dumps(payload,ensure_ascii=False)) and not chosen:
        raise ValueError('cjk_font_unavailable')
    font=chosen or 'DejaVu Sans'
    assets=[]
    with matplotlib.rc_context({'font.family':[font,'DejaVu Sans'],'text.usetex':False,
            'text.parse_math':False,'svg.fonttype':'path','pdf.fonttype':42,'font.size':10,
            'figure.facecolor':'#fcfbf9','axes.facecolor':'#fcfbf9',
            'axes.edgecolor':'#b6c2c8','axes.linewidth':0.85,
            'axes.labelcolor':'#243540','axes.titlecolor':'#0f212b',
            'xtick.color':'#3b4e5a','ytick.color':'#3b4e5a',
            'grid.color':'#c8d3d8','grid.linestyle':'--','grid.linewidth':0.65,
            'axes.spines.top':False,'axes.spines.right':False,'axes.unicode_minus':False}):
        for choice in choices:
            chart=charts[choice['chart_id']];kind=choice['kind']
            width=float(choice['width']);height=float(choice['height']);dpi=int(choice['dpi'])
            if not 5<=width<=12 or not 3<=height<=9 or not 120<=dpi<=360:
                raise ValueError('figure_dimensions_invalid')
            if kind=='matrix':width=max(width,10);height=max(height,7)
            if kind=='bar':height=max(height,min(9,1.5+.18*min(40,len(chart.get('points') or []))))
            fig=Figure(figsize=(width,height),dpi=dpi,layout='constrained',facecolor='#fcfbf9');FigureCanvasAgg(fig)
            ax=fig.add_subplot()
            pub_palette=['#0f2c38','#0e7c6b','#e5484d','#d97706','#5b6abf','#2a9d8f','#8c564b'] if choice['palette']=='colorblind' else ['#1f2933','#4b5563','#6b7280','#9ca3af','#cbd5e1']
            color=pub_palette[0] if choice['palette']=='colorblind' else '#333333'
            notes=[];subset={}
            if kind in {'bar','line'}:
                points=chart.get('points') or []
                if not points or len(points)>200:raise ValueError('point_count_invalid')
                limit=40 if kind=='bar' else 200
                shown=points[:limit];subset={'shown_points':len(shown),'total_points':len(points)}
                if len(shown)<len(points):notes.append(f'展示前{len(shown)}项，共{len(points)}项；完整数据见研究记录。')
                values=[]
                for point in shown:
                    value=point.get('value')
                    if value is not None and (isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value)):
                        raise ValueError('nonfinite_or_non_numeric_measurement')
                    values.append(value)
                labels=[label(point.get('label'),100) for point in shown]
                if kind=='bar':
                    positions=list(range(len(shown)))
                    ax.barh(positions,[value or 0 for value in values],color=color,height=.7)
                    ax.set_yticks(positions,labels=[text if len(text)<=28 else text[:27]+'…' for text in labels],fontsize=9);ax.invert_yaxis()
                    finite=[value for value in values if value is not None]
                    low=min([0,*finite]);high=max([0,*finite]);span=max(high-low,1)
                    ax.set_xlim(low-.02*span if low<0 else 0,high+.2*span)
                    for index,value in enumerate(values):
                        ax.annotate('未覆盖' if value is None else f'{value:g}',(value or 0,index),
                            xytext=(4 if (value or 0)>=0 else -4,0),textcoords='offset points',
                            ha='left' if (value or 0)>=0 else 'right',va='center',fontsize=9)
                    ax.set_xlabel(label(chart['unit_label']));ax.grid(axis='x',alpha=.2);ax.set_axisbelow(True)
                else:
                    if chart.get('source_chart_id',chart['chart_id'])!='annual_publications':raise ValueError('line_requires_ordered_time_axis')
                    ax.plot(range(len(shown)),[math.nan if value is None else value for value in values],
                        color=color,marker='o',markersize=4,linewidth=1.7)
                    every=max(1,math.ceil(len(shown)/12));ticks=list(range(0,len(shown),every))
                    ax.set_xticks(ticks,labels=[labels[index] for index in ticks],rotation=45 if len(ticks)>8 else 0)
                    ax.set_ylabel(label(chart['unit_label']));ax.set_xlabel('发表年份')
                    ax.set_ylim(bottom=0);ax.grid(alpha=.2)
                    if any(value is None for value in values):notes.append('缺失年份保留断点，不插值。')
            elif kind=='flow':
                from matplotlib.patches import FancyArrowPatch,FancyBboxPatch
                nodes=chart.get('nodes') or [];edges=chart.get('edges') or []
                if not 2<=len(nodes)<=8 or not 1<=len(edges)<=12:raise ValueError('mechanism_graph_size_invalid')
                positions={node['id']:(node['x'],node['y']) for node in nodes}
                if len(positions)!=len(nodes) or any(not math.isfinite(value) or not 0<=value<=1 for xy in positions.values() for value in xy):
                    raise ValueError('mechanism_graph_positions_invalid')
                colors={'data_flow':'#0072B2','control_flow':'#009E73','dependency':'#8c564b','feedback':'#CC79A7'}
                names={'data_flow':'数据流','control_flow':'控制流','dependency':'依赖','feedback':'反馈'}
                styles={'data_flow':'-','control_flow':'--','dependency':':','feedback':'-.'}
                for edge in edges:
                    if edge['source'] not in positions or edge['target'] not in positions or edge['relation'] not in colors:
                        raise ValueError('mechanism_graph_edge_invalid')
                    start,end=positions[edge['source']],positions[edge['target']]
                    dx,dy=end[0]-start[0],end[1]-start[1]
                    if start==end:
                        from matplotlib.path import Path as DrawingPath
                        side=-1 if start[0]>.6 else 1
                        a=(start[0]+side*.11,start[1]-.025);b=(start[0]+side*.11,start[1]+.025)
                        path=DrawingPath([a,(start[0]+side*.22,start[1]-.13),(start[0]+side*.22,start[1]+.13),b],
                            [DrawingPath.MOVETO,DrawingPath.CURVE4,DrawingPath.CURVE4,DrawingPath.CURVE4])
                        arrow={'path':path};text_xy=(start[0]+side*.17,start[1])
                    else:
                        fraction=min(.105/abs(dx) if dx else float('inf'),.045/abs(dy) if dy else float('inf'))
                        a=(start[0]+fraction*dx,start[1]+fraction*dy);b=(end[0]-fraction*dx,end[1]-fraction*dy)
                        curve='arc3,rad='+str(.2 if edge['relation'] in {'dependency','feedback'} else 0)
                        arrow={'posA':a,'posB':b,'connectionstyle':curve};text_xy=((a[0]+b[0])/2,(a[1]+b[1])/2-.02)
                    ax.add_patch(FancyArrowPatch(**arrow,arrowstyle='-|>',mutation_scale=13,color=colors[edge['relation']],
                        linewidth=1.3,linestyle=styles[edge['relation']],zorder=1))
                    ax.text(*text_xy,label(edge['label'],12),fontsize=7,
                        ha='center',va='center',bbox={'facecolor':'white','edgecolor':'none','alpha':.85},zorder=2)
                for node in nodes:
                    x,y=positions[node['id']]
                    ax.add_patch(FancyBboxPatch((x-.105,y-.045),.21,.09,boxstyle='round,pad=.005',
                        facecolor='#edf3f6',edgecolor=color,linewidth=1,zorder=3))
                    wrap=8 if re.search(r'[\u2e80-\u9fff]',node['label']) else 16
                    short=label(node['label'],wrap*2)+('…' if len(node['label'])>wrap*2 else '')
                    ax.text(x,y,'\n'.join(textwrap.wrap(short,width=wrap+1)),ha='center',va='center',fontsize=9,zorder=4)
                ax.set_xlim(0,1);ax.set_ylim(1,0);ax.axis('off')
                from matplotlib.lines import Line2D
                ax.legend(handles=[Line2D([0],[0],color=colors[key],linestyle=styles[key],label=names[key]) for key in colors],
                    loc='lower center',ncol=4,fontsize=7,frameon=False)
                notes.append('箭头注明数据、控制、依赖或反馈，组件位置用于排版。图中文字缩略，组件全称和关系见配套数据。')
                subset={'shown_nodes':len(nodes),'shown_edges':len(edges)}
            elif kind=='timeline':
                from matplotlib import dates as mdates
                from matplotlib.lines import Line2D
                events=chart.get('events') or []
                if not 1<=len(events)<=16:raise ValueError('timeline_panel_count_invalid')
                lower=date.fromisoformat(chart['axis_lower']);upper=date.fromisoformat(chart['axis_upper'])
                if lower>upper:raise ValueError('timeline_axis_bounds_invalid')
                axis_start=mdates.date2num(lower);axis_end=mdates.date2num(upper)
                padding=max(30,(axis_end-axis_start)*.04)
                cat_colors={'publication':'#0072B2','preprint_version':'#56B4E9','release':'#009E73',
                    'deployment':'#E69F00','collaboration':'#CC79A7','open_source_release':'#D55E00'}
                cat_names={'publication':'发表','preprint_version':'预印本版本','release':'版本发布',
                    'deployment':'系统部署','collaboration':'正式合作','open_source_release':'开源/数据发布'}
                used_cats=[]
                for index,event in enumerate(events):
                    start=date.fromisoformat(event['lower']);end=date.fromisoformat(event['upper'])
                    if not lower<=start<=end<=upper:raise ValueError('timeline_event_outside_axis')
                    x1,x2=mdates.date2num(start),mdates.date2num(end)
                    ev_cat=event.get('event_type') or event.get('date_kind') or 'publication'
                    ev_color=cat_colors.get(ev_cat,color) if choice['palette']=='colorblind' else '#444444'
                    if ev_cat not in used_cats:used_cats.append(ev_cat)
                    ax.hlines(index,x1,x2,color=ev_color,linewidth=5,alpha=.78)
                    ax.scatter([x1],[index],s=26,color=ev_color,zorder=3)
                    badge=f"[{cat_names.get(ev_cat,ev_cat)}] " if len({e.get('event_type') or e.get('date_kind') or 'publication' for e in events})>1 else ''
                    ax.annotate(badge+label(event['date_label'],40),(x2,index),xytext=(4,0),textcoords='offset points',
                        va='center',fontsize=8)
                titles=[label(event['label'],54)+('…' if len(event['label'])>54 else '') for event in events]
                ax.set_yticks(range(len(events)),labels=['\n'.join(textwrap.wrap(title,width=23)) for title in titles],fontsize=8)
                ax.set_ylim(len(events)-.35,-.8);ax.set_xlim(axis_start-padding,axis_end+padding*5)
                locator=mdates.AutoDateLocator(minticks=3,maxticks=6)
                ax.xaxis.set_major_locator(locator);ax.xaxis.set_major_formatter(mdates.ConciseDateFormatter(locator))
                ax.tick_params(axis='x',labelsize=8);ax.grid(axis='x',alpha=.2);ax.set_axisbelow(True)
                ax.set_xlabel('事件日期区间；区间重叠不确定先后')
                if len(used_cats)>1:
                    ax.legend(handles=[Line2D([0],[0],color=cat_colors.get(c,color) if choice['palette']=='colorblind' else '#444444',
                        linewidth=4,label=cat_names.get(c,c)) for c in used_cats],loc='upper right',fontsize=7,frameon=False)
                subset={'shown_events':len(events),'total_events':chart.get('total_events',len(events)),'event_types':used_cats}
                notes.append('横线为原日期精度范围，圆点标记范围起点；不同事件类别分别标注，不连接事件，不表示因果或继承。')
            elif kind=='experiment_comparison':
                groups=chart.get('groups') or []
                if not 1<=len(groups)<=4:raise ValueError('experiment_group_count_invalid')
                fig.clear()
                axes=fig.subplots(len(groups),1,squeeze=False)
                palette=['#0e7c6b','#0f2c38','#e5484d','#d97706'] if choice['palette']=='colorblind' else ['#222222','#555555','#888888','#aaaaaa']
                total_entries=0
                for g_idx,grp in enumerate(groups):
                    gax=axes[g_idx][0]
                    entries=(grp.get('entries') or [])[:12]
                    if not entries:raise ValueError('experiment_group_entries_missing')
                    total_entries+=len(entries)
                    vals=[]
                    for entry in entries:
                        v=entry.get('value')
                        if v is not None and (isinstance(v,bool) or not isinstance(v,(int,float)) or not math.isfinite(v)):
                            raise ValueError('nonfinite_or_non_numeric_measurement')
                        vals.append(v)
                    lbls=[label(e.get('label'),38) for e in entries]
                    pos=list(range(len(entries)))
                    bar_color=palette[g_idx%len(palette)]
                    finite=[v for v in vals if v is not None]
                    peak_val=max(finite) if finite else None
                    bar_colors=[('#e5484d' if (choice['palette']=='colorblind' and peak_val is not None and v==peak_val and len(finite)>2) else bar_color) for v in vals]
                    gax.barh(pos,[v or 0 for v in vals],color=bar_colors,height=.62,edgecolor='#fcfbf9',linewidth=0.8,alpha=0.92)
                    if len(finite)>=3:
                        mean_v=sum(finite)/len(finite)
                        gax.axvline(mean_v,color='#7c8d98',linestyle=':',linewidth=1.0,zorder=1)
                    gax.set_yticks(pos,labels=lbls,fontsize=8.5);gax.invert_yaxis()
                    low=min([0,*finite]);high=max([0,*finite]);span=max(high-low,1)
                    gax.set_xlim(low-.02*span if low<0 else 0,high+.26*span)
                    unit=label(grp.get('unit') or chart.get('unit_label') or '',30)
                    for idx,v in enumerate(vals):
                        is_peak=(peak_val is not None and v==peak_val and len(finite)>2)
                        gax.annotate('未覆盖' if v is None else f'{v:g} {unit}'.strip(),(v or 0,idx),
                            xytext=(5,0),textcoords='offset points',ha='left',va='center',fontsize=8.2,
                            weight='bold' if is_peak else 'normal',color='#0f212b' if is_peak else '#334652')
                    cond=label(grp.get('condition_summary') or grp.get('group_label') or f'条件组 {g_idx+1}',90)
                    metric_name=label(grp.get('metric') or chart.get('unit_label') or '指标',40)
                    gax.set_title(f'{metric_name}  ·  {cond}',fontsize=9.8,loc='left',weight='bold',color='#0f212b',pad=6)
                    gax.grid(axis='x',alpha=.32);gax.set_axisbelow(True)
                    gax.spines['left'].set_color('#9aaab3');gax.spines['bottom'].set_color('#9aaab3')
                ax=axes[0][0]
                subset={'shown_groups':len(groups),'shown_entries':total_entries}
                notes.append('不同实验条件分面独立展示，虚线为组均值，不跨条件强行排序；缺失值保留原状。')
            elif kind=='multi_panel':
                panels=(chart.get('panels') or [])[:4]
                if not 2<=len(panels)<=4:raise ValueError('multi_panel_count_invalid')
                fig.clear()
                ncols=2;nrows=math.ceil(len(panels)/2)
                axes=fig.subplots(nrows,ncols,squeeze=False)
                for idx,panel in enumerate(panels):
                    pax=axes[idx//ncols][idx%ncols]
                    pts=(panel.get('points') or [])[:12]
                    if not pts:raise ValueError('multi_panel_points_missing')
                    vals=[p.get('value') for p in pts]
                    if any(v is not None and (isinstance(v,bool) or not isinstance(v,(int,float)) or not math.isfinite(v)) for v in vals):
                        raise ValueError('nonfinite_or_non_numeric_measurement')
                    pax.bar(range(len(pts)),[v or 0 for v in vals],color=color,alpha=.85)
                    pax.set_xticks(range(len(pts)),labels=[label(p.get('label'),12) for p in pts],rotation=30,ha='right',fontsize=7)
                    pax.set_title(label(panel.get('title') or f'Panel {idx+1}',40),fontsize=9)
                    pax.set_ylabel(label(panel.get('unit_label') or '',24),fontsize=8)
                    pax.grid(axis='y',alpha=.2)
                for idx in range(len(panels),nrows*ncols):axes[idx//ncols][idx%ncols].axis('off')
                ax=axes[0][0]
                subset={'shown_panels':len(panels)}
                notes.append('多面板分别按各自口径展示，不跨面板直接汇总。')
            elif kind=='heatmap':
                rows=chart.get('matrix_values') or []
                row_labels=[label(x,24) for x in (chart.get('row_labels') or [])]
                col_labels=[label(x,24) for x in (chart.get('col_labels') or chart.get('column_labels') or [])]
                if not rows or not row_labels or not col_labels or len(rows)!=len(row_labels) or any(len(r)!=len(col_labels) for r in rows):
                    raise ValueError('heatmap_dimensions_invalid')
                if len(row_labels)>16 or len(col_labels)>16:raise ValueError('heatmap_size_limit')
                grid=[]
                finite_vals=[]
                for r in rows:
                    row_vals=[]
                    for v in r:
                        if v is not None and (isinstance(v,bool) or not isinstance(v,(int,float)) or not math.isfinite(v)):
                            raise ValueError('nonfinite_or_non_numeric_measurement')
                        fv = math.nan if v is None else float(v)
                        if not math.isnan(fv): finite_vals.append(fv)
                        row_vals.append(fv)
                    grid.append(row_vals)
                cmap='Greys' if choice['palette']=='grayscale' else 'YlGnBu'
                im=ax.imshow(grid,cmap=cmap,aspect='auto')
                ax.set_xticks(range(len(col_labels)),labels=col_labels,rotation=30,ha='right',fontsize=8.5)
                ax.set_yticks(range(len(row_labels)),labels=row_labels,fontsize=8.5)
                ax.set_xticks([i-0.5 for i in range(1,len(col_labels))],minor=True)
                ax.set_yticks([i-0.5 for i in range(1,len(row_labels))],minor=True)
                ax.grid(which='minor',color='#fcfbf9',linestyle='-',linewidth=1.5)
                ax.tick_params(which='minor',bottom=False,left=False)
                for sp in ax.spines.values():
                    sp.set_visible(False)
                vmin = min(finite_vals) if finite_vals else 0.0
                vmax = max(finite_vals) if finite_vals else 1.0
                vspan = (vmax - vmin) if vmax > vmin else 1.0
                for ri,r in enumerate(grid):
                    for ci,v in enumerate(r):
                        norm_v = 0.0 if math.isnan(v) else (v - vmin) / vspan
                        txt_color = '#FFFFFF' if (not math.isnan(v) and norm_v >= 0.56) else '#13242d'
                        ax.text(ci,ri,'—' if math.isnan(v) else f'{v:g}',ha='center',va='center',fontsize=8.0,color=txt_color,weight='bold' if norm_v>=0.56 else 'normal')
                cb=fig.colorbar(im,ax=ax,shrink=.82,pad=0.025,label=label(chart.get('unit_label') or '',28))
                cb.outline.set_linewidth(0.5);cb.outline.set_edgecolor('#b6c2c8')
                subset={'rows':len(row_labels),'cols':len(col_labels)}
                notes.append('热力图缺失单元格标记为“—”，不进行插值。')
            elif kind=='scatter':
                pts=(chart.get('points') or [])[:80]
                if not pts:raise ValueError('scatter_points_missing')
                xs,ys,lbls=[],[],[]
                for p in pts:
                    x,y=p.get('x'),p.get('y')
                    if any(isinstance(v,bool) or not isinstance(v,(int,float)) or not math.isfinite(v) for v in (x,y)):
                        raise ValueError('nonfinite_or_non_numeric_measurement')
                    xs.append(float(x));ys.append(float(y));lbls.append(label(p.get('label'),24))
                x_span=max(xs)-min(xs) or 1.0;y_span=max(ys)-min(ys) or 1.0
                ax.set_xlim(min(xs)-0.10*x_span,max(xs)+0.16*x_span)
                ax.set_ylim(min(ys)-0.12*y_span,max(ys)+0.16*y_span)
                if len(xs)>=3:
                    sx=sorted(xs)[len(xs)//2];sy=sorted(ys)[len(ys)//2]
                    ax.axvline(sx,color='#9aaab3',linestyle=':',linewidth=0.9,alpha=0.65,zorder=1)
                    ax.axhline(sy,color='#9aaab3',linestyle=':',linewidth=0.9,alpha=0.65,zorder=1)
                pt_colors=[pub_palette[idx%len(pub_palette)] for idx in range(len(xs))] if len(xs)<=7 else [pub_palette[1]]*len(xs)
                ax.scatter(xs,ys,s=68,c=pt_colors,edgecolors='#ffffff',linewidths=1.2,alpha=.94,zorder=3)
                # Smart non-overlapping label placement via normalized-space collision checks
                placed: list[tuple[float,float]] = []
                offsets=[(7,6),(-7,7),(7,-11),(-7,-11),(11,13),(-11,13),(11,-15),(0,14)]
                for x,y,lbl in zip(xs,ys,lbls):
                    if not lbl:continue
                    nx,ny=(x-min(xs))/x_span,(y-min(ys))/y_span
                    best_off=offsets[0]
                    for dx_pt,dy_pt in offsets:
                        cx=nx+dx_pt*0.011;cy=ny+dy_pt*0.016
                        if all(abs(cx-px)>0.11 or abs(cy-py)>0.065 for px,py in placed):
                            best_off=(dx_pt,dy_pt);placed.append((cx,cy));break
                    else:
                        placed.append((nx+best_off[0]*0.011,ny+best_off[1]*0.016))
                    ha='left' if best_off[0]>=0 else 'right'
                    ax.annotate(lbl,(x,y),xytext=best_off,textcoords='offset points',ha=ha,va='center',
                        fontsize=7.6,color='#182c36',
                        bbox={'boxstyle':'round,pad=0.16','facecolor':'#fcfbf9','edgecolor':'none','alpha':0.82},
                        arrowprops={'arrowstyle':'-','color':'#9aaab3','lw':0.6} if abs(best_off[0])>8 or abs(best_off[1])>10 else None,
                        zorder=4)
                ax.set_xlabel(label(chart.get('x_label') or 'X',40),weight='bold')
                ax.set_ylabel(label(chart.get('y_label') or chart.get('unit_label') or 'Y',40),weight='bold')
                ax.grid(alpha=.32);ax.set_axisbelow(True)
                subset={'shown_points':len(pts)}
                notes.append('散点取舍图仅展示来源实测坐标，虚线标注中位数参考线，不拟合趋势线。')
            elif kind=='radar':
                axes_labels=[label(x,20) for x in (chart.get('axes') or [])]
                series=(chart.get('series') or [])[:5]
                if not 3<=len(axes_labels)<=10 or not series:raise ValueError('radar_dimensions_invalid')
                fig.clear()
                ax=fig.add_subplot(projection='polar',facecolor='#fcfbf9')
                angles=[2*math.pi*i/len(axes_labels) for i in range(len(axes_labels))]
                angles_closed=angles+angles[:1]
                palette=['#0e7c6b','#e5484d','#0f2c38','#d97706','#5b6abf'] if choice['palette']=='colorblind' else ['#1f2933','#4b5563','#6b7280','#9ca3af','#cbd5e1']
                ax.spines['polar'].set_color('#b6c2c8');ax.spines['polar'].set_linewidth(0.9)
                ax.grid(color='#cad5db',linestyle='--',linewidth=0.7)
                ax.tick_params(axis='y',labelsize=7.5,colors='#627480')
                for s_idx,s in enumerate(series):
                    vals=s.get('values') or []
                    if len(vals)!=len(axes_labels) or any(isinstance(v,bool) or not isinstance(v,(int,float)) or not math.isfinite(v) for v in vals):
                        raise ValueError('nonfinite_or_non_numeric_measurement')
                    closed=list(vals)+[vals[0]]
                    c=palette[s_idx%len(palette)]
                    ax.plot(angles_closed,closed,color=c,linewidth=2.1,marker='o',markersize=4.2,
                        markerfacecolor='#fcfbf9',markeredgewidth=1.4,label=label(s.get('label') or f'S{s_idx+1}',24))
                    ax.fill(angles_closed,closed,color=c,alpha=.13)
                ax.set_xticks(angles,labels=axes_labels,fontsize=8.5)
                ax.tick_params(axis='x',pad=8,colors='#182c36')
                ax.legend(loc='upper right',bbox_to_anchor=(1.26,1.12),fontsize=7.8,frameon=True,
                    facecolor='#fcfbf9',edgecolor='#d7e0e4')
                subset={'axes':len(axes_labels),'series':len(series)}
                notes.append('雷达图各轴使用统一声明量尺，仅呈现来源已记录维度。')
            elif kind=='network':
                from matplotlib.patches import FancyArrowPatch
                nodes=(chart.get('nodes') or [])[:24]
                ids={item['id'] for item in nodes}
                edges=[edge for edge in chart.get('edges',[]) if edge['source'] in ids and edge['target'] in ids][:60]
                if not nodes:raise ValueError('network_nodes_missing')
                deg={item['id']:0 for item in nodes}
                for edge in edges:
                    deg[edge['source']]=deg.get(edge['source'],0)+1
                    deg[edge['target']]=deg.get(edge['target'],0)+1
                angles={item['id']:2*math.pi*index/len(nodes) for index,item in enumerate(nodes)}
                positions={nid:(math.cos(ang),math.sin(ang)) for nid,ang in angles.items()}
                for edge in edges:
                    start,end=positions[edge['source']],positions[edge['target']]
                    ax.add_patch(FancyArrowPatch(posA=start,posB=end,connectionstyle='arc3,rad=0.12',
                        arrowstyle='-',color='#7a909c',alpha=.45,linewidth=1.15,zorder=1))
                for idx,node in enumerate(nodes):
                    nid=node['id']
                    x,y=positions[nid];ang=angles[nid]
                    node_color=pub_palette[0] if deg.get(nid,0)>=2 else pub_palette[1]
                    ax.scatter([x],[y],s=54+18*min(deg.get(nid,0),5),color=node_color,
                        edgecolors='#fcfbf9',linewidths=1.4,zorder=3)
                    lx, ly = x * 1.16, y * 1.16
                    ha = 'left' if math.cos(ang) >= -0.05 else 'right'
                    va = 'bottom' if math.sin(ang) > 0.35 else ('top' if math.sin(ang) < -0.35 else 'center')
                    wrapped = textwrap.fill(label(node['label'], 48), width=18)
                    ax.text(lx, ly, wrapped, ha=ha, va=va, fontsize=7.8, color='#13242d', weight='bold' if deg.get(nid,0)>=2 else 'normal',
                        bbox={'boxstyle':'round,pad=0.18','facecolor':'#fcfbf9','edgecolor':'none','alpha':0.88},zorder=4)
                ax.set_xlim(-1.95,1.95);ax.set_ylim(-1.6,1.6);ax.set_aspect('equal');ax.axis('off')
                subset={'shown_nodes':len(nodes),'total_nodes':len(chart.get('nodes') or []),
                    'shown_edges':len(edges),'total_edges':len(chart.get('edges') or [])}
                notes.append('节点大小反映连线度，连线表示有来源的关系观察，位置与距离不表示相似度或合作强度。')
                if subset['shown_edges']<subset['total_edges'] or subset['shown_nodes']<subset['total_nodes']:
                    notes.append('图示为部分节点／连线，完整关系见数据表。')
            elif kind=='matrix':
                all_columns=chart.get('columns') or []
                all_rows=chart.get('rows') or []
                if not all_rows and chart.get('points'):
                    all_columns=['条目',chart['unit_label']]
                    all_rows=[{'values':[point['label'],'未覆盖' if point.get('value') is None else str(point['value'])]}
                        for point in chart['points']]
                if not all_rows and chart.get('edges'):
                    names={item['id']:item['label'] for item in chart.get('nodes',[])}
                    all_columns=['参与方','参与方','来源关系']
                    all_rows=[{'values':[names.get(edge['source'],edge['source']),names.get(edge['target'],edge['target']),edge.get('label','')]}
                        for edge in chart['edges']]
                columns=all_columns[:5];rows=all_rows[:6]
                if not columns or not rows:raise ValueError('comparison_table_missing')
                cells=[['\n'.join(textwrap.wrap(label(value,72)+('…' if len(str(value))>72 else ''),width=16))
                    for value in row['values'][:len(columns)]] for row in rows]
                table=ax.table(cellText=cells,colLabels=[label(value,60) for value in columns],loc='center',cellLoc='left')
                table.auto_set_font_size(False);table.set_fontsize(8)
                for (row,column),cell in table.get_celld().items():
                    cell.set_height(.13 if row else .065)
                    if row==0:cell.set_facecolor('#e7edf3')
                ax.axis('off');subset={'shown_rows':len(rows),'total_rows':len(all_rows),
                    'shown_columns':len(columns),'total_columns':len(all_columns)}
                notes.append('机制／条件为文字比较，不构成跨实验性能排名；图中为缩略说明，完整原文见报告表。'
                    if chart.get('rows') else '按本次来源数据展示，缺失值保留；完整数据见报告表。')
                if len(rows)<len(all_rows) or len(columns)<len(all_columns):
                    notes.append(f'图示为{len(rows)}/{len(all_rows)}行、{len(columns)}/{len(all_columns)}列，完整数据见报告表。')
            else:raise ValueError('unsupported_figure_kind')
            title_wrapped='\n'.join(textwrap.wrap(label(chart['title']),width=max(18,int(width*3.2))))
            subtitle_raw=label(chart.get('subtitle') or chart.get('note') or '',110)
            if kind in {'experiment_comparison','multi_panel'}:
                fig.suptitle(title_wrapped,fontsize=13,weight='bold',color='#0f212b',x=0.03,ha='left')
            else:
                ax.set_title(title_wrapped,fontsize=12.5,weight='bold',color='#0f212b',pad=16 if subtitle_raw else 12,loc='left' if kind!='radar' else 'center')
                if subtitle_raw and kind!='radar':
                    ax.text(0.0,1.02,subtitle_raw,transform=ax.transAxes,fontsize=8.2,color='#546975',va='bottom',ha='left')
            source_foot=label(chart.get('source_caption') or '',90)
            foot_parts=[*notes]
            if source_foot:
                foot_parts.append(f'Source: {source_foot}')
            footer='\n'.join(textwrap.wrap('  ·  '.join(foot_parts),width=92))
            if footer:fig.supxlabel(footer,fontsize=7.8,color='#586a74',x=0.03,ha='left')
            files={}
            for format,mime in [('svg','image/svg+xml'),('png','image/png'),('pdf','application/pdf')]:
                buffer=io.BytesIO()
                fig.savefig(buffer,format=format,dpi=dpi,facecolor=fig.get_facecolor(),metadata={'Creator':VERSION})
                data=buffer.getvalue()
                if len(data)>3000000:raise ValueError('single_figure_asset_limit')
                files[format]='data:'+mime+';base64,'+base64.b64encode(data).decode('ascii')
            assets.append({'chart_id':chart['chart_id'],'kind':kind,**files,'notes':notes,'rendered_subset':subset,
                'size_inches':{'width':width,'height':height},'dpi':dpi})
    return {'renderer_version':matplotlib.__version__,'font':font,'assets':assets}


if __name__=='__main__':
    raw=sys.stdin.buffer.read(1500001)
    if len(raw)>1500000:raise ValueError('renderer_input_limit')
    result=render(json.loads(raw.decode('utf-8')))
    sys.stdout.write(json.dumps(result,ensure_ascii=False))
